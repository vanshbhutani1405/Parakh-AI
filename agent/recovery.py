"""Persisted session state, event reconstruction, and the per-turn persistence flow.

`SessionState` is what `sessions.snapshot` stores: the Director snapshot plus the pending reply.
Planned text, spoken text and delivery status stay separate: planned text is a `reply_planned`
event, spoken text (truncated at any barge-in) is a `playout` event, and the delivery status
lives in the playout payload and in the pending reply. Event keys are stable, so a replayed
write returns the original event instead of appending twice.

Each `reply_planned` event records what its Director decision was made from (trigger, server
time, interviewer output, coverage seen), so `rebuild` can re-run the Director over the event
history and must reach the same decisions. The Director's `turn_seq` is the `seq` of the
committed answer event.

`InterviewRun` drives one live interview: it owns the session, commits answers, asks the
interviewer, applies the Director, persists the plan before speaking, and records playout.
It talks to LiveKit only through the small `Voice` interface, and to the model only through
an `Interviewer` callable, so it runs unchanged in tests.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine

from agent import director as d
from agent.director import Action, CriterionCoverage, Decision, EndReason, InterviewerOutput, Phase, Snapshot
from core import store
from core.plan import InterviewPlan
from core.prompts import INTERVIEWER_INSTRUCTIONS, Turn, render_interviewer_input
from core.store import EventRecord, NewEvent, SessionRecord, WriteResult

logger = logging.getLogger("parakh.recovery")

DEADLINE_TOLERANCE_S = 0.001
INTERVIEWER_TIMEOUT_S = 8.0
"""Interviewer model budget per turn; past it the Director uses the scripted fallback (tunable)."""
CLOCK_INTERVAL_S = 0.5
STOP_POLL_TICKS = 4
"""The clock checks the persisted stop request every this many ticks (about two seconds)."""
CUT_OFF_TEXT = "Sorry, I got cut off for a moment."
REPEAT_ANSWER_TEXT = "Could you please repeat your last answer?"

Trigger = Literal["start", "turn", "tick", "resume"]


class ReplyStatus(StrEnum):
    PLANNED = "planned"
    """Decided and persisted; playout not yet confirmed."""
    DELIVERED = "delivered"
    INTERRUPTED = "interrupted"
    """The candidate barged in; only part was spoken."""
    UNKNOWN = "unknown"
    """Playout ended without confirmation, for example on a disconnect."""


class PendingReply(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reply_id: str
    turn_seq: int
    """The committed answer this reply responds to."""
    question_id: str | None
    """Plan question carried by this reply, so an unheard one can be rephrased."""
    status: ReplyStatus


class SessionState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    director: Snapshot
    pending_reply: PendingReply | None = None


class ReplyPlan(BaseModel):
    """Payload of a `reply_planned` event: the decision and everything it was made from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reply_id: str
    trigger: Trigger
    turn_seq: int
    decided_at: float
    action: Action | None
    question_id: str | None
    output: InterviewerOutput | None
    coverage: dict[str, CriterionCoverage]


class Resume(StrEnum):
    WAIT = "wait"
    """Nothing pending: listen for the candidate."""
    REPLY = "reply"
    """An answer was committed without a reply: generate one reply from it, once."""
    CONFIRM = "confirm"
    """Reply delivery is uncertain: say the interviewer got cut off and confirm where to resume."""
    REPEAT_QUESTION = "repeat_question"
    """The reply carrying a question was interrupted: rephrase the unheard question."""
    ENDED = "ended"


class RestoreError(Exception):
    pass


class InconsistentHistory(RestoreError):
    """The event history cannot be replayed into a state; nothing is guessed."""


def server_now() -> float:
    """Server UTC seconds at microsecond precision, so datetime round trips are exact."""
    return round(time.time(), 6)


def to_datetime(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


def to_timestamp(dt: datetime) -> float:
    return dt.timestamp()


# --- snapshot restore -------------------------------------------------------------------


def restore(record: SessionRecord) -> SessionState:
    """Rebuild state from the saved snapshot. The stored deadline is authoritative and never reset."""
    if record.snapshot is None or record.deadline_at is None:
        raise RestoreError("session has not started")
    state = SessionState.model_validate(record.snapshot)
    if abs(state.director.deadline_at - to_timestamp(record.deadline_at)) > DEADLINE_TOLERANCE_S:
        raise RestoreError("snapshot deadline does not match the persisted deadline")
    if record.status == "completed" and state.director.phase is not Phase.ENDED:
        raise RestoreError("completed session with a snapshot that has not ended")
    return state


def resume_point(state: SessionState, latest_answer_seq: int) -> Resume:
    """Where a restored agent continues. Never advances past an uncertain reply."""
    if state.director.phase is Phase.ENDED:
        return Resume.ENDED
    if latest_answer_seq > state.director.last_committed_turn:
        return Resume.REPLY
    pending = state.pending_reply
    if pending is None or pending.status is ReplyStatus.DELIVERED:
        return Resume.WAIT
    if pending.status is ReplyStatus.INTERRUPTED:
        return Resume.REPEAT_QUESTION if pending.question_id else Resume.WAIT
    return Resume.CONFIRM


def plan_reply(state: SessionState, decision: Decision, reply_id: str) -> SessionState:
    """State after the Director decided a reply and before it is spoken."""
    return SessionState(
        director=decision.snapshot,
        pending_reply=PendingReply(
            reply_id=reply_id,
            turn_seq=decision.snapshot.last_committed_turn,
            question_id=decision.speech.question_id,
            status=ReplyStatus.PLANNED,
        ),
    )


def record_playout(state: SessionState, reply_id: str, status: ReplyStatus) -> SessionState:
    """State after playout ends. A delivered reply clears the pending reply."""
    pending = state.pending_reply
    if pending is None or pending.reply_id != reply_id:
        raise ValueError(f"reply {reply_id} is not the pending reply")
    if status is ReplyStatus.PLANNED:
        raise ValueError("playout cannot end as planned")
    if status is ReplyStatus.DELIVERED:
        return state.model_copy(update={"pending_reply": None})
    return state.model_copy(update={"pending_reply": pending.model_copy(update={"status": status})})


# --- events -----------------------------------------------------------------------------


def answer_event(turn_id: str, text: str) -> NewEvent:
    """One committed candidate answer per turn."""
    return NewEvent(event_key=f"answer:{turn_id}", kind="answer", turn_id=turn_id, speaker="candidate", text=text)


def planned_event(turn_id: str, planned_text: str | None, plan: ReplyPlan) -> NewEvent:
    """What the agent intends to say, or a silent decision. Not part of the transcript."""
    return NewEvent(
        event_key=f"reply:{plan.reply_id}:planned",
        kind="reply_planned",
        turn_id=turn_id,
        speaker="agent",
        text=planned_text,
        payload=plan.model_dump(mode="json"),
    )


def playout_event(reply_id: str, turn_id: str, spoken_text: str, status: ReplyStatus) -> NewEvent:
    """What was actually spoken, truncated at any barge-in, with its delivery status."""
    if status is ReplyStatus.PLANNED:
        raise ValueError("playout cannot end as planned")
    return NewEvent(
        event_key=f"reply:{reply_id}:playout",
        kind="playout",
        turn_id=turn_id,
        speaker="agent",
        text=spoken_text,
        payload={"reply_id": reply_id, "status": status.value},
    )


# --- reconstruction ---------------------------------------------------------------------


def rebuild(plan: InterviewPlan, history: Sequence[EventRecord]) -> SessionState:
    """Replay the event history through the Director and return the resulting state.

    Events are applied in `seq` order; exact duplicates are ignored. Every recorded decision
    is recomputed and must match. Gaps, conflicts, unknown replies, events after the end or a
    deadline that does not follow from the plan raise `InconsistentHistory`.
    """
    events = _ordered(history)
    state: SessionState | None = None
    answers: set[int] = set()
    for e in events:
        if state is not None and state.director.phase is Phase.ENDED:
            raise InconsistentHistory(f"event {e.seq} after the session ended")
        if e.kind == "ownership":
            continue
        if e.kind == "session_started":
            if state is not None:
                raise InconsistentHistory("session started twice")
            state = _replay_start(plan, e)
            continue
        if state is None:
            raise InconsistentHistory(f"{e.kind} event {e.seq} before the session started")
        if e.kind == "answer":
            answers.add(e.seq)
        elif e.kind == "reply_planned":
            state = _replay_plan(plan, state, e, answers)
        elif e.kind == "playout":
            try:
                state = record_playout(state, e.payload["reply_id"], ReplyStatus(e.payload["status"]))
            except (ValueError, KeyError, TypeError) as exc:
                raise InconsistentHistory(f"playout event {e.seq}: {exc}") from None
        elif e.kind == "session_ended":
            state = _replay_end(plan, state, e)
    if state is None:
        raise InconsistentHistory("session never started")
    return state


def _ordered(history: Sequence[EventRecord]) -> list[EventRecord]:
    by_seq: dict[int, EventRecord] = {}
    by_key: dict[str, int] = {}
    for e in history:
        if e.seq in by_seq:
            if by_seq[e.seq] != e:
                raise InconsistentHistory(f"two different events at seq {e.seq}")
            continue
        if e.event_key in by_key:
            raise InconsistentHistory(f"event key {e.event_key} at seq {by_key[e.event_key]} and {e.seq}")
        by_seq[e.seq] = e
        by_key[e.event_key] = e.seq
    ordered = [by_seq[s] for s in sorted(by_seq)]
    if [e.seq for e in ordered] != list(range(1, len(ordered) + 1)):
        raise InconsistentHistory("event sequence has gaps")
    return ordered


def _payload_time(e: EventRecord, key: str) -> float:
    try:
        return to_timestamp(datetime.fromisoformat(e.payload[key]))
    except (KeyError, TypeError, ValueError):
        raise InconsistentHistory(f"event {e.seq} has no valid {key}") from None


def _replay_start(plan: InterviewPlan, e: EventRecord) -> SessionState:
    started = _payload_time(e, "started_at")
    deadline = _payload_time(e, "deadline_at")
    snapshot = d.start(plan, started).snapshot
    if abs(snapshot.deadline_at - deadline) > DEADLINE_TOLERANCE_S:
        raise InconsistentHistory("recorded deadline does not follow from the plan duration")
    return SessionState(director=snapshot.model_copy(update={"deadline_at": deadline}))


def _replay_plan(plan: InterviewPlan, state: SessionState, e: EventRecord, answers: set[int]) -> SessionState:
    try:
        rp = ReplyPlan.model_validate(e.payload)
    except ValueError:
        raise InconsistentHistory(f"reply_planned event {e.seq} has an invalid payload") from None
    director = state.director.model_copy(update={"coverage": rp.coverage})
    if rp.trigger == "start":
        if director.phase is not Phase.GREETING or director.last_committed_turn or rp.action is not None:
            raise InconsistentHistory(f"greeting planned at seq {e.seq} out of place")
        snapshot = director
    elif rp.trigger == "resume":
        if rp.turn_seq != director.last_committed_turn or rp.action is not None:
            raise InconsistentHistory(f"resume reply at seq {e.seq} does not match the state")
        snapshot = director
    else:
        if rp.trigger == "turn":
            if rp.turn_seq not in answers:
                raise InconsistentHistory(f"reply at seq {e.seq} answers unknown turn {rp.turn_seq}")
            decision = d.on_turn(director, plan, rp.turn_seq, rp.output, rp.decided_at)
        else:
            decision = d.on_tick(director, rp.decided_at)
        if (
            decision is None
            or decision.end_now
            or decision.action != rp.action
            or decision.speech.question_id != rp.question_id
            or decision.snapshot.last_committed_turn != rp.turn_seq
        ):
            raise InconsistentHistory(f"decision at seq {e.seq} does not replay")
        snapshot = decision.snapshot
    pending = None
    if e.text:
        pending = PendingReply(
            reply_id=rp.reply_id, turn_seq=rp.turn_seq, question_id=rp.question_id, status=ReplyStatus.PLANNED
        )
    return SessionState(director=snapshot, pending_reply=pending)


def _replay_end(plan: InterviewPlan, state: SessionState, e: EventRecord) -> SessionState:
    try:
        reason = EndReason(e.payload["end_reason"])
    except (KeyError, TypeError, ValueError):
        raise InconsistentHistory(f"session_ended event {e.seq} has no valid end reason") from None
    at = _payload_time(e, "ended_at")
    s = state.director
    if reason in (EndReason.COMPLETED, EndReason.TIME_EXHAUSTED):
        decision = d.on_closing_spoken(s, plan, at)
    elif reason is EndReason.DEADLINE:
        decision = d.on_tick(s, at)
    elif reason is EndReason.WITHDRAWN:
        decision = d.withdraw(s, at)
    else:
        decision = d.stop(s, at)
    if decision is None or decision.snapshot.end_reason is not reason:
        raise InconsistentHistory(f"end at seq {e.seq} does not replay")
    return SessionState(director=decision.snapshot, pending_reply=state.pending_reply)


def restore_or_rebuild(record: SessionRecord, plan: InterviewPlan, history: Sequence[EventRecord]) -> SessionState:
    """Use the saved snapshot; if it is unusable, rebuild from events against the stored deadline."""
    try:
        return restore(record)
    except (RestoreError, ValueError):
        if record.deadline_at is None:
            raise RestoreError("session has not started") from None
    state = rebuild(plan, history)
    if abs(state.director.deadline_at - to_timestamp(record.deadline_at)) > DEADLINE_TOLERANCE_S:
        raise InconsistentHistory("rebuilt deadline does not match the persisted deadline")
    logger.warning("snapshot_rebuilt_from_events events=%d", len(history))
    return state


# --- live interview ---------------------------------------------------------------------


class Voice(Protocol):
    def speak(self, text: str) -> Awaitable[tuple[ReplyStatus, str]]:
        """Start speaking now; the awaitable resolves to (status, spoken text) when playout ends."""

    def cancel(self) -> None:
        """Stop any speech immediately."""

    def close(self) -> None:
        """End the voice session. No output after this."""


Interviewer = Callable[[str, str], Awaitable[str]]
"""(instructions, rendered input) -> raw interviewer text."""


class InterviewRun:
    """One owned interview session. Every output is persisted before it is spoken."""

    def __init__(
        self,
        db: AsyncEngine,
        record: SessionRecord,
        owner: str,
        plan: InterviewPlan,
        state: SessionState,
        voice: Voice,
        interviewer: Interviewer,
        clock: Callable[[], float],
        history: Sequence[EventRecord],
    ) -> None:
        self.db = db
        self.session_id = record.id
        self.owner = owner
        self.plan = plan
        self.state = state
        self.version = record.version
        self.voice = voice
        self.interviewer = interviewer
        self.clock = clock
        self.turns = [_turn(e) for e in history if _turn(e) is not None]
        self.stopped = False
        """Ended or ownership lost: nothing more is said or written."""
        self._ending = False
        self._turn_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._playout: asyncio.Task[None] | None = None

    @classmethod
    async def open(
        cls,
        db: AsyncEngine,
        session_id: uuid.UUID,
        owner: str,
        voice: Voice,
        interviewer: Interviewer,
        clock: Callable[[], float] = server_now,
    ) -> "InterviewRun":
        """Take ownership, then start the clock or restore and resume. Call once candidate audio is ready."""
        record = await store.claim_ownership(db, session_id, owner)
        plan = (await store.get_interview(db, record.interview_id)).plan
        history = await store.list_events(db, session_id)
        if record.snapshot is None:
            now = clock()
            decision = d.start(plan, now)
            state = SessionState(director=decision.snapshot)
            started = await store.start_session(
                db, session_id, owner, record.version, state,
                to_datetime(now), to_datetime(decision.snapshot.deadline_at),
            )
            run = cls(db, record, owner, plan, state, voice, interviewer, clock, history)
            run.version = started.version
            await run._deliver(decision, "greeting", "start", now, None)
            return run
        state = restore_or_rebuild(record, plan, history)
        run = cls(db, record, owner, plan, state, voice, interviewer, clock, history)
        await run._resume(history)
        return run

    async def on_answer(self, turn_id: str, text: str) -> None:
        """One committed candidate turn: persist it, decide, persist the plan, speak."""
        async with self._turn_lock:
            await self._settle()
            if self._done():
                return
            result = await self._write(answer_event(turn_id, text), self.state)
            if result is None:
                return
            if result.replayed and result.event.seq <= self.state.director.last_committed_turn:
                return
            self.turns.append(Turn(speaker="candidate", text=text))
            await self._reply(result.event.seq, turn_id)

    async def run_clock(self) -> None:
        """Deadline timer, independent of turns and model calls. Also polls the persisted stop request."""
        ticks = 0
        while not self._done():
            await asyncio.sleep(CLOCK_INTERVAL_S)
            ticks += 1
            if ticks % STOP_POLL_TICKS == 0 and await self._stop_requested():
                await self._finish(d.stop(self.state.director, self.clock()))
                return
            decision = d.on_tick(self.state.director, self.clock())
            if decision is None:
                continue
            if decision.end_now:
                await self._finish(decision)
                return
            async with self._turn_lock:
                await self._settle()
                now = self.clock()
                decision = d.on_tick(self.state.director, now)
                if self._done() or decision is None:
                    continue
                if decision.end_now:
                    await self._finish(decision)
                    return
                await self._deliver(decision, "clock", "tick", now, None)

    async def settled(self) -> None:
        """Wait until the current reply's playout is recorded."""
        await self._settle()

    # -- internals --

    async def _stop_requested(self) -> bool:
        try:
            return (await store.get_session(self.db, self.session_id)).stop_requested
        except Exception as exc:
            logger.warning("stop_poll_failed error=%s", type(exc).__name__)
            return False

    def _done(self) -> bool:
        return self.stopped or self._ending

    async def _settle(self) -> None:
        task = self._playout
        if task is not None and task is not asyncio.current_task():
            await task

    async def _resume(self, history: Sequence[EventRecord]) -> None:
        answers = [e for e in history if e.kind == "answer"]
        point = resume_point(self.state, answers[-1].seq if answers else 0)
        logger.info("session_resume point=%s phase=%s", point, self.state.director.phase)
        if point is Resume.ENDED:
            self.stopped = True
            self.voice.close()
            return
        if point is Resume.REPLY:
            await self._reply(answers[-1].seq, answers[-1].turn_id or "")
            return
        text, question_id = self._resume_text(point)
        rp = ReplyPlan(
            reply_id=uuid.uuid4().hex,
            trigger="resume",
            turn_seq=self.state.director.last_committed_turn,
            decided_at=self.clock(),
            action=None,
            question_id=question_id,
            output=None,
            coverage=self.state.director.coverage,
        )
        pending = PendingReply(reply_id=rp.reply_id, turn_seq=rp.turn_seq, question_id=question_id, status=ReplyStatus.PLANNED)
        await self._speak("resume", text, rp, SessionState(director=self.state.director, pending_reply=pending))

    def _resume_text(self, point: Resume) -> tuple[str, str | None]:
        s = self.state.director
        pending = self.state.pending_reply
        if s.phase is Phase.GREETING:
            return f"{CUT_OFF_TEXT} {d.GREETING_TEXT}", None
        if s.phase is Phase.CLOSING:
            return d.CLOSING_TEXT, None
        if point is Resume.WAIT:
            return f"{CUT_OFF_TEXT} {REPEAT_ANSWER_TEXT}", None
        question_id = pending.question_id if pending else None
        if question_id is None and s.phase is Phase.QUESTIONS:
            question_id = d.core_question_id(self.plan.criteria[s.criterion_index].id)
        return f"{CUT_OFF_TEXT} {self._question_text(question_id)}", question_id

    def _question_text(self, question_id: str | None) -> str:
        for c in self.plan.criteria:
            if question_id == d.core_question_id(c.id):
                return c.core_question
            if question_id == d.probe_question_id(c.id):
                return c.fallback_probes[0]
        return d.CANDIDATE_QA_TEXT

    async def _reply(self, turn_seq: int, turn_id: str) -> None:
        record = await store.get_session(self.db, self.session_id)
        if record.stop_requested:
            await self._finish(d.stop(self.state.director, self.clock()))
            return
        inp = d.interviewer_input(self.state.director, self.plan, tuple(self.turns), self.clock())
        output = await self._ask(render_interviewer_input(inp))
        if self._done():
            return
        now = self.clock()
        decision = d.on_turn(self.state.director, self.plan, turn_seq, output, now)
        if decision.end_now:
            await self._finish(d.on_tick(self.state.director, now) or decision)
            return
        await self._deliver(decision, turn_id, "turn", now, output)

    async def _ask(self, rendered: str) -> InterviewerOutput | None:
        try:
            raw = await asyncio.wait_for(self.interviewer(INTERVIEWER_INSTRUCTIONS, rendered), INTERVIEWER_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("interviewer_failed error=%s", type(exc).__name__)
            return None
        return d.parse_interviewer_output(raw)

    async def _deliver(
        self, decision: Decision, turn_id: str, trigger: Trigger, decided_at: float, output: InterviewerOutput | None
    ) -> None:
        parts = []
        if decision.speech.use_interviewer_text and output is not None:
            parts.append(output.utterance)
        if decision.speech.text:
            parts.append(decision.speech.text)
        text = " ".join(parts) or None
        rp = ReplyPlan(
            reply_id=uuid.uuid4().hex,
            trigger=trigger,
            turn_seq=decision.snapshot.last_committed_turn,
            decided_at=decided_at,
            action=decision.action,
            question_id=decision.speech.question_id,
            output=output,
            coverage=self.state.director.coverage,
        )
        pending = None
        if text:
            pending = PendingReply(
                reply_id=rp.reply_id, turn_seq=rp.turn_seq, question_id=rp.question_id, status=ReplyStatus.PLANNED
            )
        await self._speak(turn_id, text, rp, SessionState(director=decision.snapshot, pending_reply=pending))

    async def _speak(self, turn_id: str, text: str | None, rp: ReplyPlan, state: SessionState) -> None:
        """Persist the plan first; speak only if this agent still owns the session."""
        if await self._write(planned_event(turn_id, text, rp), state) is None or not text:
            return
        self._playout = asyncio.create_task(self._track(rp.reply_id, turn_id, self.voice.speak(text)))

    async def _track(self, reply_id: str, turn_id: str, outcome: Awaitable[tuple[ReplyStatus, str]]) -> None:
        try:
            status, spoken = await outcome
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("playout_failed error=%s", type(exc).__name__)
            status, spoken = ReplyStatus.UNKNOWN, ""
        if self.stopped:
            return
        closing = self.state.director.phase is Phase.CLOSING
        if await self._write(playout_event(reply_id, turn_id, spoken, status), record_playout(self.state, reply_id, status)) is None:
            return
        if spoken:
            self.turns.append(Turn(speaker="interviewer", text=spoken))
        if closing:
            await self._finish(d.on_closing_spoken(self.state.director, self.plan, self.clock()))

    async def _finish(self, decision: Decision) -> None:
        if self._ending or self.stopped:
            return
        self._ending = True
        if decision.end_now:
            self.voice.cancel()
        await self._settle()
        ended = SessionState(director=decision.snapshot, pending_reply=self.state.pending_reply)
        async with self._write_lock:
            try:
                result = await store.complete_session(
                    self.db, self.session_id, self.owner, self.version, ended,
                    decision.snapshot.end_reason.value, to_datetime(decision.snapshot.ended_at),
                )
                self.version, self.state = result.version, ended
                logger.info("session_completed reason=%s", decision.snapshot.end_reason)
            except (store.NotOwner, store.VersionConflict, store.SessionCompleted) as exc:
                logger.warning("session_complete_rejected error=%s", type(exc).__name__)
        self.stopped = True
        self.voice.close()

    async def _write(self, event: NewEvent, state: SessionState) -> WriteResult | None:
        """Append one event with its snapshot. Losing ownership stops all output."""
        if self.stopped:
            return None
        async with self._write_lock:
            try:
                result = await store.append_event(self.db, self.session_id, self.owner, self.version, event, state)
            except (store.NotOwner, store.VersionConflict, store.SessionCompleted) as exc:
                self._lose(type(exc).__name__)
                return None
            if not result.replayed:
                self.version, self.state = result.version, state
            return result

    def _lose(self, reason: str) -> None:
        logger.warning("ownership_lost reason=%s", reason)
        self.stopped = True
        self.voice.cancel()
        self.voice.close()


def _turn(e: EventRecord) -> Turn | None:
    if e.kind == "answer" and e.text:
        return Turn(speaker="candidate", text=e.text)
    if e.kind == "playout" and e.text:
        return Turn(speaker="interviewer", text=e.text)
    return None
