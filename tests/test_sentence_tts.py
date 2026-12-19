"""Offline test of the sentence-level TTS path used by the agent (fake provider, no network).

Run:  python -m unittest tests.test_sentence_tts -v
"""

import asyncio
import unittest

from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions, tts

SAMPLE_RATE = 16000


class FakeTTS(tts.TTS):
    """Records each synthesize() call and how many run at once."""

    def __init__(self) -> None:
        super().__init__(
            capabilities=tts.TTSCapabilities(streaming=False),
            sample_rate=SAMPLE_RATE,
            num_channels=1,
        )
        self.texts: list[str] = []
        self.active = 0
        self.max_active = 0

    def synthesize(
        self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS
    ) -> tts.ChunkedStream:
        return FakeChunkedStream(tts=self, input_text=text, conn_options=conn_options)


class FakeChunkedStream(tts.ChunkedStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        fake: FakeTTS = self._tts
        fake.active += 1
        fake.max_active = max(fake.max_active, fake.active)
        try:
            fake.texts.append(self._input_text)
            output_emitter.initialize(
                request_id="fake",
                sample_rate=SAMPLE_RATE,
                num_channels=1,
                mime_type="audio/pcm",
            )
            await asyncio.sleep(0.01)
            output_emitter.push(bytes(SAMPLE_RATE // 50 * 2))  # 20 ms of silence
            output_emitter.flush()
        finally:
            fake.active -= 1


def _words(text: str) -> list[str]:
    return text.split()


class SentenceSynthesisTest(unittest.IsolatedAsyncioTestCase):
    async def test_reply_is_synthesized_per_sentence_in_order_one_at_a_time(self) -> None:
        # Mirrors Agent.default.tts_node: push every LLM chunk, then end_input once.
        fake = FakeTTS()
        stream = tts.StreamAdapter(tts=fake).stream()
        chunks = [
            "Thanks, that is a clear answer about mutability. ",
            "Now, how does a dictionary ",
            "find a key quickly? Take your time with this one, ",
            "and mention hashing if it helps you explain it.",
        ]
        for piece in chunks:
            stream.push_text(piece)
        stream.end_input()

        frames = [ev async for ev in stream]
        await stream.aclose()

        self.assertGreater(len(frames), 0)
        self.assertGreaterEqual(len(fake.texts), 3, "expected sentence-level requests")
        self.assertEqual(_words(" ".join(fake.texts)), _words("".join(chunks)), "text dropped or reordered")
        self.assertEqual(fake.max_active, 1, "sentences must not synthesize concurrently")

    async def test_sdk_contract_one_segment_per_stream(self) -> None:
        # livekit-agents 1.9 ignores text pushed after the first flush on one stream.
        # The framework opens a new stream per segment; this guards that assumption.
        fake = FakeTTS()
        stream = tts.StreamAdapter(tts=fake).stream()
        stream.push_text("The first segment is long enough to be spoken. ")
        stream.flush()
        stream.push_text("A second segment on the same stream is not spoken.")
        stream.end_input()
        [_ async for _ in stream]
        await stream.aclose()

        self.assertNotIn("second segment", " ".join(fake.texts))

    async def test_closing_mid_reply_stops_further_synthesis(self) -> None:
        fake = FakeTTS()
        adapter = tts.StreamAdapter(tts=fake)
        stream = adapter.stream()
        stream.push_text("This is the first full sentence of a reply. ")
        stream.push_text("This second sentence should never be requested. ")

        async for _ in stream:
            break
        await stream.aclose()
        requested = len(fake.texts)
        await asyncio.sleep(0.05)

        self.assertEqual(len(fake.texts), requested, "no requests after close")
        self.assertEqual(fake.active, 0, "no synthesis left running after close")


if __name__ == "__main__":
    unittest.main()
