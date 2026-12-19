"""Deterministic interview Director.

Pure transition functions over (snapshot, plan, committed input, server time). The interviewer
LLM only proposes an action and a short utterance. The Director validates both against the
snapshot, the plan and the clock, and decides what is actually said and done. Nothing here
calls a model, LiveKit, HTTP or a database, and nothing reads the clock: callers pass `now`
(server UTC seconds), so every decision is reproducible.
"""

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from core.plan import PROBE_CAP, InterviewPlan
from core.prompts import RECENT_TURNS, InterviewerInput, Turn

CLOSING_RESERVE_S = 30.0
"""Reserved at the end of the interview for the closing (spec)."""
PROBE_MIN_S = 30.0
"""A probe needs at least this much of the current criterion's allocation left (tunable)."""
CANDIDATE_QA_MIN_S = 60.0
"""Optional candidate questions are offered only with this much time beyond the closing reserve (tunable)."""
MAX_UTTERANCE_WORDS = 60

GREETING_TEXT = (
    "Welcome. I'm your AI interviewer. "
    "We'll begin with a few questions about your technical experience. "
    "Take your time and answer as clearly as you can. "
    "Are you ready to begin?"
)
CANDIDATE_QA_TEXT = "That covers my questions. Do you have any questions about the role?"
CLOSING_TEXT = "Thank you for your time today. The recruiting team will follow up with you."
ROLE_FALLBACK_TEXT = "The recruiting team will follow up on that."


class Phase(StrEnum):
    GREETING = "greeting"
    QUESTIONS = "questions"
    CANDIDATE_QA = "candidate_qa"
    CLOSING = "closing"
    ENDED = "ended"


class Action(StrEnum):
    PROBE = "probe"
    ADVANCE = "advance"
    CLARIFY = "clarify"
    REDIRECT = "redirect"
    ANSWER_ROLE = "answer_role"
    CLOSE = "close"


class EndReason(StrEnum):
    COMPLETED = "completed"
    """Closing spoken after every core question was asked."""
    TIME_EXHAUSTED = "time_exhausted"
    """Closing spoken early because only the closing reserve was left."""
    DEADLINE = "deadline"
    """Hard stop at the deadline; speech is cancelled."""
    WITHDRAWN = "withdrawn"
    """The candidate explicitly withdrew."""
    STOPPED = "stopped"
    """An external stop request, such as the End button."""


class CriterionCoverage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    coverage: float = Field(ge=0.0, le=1.0)
    missing: tuple[str, ...]
    source_seq: int
    """Sequence of the candidate turn the analysis came from. Newer sources win."""


class Snapshot(BaseModel):
    """Director state: everything needed to decide the next step. Serializable.

    Phase 3 persistence owns the rest of the spec's snapshot: the pending reply (reply ID,
    planned versus spoken text, delivery status), event sequence, version and owner. Here a
    question counts as delivered once it is issued, and probes are spent once, at decision time.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    phase: Phase
    started_at: float
    deadline_at: float
    """Absolute deadline, set once at start and never changed."""
    criterion_index: int = 0
    criterion_started_at: float | None = None
    criterion_allocation_s: float | None = None
    delivered_question_ids: tuple[str, ...] = ()
    probe_counts: dict[str, int] = Field(default_factory=dict)
    coverage: dict[str, CriterionCoverage] = Field(default_factory=dict)
    last_committed_turn: int = 0
    ended_at: float | None = None
    end_reason: EndReason | None = None


class Speech(BaseModel):
    """What to say. The validated interviewer utterance comes first, then Python's exact text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    use_interviewer_text: bool = False
    text: str | None = None
    question_id: str | None = None
    """Plan question delivered by `text`, such as `caching:core` or `caching:probe`."""


class Decision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot: Snapshot
    action: Action | None
    """The action actually taken. None when nothing progressed (ignored turn, ended, timer)."""
    proposed: Action | None = None
    overridden: bool = False
    reason: str | None = None
    """Why the proposal was rejected or the turn ignored."""
    speech: Speech = Speech()
    end_now: bool = False
    """Cancel any speech and end the session immediately."""


class InterviewerOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    action: Action | None
    """None when the output had no valid action prefix."""
    utterance: str


# --- interviewer contract -------------------------------------------------------------

_PREFIX = re.compile(
    r"^\s*\[?\s*(probe|advance|clarify|redirect|answer_role|close)\b\s*\]?\s*[:|\-]?\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_MARKUP = re.compile(r"[*_#`~>|\[\]{}<\\]|^\s*[-\u2022]\s", re.MULTILINE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_ALLOWED_SYMBOLS = set("'\u2019\u2018\"\u201c\u201d-\u2013\u2014.,?!;:() ")


def parse_interviewer_output(raw: str) -> InterviewerOutput:
    """Split the leading action prefix from the utterance."""
    match = _PREFIX.match(raw or "")
    if not match:
        return InterviewerOutput(action=None, utterance=(raw or "").strip())
    return InterviewerOutput(action=Action(match.group(1).lower()), utterance=match.group(2).strip())


def utterance_problems(action: Action, text: str) -> list[str]:
    """Return why an utterance may not be spoken. Empty means it is valid for `action`."""
    problems = []
    if not text.strip():
        return ["empty utterance"]
    if len(text.split()) > MAX_UTTERANCE_WORDS:
        problems.append("too long")
    if _MARKUP.search(text):
        problems.append("markup")
    if any(c.isdigit() for c in text):
        problems.append("digits instead of spoken numbers")
    if any(not (c.isalpha() or c.isdigit() or c.isspace() or c in _ALLOWED_SYMBOLS) for c in text):
        problems.append("symbols or emoji")
    questions = text.count("?")
    if action in (Action.ADVANCE, Action.CLARIFY, Action.CLOSE) and questions:
        problems.append("question not allowed; Python inserts the question")
    elif questions > 1:
        problems.append("more than one question")
    # Shape: one acknowledgement sentence, then at most one question, which comes last.
    sentences = [x for x in _SENTENCE_END.split(text.strip()) if x.strip()]
    if sum(1 for x in sentences if not x.rstrip().endswith("?")) > 1:
        problems.append("more than one acknowledgement sentence")
    if questions == 1 and not text.rstrip().endswith("?"):
        problems.append("question must come last")
    return problems


# --- time --------------------------------------------------------------------------------


def time_left(s: Snapshot, now: float) -> float:
    return max(0.0, s.deadline_at - now)


def criterion_time_left(s: Snapshot, now: float) -> float:
    if s.criterion_started_at is None or s.criterion_allocation_s is None:
        return 0.0
    return max(0.0, s.criterion_started_at + s.criterion_allocation_s - now)


def allocation_for_next(s: Snapshot, remaining_criteria: int, now: float) -> float:
    """Time for the next criterion: what is left after the closing reserve, split evenly."""
    if remaining_criteria <= 0:
        return 0.0
    return max(0.0, time_left(s, now) - CLOSING_RESERVE_S) / remaining_criteria


# --- queries -----------------------------------------------------------------------------


def core_question_id(criterion_id: str) -> str:
    return f"{criterion_id}:core"


def probe_question_id(criterion_id: str) -> str:
    return f"{criterion_id}:probe"


def current_criterion_id(s: Snapshot, plan: InterviewPlan) -> str | None:
    if s.phase is not Phase.QUESTIONS:
        return None
    return plan.criteria[s.criterion_index].id


def probes_left(s: Snapshot, plan: InterviewPlan) -> int:
    cid = current_criterion_id(s, plan)
    return 0 if cid is None else max(0, PROBE_CAP - s.probe_counts.get(cid, 0))


def undelivered_criteria(s: Snapshot, plan: InterviewPlan) -> tuple[str, ...]:
    return tuple(c.id for c in plan.criteria if core_question_id(c.id) not in s.delivered_question_ids)


def probe_refusal(s: Snapshot, plan: InterviewPlan, now: float) -> str | None:
    """Why a probe is not allowed right now, or None if it is."""
    cid = current_criterion_id(s, plan)
    if cid is None:
        return f"no probes in phase {s.phase}"
    if s.probe_counts.get(cid, 0) >= PROBE_CAP:
        return "probe cap reached for this criterion"
    known = s.coverage.get(cid)
    if known is not None and not known.missing:
        return "criterion already covered; no specific missing detail"
    if criterion_time_left(s, now) < PROBE_MIN_S:
        return "not enough time left in this criterion's allocation"
    return None


def allowed_actions(s: Snapshot, plan: InterviewPlan, now: float) -> frozenset[Action]:
    """Actions the interviewer may propose now. Also the list sent in its prompt."""
    if s.phase is Phase.QUESTIONS:
        last = s.criterion_index == len(plan.criteria) - 1
        actions = {Action.ADVANCE}
        if criterion_time_left(s, now) > 0:
            actions |= {Action.CLARIFY, Action.REDIRECT, Action.ANSWER_ROLE}
            if probe_refusal(s, plan, now) is None:
                actions.add(Action.PROBE)
        if last:
            actions.add(Action.CLOSE)
        return frozenset(actions)
    if s.phase is Phase.CANDIDATE_QA:
        return frozenset({Action.ANSWER_ROLE, Action.CLARIFY, Action.REDIRECT, Action.CLOSE})
    return frozenset()


def _refusal(s: Snapshot, plan: InterviewPlan, action: Action, now: float) -> str:
    if action is Action.PROBE:
        return probe_refusal(s, plan, now) or "probe not allowed"
    if action is Action.CLOSE and s.phase is Phase.QUESTIONS:
        return "core questions remain"
    if s.phase is Phase.QUESTIONS and criterion_time_left(s, now) <= 0:
        return "criterion time allocation exhausted"
    return f"{action} not allowed in phase {s.phase}"


def interviewer_input(s: Snapshot, plan: InterviewPlan, turns: tuple[Turn, ...], now: float) -> InterviewerInput:
    """The interviewer's per-turn input. Never includes scoring anchors."""
    criterion = plan.criteria[s.criterion_index] if s.phase is Phase.QUESTIONS else None
    known = s.coverage.get(criterion.id) if criterion else None
    return InterviewerInput(
        role=plan.role,
        jd_facts=plan.jd_facts,
        current_question=criterion.core_question if criterion else None,
        listen_for=criterion.listen_for if criterion else (),
        recent_turns=turns[-RECENT_TURNS:],
        allowed_actions=tuple(a.value for a in Action if a in allowed_actions(s, plan, now)),
        time_left_s=int(time_left(s, now)),
        probes_left=probes_left(s, plan),
        coverage=known.coverage if known else None,
        missing=known.missing if known else (),
    )


# --- transitions -------------------------------------------------------------------------


def start(plan: InterviewPlan, now: float) -> Decision:
    """Start the clock once candidate audio is ready. The deadline is fixed here for good."""
    snapshot = Snapshot(phase=Phase.GREETING, started_at=now, deadline_at=now + plan.duration_s)
    return Decision(snapshot=snapshot, action=None, speech=Speech(text=GREETING_TEXT))


def on_turn(
    s: Snapshot,
    plan: InterviewPlan,
    turn_seq: int,
    output: InterviewerOutput | None,
    now: float,
) -> Decision:
    """Decide the reply to one committed candidate turn.

    `output` is the parsed interviewer proposal, or None when the model failed or timed out.
    Turns with a sequence at or below the last committed turn are ignored, so a replayed
    turn can never progress the interview twice.
    """
    proposed = output.action if output else None
    if s.phase is Phase.ENDED:
        return _ended(s, proposed)
    if turn_seq <= s.last_committed_turn:
        return Decision(snapshot=s, action=None, proposed=proposed, reason="duplicate or stale turn")

    s = s.model_copy(update={"last_committed_turn": turn_seq})
    if now >= s.deadline_at:
        return _end(s, EndReason.DEADLINE, now, proposed)
    if s.phase is Phase.CLOSING:
        return Decision(snapshot=s, action=None, proposed=proposed, reason="closing in progress")
    if time_left(s, now) <= CLOSING_RESERVE_S:
        return _enter_closing(s, now, proposed, reason="closing reserve reached")
    if s.phase is Phase.GREETING:
        return _enter_criterion(s, plan, 0, now, proposed, use_interviewer_text=False)

    allowed = allowed_actions(s, plan, now)
    utterance = output.utterance if output else ""
    if proposed is not None and proposed in allowed:
        valid_text = not utterance_problems(proposed, utterance)
        return _apply(s, plan, proposed, now, proposed, valid_text, reason=None)

    reason = "no valid interviewer output" if proposed is None else _refusal(s, plan, proposed, now)
    return _apply(s, plan, _fallback(s, plan, proposed, now), now, proposed, False, reason=reason)


def on_tick(s: Snapshot, now: float) -> Decision | None:
    """Deadline timer, independent of turns and model calls. None when nothing changes."""
    if s.phase is Phase.ENDED:
        return None
    if now >= s.deadline_at:
        return _end(s, EndReason.DEADLINE, now, None)
    if s.phase in (Phase.GREETING, Phase.QUESTIONS, Phase.CANDIDATE_QA) and time_left(s, now) <= CLOSING_RESERVE_S:
        return _enter_closing(s, now, None, reason="closing reserve reached")
    return None


def on_closing_spoken(s: Snapshot, plan: InterviewPlan, now: float) -> Decision:
    """The closing finished playing: end the interview."""
    if s.phase is Phase.ENDED:
        return _ended(s, None)
    if s.phase is not Phase.CLOSING:
        return Decision(snapshot=s, action=None, reason=f"not closing (phase {s.phase})")
    reason = EndReason.TIME_EXHAUSTED if undelivered_criteria(s, plan) else EndReason.COMPLETED
    return _end(s, reason, now, None, end_now=False)


def withdraw(s: Snapshot, now: float) -> Decision:
    """The candidate explicitly withdrew: stop immediately."""
    return _ended(s, None) if s.phase is Phase.ENDED else _end(s, EndReason.WITHDRAWN, now, None)


def stop(s: Snapshot, now: float) -> Decision:
    """An external stop request (End button or API): stop immediately."""
    return _ended(s, None) if s.phase is Phase.ENDED else _end(s, EndReason.STOPPED, now, None)


def record_analysis(
    s: Snapshot,
    plan: InterviewPlan,
    criterion_id: str,
    coverage: float,
    missing: tuple[str, ...],
    source_seq: int,
) -> Snapshot:
    """Merge Analyst coverage for any criterion (cross-criterion credit).

    Results merge by source turn sequence, never arrival time, and only change coverage,
    so a late result can never roll back progression.
    """
    if criterion_id not in {c.id for c in plan.criteria}:
        raise ValueError(f"unknown criterion id: {criterion_id}")
    current = s.coverage.get(criterion_id)
    if current is not None and source_seq <= current.source_seq:
        return s
    entry = CriterionCoverage(coverage=coverage, missing=tuple(missing), source_seq=source_seq)
    return s.model_copy(update={"coverage": {**s.coverage, criterion_id: entry}})


# --- internals ---------------------------------------------------------------------------


def _fallback(s: Snapshot, plan: InterviewPlan, proposed: Action | None, now: float) -> Action:
    """The scripted choice when the proposal is missing or not allowed."""
    if s.phase is Phase.CANDIDATE_QA:
        return Action.CLOSE
    # A scripted probe needs a specific missing detail from analysis; no model is there to find one.
    known = s.coverage.get(plan.criteria[s.criterion_index].id)
    if proposed is None and known is not None and known.missing and probe_refusal(s, plan, now) is None:
        return Action.PROBE
    return Action.ADVANCE


def _apply(
    s: Snapshot,
    plan: InterviewPlan,
    action: Action,
    now: float,
    proposed: Action | None,
    valid_text: bool,
    reason: str | None,
) -> Decision:
    overridden = action is not proposed
    criterion = plan.criteria[s.criterion_index] if s.phase is Phase.QUESTIONS else None

    if action is Action.ADVANCE:
        if s.criterion_index + 1 < len(plan.criteria):
            return _enter_criterion(
                s, plan, s.criterion_index + 1, now, proposed, valid_text, overridden, reason
            )
        return _after_last_criterion(s, now, proposed, valid_text, overridden, reason)

    if action is Action.CLOSE:
        return _enter_closing(s, now, proposed, reason=reason, overridden=overridden)

    if action is Action.PROBE:
        assert criterion is not None
        counts = {**s.probe_counts, criterion.id: s.probe_counts.get(criterion.id, 0) + 1}
        if valid_text:
            speech = Speech(use_interviewer_text=True)
        else:
            qid = probe_question_id(criterion.id)
            speech = Speech(text=criterion.fallback_probes[0], question_id=qid)
        snapshot = s.model_copy(update={"probe_counts": counts})
        if not valid_text:
            snapshot = _delivered(snapshot, probe_question_id(criterion.id))
        return Decision(
            snapshot=snapshot, action=action, proposed=proposed,
            overridden=overridden, reason=reason, speech=speech,
        )

    if action is Action.CLARIFY:
        # Repeat the exact current question; a clarification never spends a probe.
        question = criterion.core_question if criterion else CANDIDATE_QA_TEXT
        speech = Speech(use_interviewer_text=valid_text, text=question)
        return Decision(snapshot=s, action=action, proposed=proposed, overridden=overridden, reason=reason, speech=speech)

    if action is Action.REDIRECT:
        if valid_text:
            speech = Speech(use_interviewer_text=True)
        else:
            speech = Speech(text=criterion.core_question if criterion else CANDIDATE_QA_TEXT)
        return Decision(snapshot=s, action=action, proposed=proposed, overridden=overridden, reason=reason, speech=speech)

    # ANSWER_ROLE: answered from approved JD facts by the interviewer, else the scripted line.
    speech = Speech(use_interviewer_text=True) if valid_text else Speech(text=ROLE_FALLBACK_TEXT)
    return Decision(snapshot=s, action=action, proposed=proposed, overridden=overridden, reason=reason, speech=speech)


def _enter_criterion(
    s: Snapshot,
    plan: InterviewPlan,
    index: int,
    now: float,
    proposed: Action | None,
    use_interviewer_text: bool,
    overridden: bool = False,
    reason: str | None = None,
) -> Decision:
    criterion = plan.criteria[index]
    qid = core_question_id(criterion.id)
    if qid in s.delivered_question_ids:
        raise RuntimeError(f"core question {qid} already delivered")
    allocation = allocation_for_next(s, len(plan.criteria) - index, now)
    snapshot = _delivered(
        s.model_copy(
            update={
                "phase": Phase.QUESTIONS,
                "criterion_index": index,
                "criterion_started_at": now,
                "criterion_allocation_s": allocation,
            }
        ),
        qid,
    )
    return Decision(
        snapshot=snapshot,
        action=Action.ADVANCE,
        proposed=proposed,
        overridden=overridden,
        reason=reason,
        speech=Speech(use_interviewer_text=use_interviewer_text, text=criterion.core_question, question_id=qid),
    )


def _after_last_criterion(
    s: Snapshot, now: float, proposed: Action | None, valid_text: bool, overridden: bool, reason: str | None
) -> Decision:
    # Optional candidate questions are the first thing dropped when time is short.
    if time_left(s, now) - CLOSING_RESERVE_S < CANDIDATE_QA_MIN_S:
        return _enter_closing(s, now, proposed, reason=reason, overridden=overridden)
    snapshot = s.model_copy(
        update={"phase": Phase.CANDIDATE_QA, "criterion_started_at": None, "criterion_allocation_s": None}
    )
    return Decision(
        snapshot=snapshot,
        action=Action.ADVANCE,
        proposed=proposed,
        overridden=overridden,
        reason=reason,
        speech=Speech(use_interviewer_text=valid_text, text=CANDIDATE_QA_TEXT),
    )


def _enter_closing(
    s: Snapshot, now: float, proposed: Action | None, reason: str | None, overridden: bool | None = None
) -> Decision:
    snapshot = s.model_copy(
        update={"phase": Phase.CLOSING, "criterion_started_at": None, "criterion_allocation_s": None}
    )
    return Decision(
        snapshot=snapshot,
        action=Action.CLOSE,
        proposed=proposed,
        overridden=(proposed is not Action.CLOSE) if overridden is None else overridden,
        reason=reason,
        speech=Speech(text=CLOSING_TEXT),
    )


def _end(s: Snapshot, reason: EndReason, now: float, proposed: Action | None, end_now: bool = True) -> Decision:
    snapshot = s.model_copy(
        update={
            "phase": Phase.ENDED,
            "ended_at": now,
            "end_reason": reason,
            "criterion_started_at": None,
            "criterion_allocation_s": None,
        }
    )
    return Decision(snapshot=snapshot, action=None, proposed=proposed, reason=str(reason), end_now=end_now)


def _ended(s: Snapshot, proposed: Action | None) -> Decision:
    return Decision(snapshot=s, action=None, proposed=proposed, reason="interview has ended", end_now=True)


def _delivered(s: Snapshot, question_id: str) -> Snapshot:
    if question_id in s.delivered_question_ids:
        return s
    return s.model_copy(update={"delivered_question_ids": (*s.delivered_question_ids, question_id)})
