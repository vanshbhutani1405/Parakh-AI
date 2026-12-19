"""Scripted real-provider voice test: plays WAV speech into a LiveKit room as a candidate.

Run with the agent worker running:
    python -m tests.harness.voice_e2e answer1.wav interrupt.wav answer2.wav

The WAVs must be 16-bit mono PCM. The script measures, from the received agent audio:
speech end to first reply audio, barge-in stop time, audio after the stop, and resumption.
It prints timings only, never text.
"""

import argparse
import asyncio
import json
import math
import statistics
import time
import wave
from array import array

from livekit import rtc

from tests.harness.server import create_test_session

FRAME_MS = 10
LEVEL = 0.02
SILENCE_S = 0.6
"""Agent audio below LEVEL for this long ends a reply burst."""


class AgentAudio:
    """Tracks bursts of audible agent audio on the received track."""

    def __init__(self) -> None:
        self.bursts: list[list[float]] = []
        self.loud_at = 0.0
        self.active = False
        self.changed = asyncio.Event()

    def feed(self, frame: rtc.AudioFrame) -> None:
        samples = frame.data
        rms = math.sqrt(sum(s * s for s in samples) / max(len(samples), 1)) / 32768
        now = time.monotonic()
        if rms > LEVEL:
            self.loud_at = now
            if not self.active:
                self.active = True
                self.bursts.append([now, now])
                self.changed.set()
            self.bursts[-1][1] = now
        elif self.active and now - self.loud_at > SILENCE_S:
            self.active = False
            self.changed.set()

    async def wait_start(self, after: float, timeout: float) -> float | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for start, _ in self.bursts:
                if start > after:
                    return start
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), deadline - time.monotonic())
            except TimeoutError:
                break
        return None

    async def wait_quiet(self, timeout: float) -> float | None:
        deadline = time.monotonic() + timeout
        while self.active and time.monotonic() < deadline:
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), deadline - time.monotonic())
            except TimeoutError:
                break
        return None if self.active else self.loud_at


class Mic:
    """Sends silence continuously, or WAV speech when asked, in real time."""

    def __init__(self, source: rtc.AudioSource, rate: int) -> None:
        self.source = source
        self.rate = rate
        self.clip = array("h")
        self.pos = 0
        self.done = asyncio.Event()
        self.done.set()

    def say(self, samples: array) -> asyncio.Event:
        self.clip, self.pos = samples, 0
        self.done = asyncio.Event()
        return self.done

    async def run(self) -> None:
        n = self.rate * FRAME_MS // 1000
        silence = bytes(n * 2)
        while True:
            chunk = self.clip[self.pos : self.pos + n]
            self.pos += n
            if not chunk and not self.done.is_set():
                self.done.set()
            data = chunk.tobytes() + silence[len(chunk) * 2 :]
            await self.source.capture_frame(rtc.AudioFrame(data, self.rate, 1, n))


def read_wav(path: str) -> tuple[array, int]:
    """Load a clip trimmed to its audible span, so clip end equals speech end."""
    with wave.open(path, "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path}: need 16-bit mono PCM")
        samples, rate = array("h", w.readframes(w.getnframes())), w.getframerate()
    loud = [i for i, s in enumerate(samples) if abs(s) > LEVEL * 32768]
    if not loud:
        raise ValueError(f"{path}: no audible speech")
    return samples[loud[0] : loud[-1] + 1], rate


def ms(a: float | None, b: float | None) -> int | None:
    return None if a is None or b is None else round((b - a) * 1000)


async def main(answer1: str, interrupt: str, answer2: str, barge_after: float, opening_only: bool) -> dict:
    clips = {name: read_wav(path) for name, path in (("a1", answer1), ("int", interrupt), ("a2", answer2))}
    rate = clips["a1"][1]
    if any(r != rate for _, r in clips.values()):
        raise ValueError("all WAVs must share one sample rate")

    info = await create_test_session()
    room = rtc.Room()
    audio = AgentAudio()
    agent_joined = asyncio.Event()

    async def consume(track: rtc.Track) -> None:
        async for ev in rtc.AudioStream(track, sample_rate=rate, num_channels=1):
            audio.feed(ev.frame)

    @room.on("track_subscribed")
    def _on_track(track: rtc.Track, _pub: rtc.RemoteTrackPublication, p: rtc.RemoteParticipant) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO and p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            agent_joined.set()
            asyncio.ensure_future(consume(track))

    t0 = time.monotonic()
    await room.connect(info["url"], info["token"])
    # A short queue keeps injected speech from waiting behind buffered silence.
    source = rtc.AudioSource(rate, 1, queue_size_ms=50)
    track = rtc.LocalAudioTrack.create_audio_track("mic", source)
    await room.local_participant.publish_track(
        track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
    )
    mic = Mic(source, rate)
    mic_task = asyncio.create_task(mic.run())
    result: dict = {"room": info["room"]}

    try:
        await asyncio.wait_for(agent_joined.wait(), 30)
        result["agent_audio_track_ms"] = ms(t0, time.monotonic())

        opening = await audio.wait_start(t0, 30)
        result["opening_first_audio_ms"] = ms(t0, opening)

        if opening_only:
            # Barge into the fixed opening (TTS only, no LLM involved).
            await asyncio.sleep(barge_after)
            result["barge_in_agent_was_playing"] = audio.active
            barge = time.monotonic()
            int_done = mic.say(clips["int"][0])
            stopped = await audio.wait_quiet(15)
            result["barge_in_to_agent_audio_stop_ms"] = ms(barge, stopped)
            result["clock_barge_at"] = round(barge, 3)
            result["clock_agent_audio_stopped_at"] = round(stopped, 3) if stopped else None
            await int_done.wait()
            int_end = time.monotonic()
            await asyncio.sleep(3.0)
            late = [b for b in audio.bursts if stopped is not None and stopped < b[0] < int_end + 3.0]
            result["agent_audio_bursts_after_stop"] = len(late)
            return result

        await audio.wait_quiet(60)
        await asyncio.sleep(1.0)

        # Turn 1: answer, wait for reply, then barge in while it plays.
        await mic.say(clips["a1"][0]).wait()
        a1_end = time.monotonic()
        result["clock_answer1_end_at"] = round(a1_end, 3)
        reply1 = await audio.wait_start(a1_end, 30)
        result["turn1_speech_end_to_audio_ms"] = ms(a1_end, reply1)
        if reply1 is None:
            raise RuntimeError("no reply audio after answer 1")

        await asyncio.sleep(barge_after)
        playing_at_barge = audio.active
        barge = time.monotonic()
        result["clock_barge_at"] = round(barge, 3)
        int_done = mic.say(clips["int"][0])
        stopped = await audio.wait_quiet(15)
        result["barge_in_agent_was_playing"] = playing_at_barge
        result["barge_in_to_agent_audio_stop_ms"] = ms(barge, stopped)
        await int_done.wait()
        int_end = time.monotonic()
        result["clock_interruption_end_at"] = round(int_end, 3)
        late = [b for b in audio.bursts if stopped is not None and stopped < b[0] < int_end]
        result["agent_audio_bursts_during_interruption"] = len(late)

        reply2 = await audio.wait_start(int_end, 30)
        result["after_interruption_speech_end_to_audio_ms"] = ms(int_end, reply2)
        await audio.wait_quiet(60)
        await asyncio.sleep(1.0)

        # Turn 3: a normal answer after the interruption.
        await mic.say(clips["a2"][0]).wait()
        a2_end = time.monotonic()
        result["clock_answer2_end_at"] = round(a2_end, 3)
        reply3 = await audio.wait_start(a2_end, 30)
        result["turn3_speech_end_to_audio_ms"] = ms(a2_end, reply3)
        await audio.wait_quiet(60)
        await asyncio.sleep(2.0)
        result["reply_bursts_after_turn3"] = sum(1 for b in audio.bursts if reply3 and b[0] >= reply3)
    finally:
        result["agent_burst_durations_ms"] = [ms(s, e) for s, e in audio.bursts]
        gaps = [v for k, v in result.items() if k.endswith("speech_end_to_audio_ms") and v is not None]
        result["gap_samples"] = len(gaps)
        result["gap_median_ms"] = statistics.median(gaps) if gaps else None
        mic_task.cancel()
        await room.disconnect()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("answer1")
    parser.add_argument("interrupt")
    parser.add_argument("answer2")
    parser.add_argument("--barge-after", type=float, default=1.5, help="seconds into the reply to interrupt")
    parser.add_argument("--opening-only", action="store_true", help="interrupt the fixed opening, then stop")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(main(args.answer1, args.interrupt, args.answer2, args.barge_after, args.opening_only)), indent=2))
