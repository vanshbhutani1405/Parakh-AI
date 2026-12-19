"""Persisted session state and recovery rules.

`SessionState` is what `sessions.snapshot` stores: the Director snapshot plus the pending reply.
Planned text, spoken text and delivery status stay separate: planned text is a `reply_planned`
event, spoken text (truncated at any barge-in) is a `playout` event, and the delivery status
lives in the playout payload and in the pending reply. Event keys are stable, so a replayed
write returns the original event instead of appending twice.

The Director's `turn_seq` is the `seq` of the committed answer event, which is how a restored
agent finds an answer that was committed but never replied to.
"""

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from agent.director import Decision, Phase, Snapshot
from core.store import NewEvent, SessionRecord

DEADLINE_TOLERANCE_S = 0.001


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


def to_datetime(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


def to_timestamp(dt: datetime) -> float:
    return dt.timestamp()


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


def answer_event(turn_id: str, text: str) -> NewEvent:
    """One committed candidate answer per turn."""
    return NewEvent(event_key=f"answer:{turn_id}", kind="answer", turn_id=turn_id, speaker="candidate", text=text)


def planned_event(reply_id: str, turn_id: str, planned_text: str, decision: Decision) -> NewEvent:
    """What the agent intends to say. Not part of the transcript."""
    return NewEvent(
        event_key=f"reply:{reply_id}:planned",
        kind="reply_planned",
        turn_id=turn_id,
        speaker="agent",
        text=planned_text,
        payload={
            "reply_id": reply_id,
            "action": decision.action.value if decision.action else None,
            "question_id": decision.speech.question_id,
        },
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
