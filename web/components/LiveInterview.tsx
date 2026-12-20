"use client";

// Live interview screen. It only mounts after the candidate consented, the microphone was granted
// and the API issued a join token. Audio goes straight to LiveKit: nothing is recorded or stored here.

import type { Room } from "livekit-client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, candidate, errorMessage } from "@/lib/api";
import { fmtClock } from "@/lib/format";
import { interviewerStatus } from "@/lib/interviewer-status";
import { inviteSecret } from "@/lib/session";
import type { CandidateDetails, JoinResponse } from "@/lib/types";
import { Badge, Button, Notice, Spinner } from "./ui";

type Phase = "connecting" | "live" | "reconnecting" | "disconnected" | "ending";

export function LiveInterview({
  secret,
  details,
  initial,
  onFinished,
}: {
  secret: string;
  details: CandidateDetails;
  initial: JoinResponse;
  onFinished: (kind: "ended" | "completed") => void;
}) {
  const [phase, setPhase] = useState<Phase>("connecting");
  const [micOn, setMicOn] = useState(false);
  const [micError, setMicError] = useState<string | null>(null);
  const [agentPresent, setAgentPresent] = useState(false);
  const [agentSeen, setAgentSeen] = useState(false);
  const [leftButNotCompleted, setLeftButNotCompleted] = useState(false);
  const [speaker, setSpeaker] = useState<"agent" | "you" | null>(null);
  const [deadline, setDeadline] = useState<string | null>(initial.deadline_at ?? details.deadline_at);
  const [now, setNow] = useState(() => Date.now());
  const [needsAudio, setNeedsAudio] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmEnd, setConfirmEnd] = useState(false);
  const [rejoining, setRejoining] = useState(false);

  const roomRef = useRef<Room | null>(null);
  const audioHost = useRef<HTMLDivElement>(null);
  const finishing = useRef(false);

  const finish = useCallback(
    (kind: "ended" | "completed") => {
      if (finishing.current) return;
      finishing.current = true;
      void roomRef.current?.disconnect();
      inviteSecret.clear();
      onFinished(kind);
    },
    [onFinished],
  );

  const connect = useCallback(async (j: JoinResponse) => {
    const { Room, RoomEvent, ConnectionState, Track } = await import("livekit-client");
    void roomRef.current?.disconnect();
    const room = new Room({ audioCaptureDefaults: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    roomRef.current = room;
    const current = () => roomRef.current === room;
    const refresh = () => {
      if (!current()) return;
      setMicOn(room.localParticipant.isMicrophoneEnabled);
      const present = room.remoteParticipants.size > 0;
      setAgentPresent(present);
      if (present) {
        setAgentSeen(true);
        setLeftButNotCompleted(false);
      }
      setNeedsAudio(!room.canPlaybackAudio);
    };

    room
      .on(RoomEvent.ConnectionStateChanged, (s) => {
        if (!current() || finishing.current) return;
        if (s === ConnectionState.Connected) setPhase("live");
        else if (s === ConnectionState.Reconnecting || s === ConnectionState.SignalReconnecting) setPhase("reconnecting");
        else if (s === ConnectionState.Disconnected) setPhase("disconnected");
      })
      .on(RoomEvent.TrackSubscribed, (track) => {
        if (current() && track.kind === Track.Kind.Audio) audioHost.current?.appendChild(track.attach());
      })
      .on(RoomEvent.TrackUnsubscribed, (track) => track.detach().forEach((el) => el.remove()))
      .on(RoomEvent.ParticipantConnected, refresh)
      .on(RoomEvent.ParticipantDisconnected, refresh)
      .on(RoomEvent.LocalTrackPublished, refresh)
      .on(RoomEvent.LocalTrackUnpublished, refresh)
      .on(RoomEvent.TrackMuted, refresh)
      .on(RoomEvent.TrackUnmuted, refresh)
      .on(RoomEvent.AudioPlaybackStatusChanged, refresh)
      .on(RoomEvent.ActiveSpeakersChanged, (speakers) => {
        if (current()) setSpeaker(speakers.some((s) => s.isLocal) ? "you" : speakers.length ? "agent" : null);
      });

    await room.connect(j.url, j.token);
    if (!current()) return;
    setPhase("live");
    try {
      await room.localParticipant.setMicrophoneEnabled(true);
      setMicError(null);
    } catch {
      setMicError("Your microphone could not be started. Check your browser's microphone permission, then use Unmute.");
    }
    refresh();
  }, []);

  useEffect(() => {
    let alive = true;
    connect(initial).catch((e) => {
      if (!alive) return;
      setError(errorMessage(e));
      setPhase("disconnected");
    });
    const host = audioHost.current;
    return () => {
      alive = false;
      void roomRef.current?.disconnect();
      roomRef.current = null;
      host?.replaceChildren();
    };
  }, [connect, initial]);

  // Clock, and a light poll so the screen learns the deadline and when the interview completed.
  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now()), 1000);
    const poll = setInterval(async () => {
      try {
        const d = await candidate.details(secret);
        if (d.deadline_at) setDeadline(d.deadline_at);
        if (d.status === "completed") finish("completed");
      } catch {
        /* transient; the next poll tries again */
      }
    }, 5000);
    return () => {
      clearInterval(tick);
      clearInterval(poll);
    };
  }, [secret, finish]);

  // The interviewer leaves the room when the interview ends. Ask the server at once, instead of waiting for the
  // slower poll above, so the candidate sees the end screen rather than a "joining" message.
  useEffect(() => {
    if (!agentSeen || agentPresent || phase !== "live") return;
    let alive = true;
    const check = async () => {
      try {
        const d = await candidate.details(secret);
        if (!alive) return;
        if (d.status === "completed") finish("completed");
        else setLeftButNotCompleted(true);
      } catch {
        /* transient; the next check tries again */
      }
    };
    void check();
    const t = setInterval(check, 2000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [agentSeen, agentPresent, phase, secret, finish]);

  async function toggleMic() {
    const room = roomRef.current;
    if (!room) return;
    try {
      await room.localParticipant.setMicrophoneEnabled(!room.localParticipant.isMicrophoneEnabled);
      setMicError(null);
    } catch {
      setMicError("Your microphone could not be started. Check your browser's microphone permission.");
    }
    setMicOn(room.localParticipant.isMicrophoneEnabled);
  }

  async function endInterview() {
    setPhase("ending");
    setError(null);
    try {
      await candidate.end(secret);
      finish("ended");
    } catch (e) {
      setError(`Could not end the interview: ${errorMessage(e)} Try again.`);
      setPhase("live");
    }
  }

  async function rejoin() {
    setRejoining(true);
    setError(null);
    setPhase("connecting");
    try {
      const j = await candidate.join(secret, details.disclosure_version);
      await connect(j);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        finish("completed");
        return;
      }
      setError(errorMessage(e));
      setPhase("disconnected");
    } finally {
      setRejoining(false);
    }
  }

  const remaining = deadline ? (new Date(deadline).getTime() - now) / 1000 : null;
  const connTone = phase === "live" ? "green" : phase === "disconnected" ? "red" : "amber";
  const connLabel = { connecting: "Connecting…", live: "Connected", reconnecting: "Reconnecting…", disconnected: "Disconnected", ending: "Ending…" }[phase];
  const speaking = phase === "live" && speaker !== null;

  return (
    <div className="card mx-auto w-full max-w-xl p-6 sm:p-8">
      <div ref={audioHost} className="hidden" aria-hidden />
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <p className="text-sm text-ink-500">Interview</p>
          <h1 className="truncate text-xl">{details.role}</h1>
        </div>
        <div role="timer" aria-live="off" className="text-right">
          <p className="text-3xl font-semibold tabular-nums text-ink-900">{remaining === null ? "—:——" : fmtClock(remaining)}</p>
          <p className="text-xs text-ink-500">{remaining === null ? "Timer starts with the interviewer" : remaining <= 0 ? "Wrapping up" : "remaining"}</p>
        </div>
      </div>

      <div className="my-8 grid place-items-center">
        <div className="relative grid h-32 w-32 place-items-center">
          <span className={`absolute inset-0 rounded-full border-2 transition-all duration-300 ${speaking ? (speaker === "agent" ? "scale-110 border-brand-500 opacity-100" : "scale-105 border-accent/60 opacity-100") : "scale-100 border-ink-200 opacity-100"}`} aria-hidden />
          <span className={`grid h-24 w-24 place-items-center rounded-full bg-brand-50 text-brand-600 ${speaking && speaker === "agent" ? "motion-safe:animate-pulse" : ""}`} aria-hidden>
            {phase === "connecting" || phase === "reconnecting" ? <Spinner className="h-7 w-7" /> : (
              <svg width="34" height="34" viewBox="0 0 18 18" fill="currentColor"><rect x="2" y="7" width="2.6" height="4" rx="1.3" /><rect x="6.4" y="3.5" width="2.6" height="11" rx="1.3" /><rect x="10.8" y="5.5" width="2.6" height="7" rx="1.3" /><rect x="15.2" y="8" width="2.6" height="2" rx="1" opacity=".7" /></svg>
            )}
          </span>
        </div>
        <p className="mt-4 text-sm text-ink-500" aria-live="polite">
          {phase !== "live" ? connLabel : interviewerStatus({ speaker, agentPresent, agentSeen, leftButNotCompleted, remainingS: remaining })}
        </p>
      </div>

      <ul className="mb-6 grid gap-2 text-sm sm:grid-cols-3" aria-label="Status">
        <li className="flex items-center justify-between rounded-xl bg-surface px-3 py-2 sm:flex-col sm:items-start sm:gap-1"><span className="text-ink-500">Connection</span><Badge tone={connTone}>{connLabel}</Badge></li>
        <li className="flex items-center justify-between rounded-xl bg-surface px-3 py-2 sm:flex-col sm:items-start sm:gap-1"><span className="text-ink-500">Microphone</span><Badge tone={micOn ? "green" : "amber"}>{micOn ? "On" : "Off"}</Badge></li>
        <li className="flex items-center justify-between rounded-xl bg-surface px-3 py-2 sm:flex-col sm:items-start sm:gap-1"><span className="text-ink-500">Interviewer</span><Badge tone={agentPresent ? "green" : "neutral"}>{agentPresent ? "Present" : agentSeen ? "Left" : "Not yet"}</Badge></li>
      </ul>

      <div className="space-y-3">
        {phase === "reconnecting" && <Notice tone="amber" title="Connection interrupted">Trying to reconnect. Your saved answers are safe.</Notice>}
        {phase === "disconnected" && (
          <Notice tone="red" title="You are disconnected">
            {error ?? "The connection was lost."} You can reconnect and the interview will continue from where it left off.
          </Notice>
        )}
        {micError && <Notice tone="amber">{micError}</Notice>}
        {needsAudio && (
          <Notice tone="amber" title="Audio is blocked by your browser">
            <Button variant="secondary" className="mt-2" onClick={() => void roomRef.current?.startAudio().then(() => setNeedsAudio(false))}>Enable audio</Button>
          </Notice>
        )}
        {error && phase !== "disconnected" && <Notice>{error}</Notice>}
      </div>

      <div className="mt-6 flex flex-col gap-3 sm:flex-row">
        {phase === "disconnected" ? (
          <Button onClick={rejoin} loading={rejoining} className="flex-1">Reconnect</Button>
        ) : (
          <Button variant="secondary" onClick={toggleMic} disabled={phase !== "live"} className="flex-1" aria-pressed={micOn}>
            {micOn ? "Mute microphone" : "Unmute microphone"}
          </Button>
        )}
        {!confirmEnd ? (
          <Button variant="ghost" onClick={() => setConfirmEnd(true)} disabled={phase === "ending"} className="flex-1 text-bad-600 hover:bg-bad-50">End interview</Button>
        ) : (
          <div className="flex flex-1 items-center gap-2">
            <Button variant="danger" onClick={endInterview} loading={phase === "ending"} className="flex-1">End now</Button>
            <Button variant="ghost" onClick={() => setConfirmEnd(false)} disabled={phase === "ending"}>Keep going</Button>
          </div>
        )}
      </div>
      <p className="mt-4 text-center text-xs text-ink-500">No audio is recorded or stored by this page. Ending early saves the answers you have given.</p>
    </div>
  );
}
