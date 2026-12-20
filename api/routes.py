"""`/v1` routes: recruiter (interviews, invites) and candidate (details, join, end)."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from typing import Annotated, Literal

from api.auth import invite_hash, invite_session, new_invite_secret, require_recruiter
from core import store
from core.plan import (
    MAX_CRITERIA,
    MAX_DURATION_S,
    MIN_CRITERIA,
    MIN_CRITERION_S,
    MIN_DURATION_S,
    OPENING_CLOSING_S,
)
from core.planner import PLANNER_PROMPT_VERSION, PlanError, make_plan
from core.store import SessionRecord

logger = logging.getLogger("parakh.api")

INVITE_TTL = timedelta(days=7)
LOBBY_PATH = "/lobby"

DISCLOSURE = (
    "You will be interviewed by an AI interviewer, not a person.",
    "Your speech is processed live: Gnani converts speech to text and text to speech, and LiveKit carries "
    "the real-time audio and runs the interview model.",
    "The interview model is provided through LiveKit. After the interview, Groq evaluates the transcript.",
    "The transcript is stored with Supabase. This application stores no audio.",
    "The transcript is kept for review by the recruiting team. A person makes every hiring decision.",
)

router = APIRouter(prefix="/v1")

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class CreateInterview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Name
    jd: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)]
    criteria: list[Name] = Field(min_length=MIN_CRITERIA, max_length=MAX_CRITERIA)
    duration_s: int = Field(ge=MIN_DURATION_S, le=MAX_DURATION_S)

    @model_validator(mode="after")
    def _budget(self) -> "CreateInterview":
        required = MIN_CRITERION_S * len(self.criteria) + OPENING_CLOSING_S
        if self.duration_s < required:
            raise ValueError(f"duration must be at least {required} seconds for {len(self.criteria)} criteria")
        return self


class JoinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    consent: bool
    policy_version: str


def _session_view(s: SessionRecord) -> dict:
    return {
        "id": s.id,
        "status": s.status,
        "expires_at": s.expires_at,
        "consent_at": s.consent_at,
        "started_at": s.started_at,
        "deadline_at": s.deadline_at,
        "ended_at": s.ended_at,
        "end_reason": s.end_reason,
    }


# --- recruiter ---------------------------------------------------------------------------


@router.post("/interviews", dependencies=[Depends(require_recruiter)])
async def create_interview(body: CreateInterview, request: Request) -> dict:
    state = request.app.state
    try:
        plan = await make_plan(state.generate, body.role, body.jd, body.criteria, body.duration_s)
    except PlanError:
        raise HTTPException(status_code=502, detail="the planner could not produce a valid plan") from None
    interview_id = await store.create_interview(
        state.db, plan, body.jd, PLANNER_PROMPT_VERSION, state.settings.live_model
    )
    return {
        "id": interview_id,
        "plan": plan.model_dump(mode="json"),
        "prompt_version": PLANNER_PROMPT_VERSION,
        "live_model": state.settings.live_model,
    }


@router.get("/interviews", dependencies=[Depends(require_recruiter)])
async def list_interviews(request: Request) -> list[dict]:
    rows = await store.list_interviews(request.app.state.db)
    return [
        {
            "id": i.id,
            "role": i.role,
            "duration_s": i.duration_s,
            "criteria": [c.name for c in i.plan.criteria],
            "created_at": i.created_at,
            "sessions": [_session_view(s) for s in sessions],
        }
        for i, sessions in rows
    ]


@router.get("/sessions/{session_id}", dependencies=[Depends(require_recruiter)])
async def get_session_report(session_id: uuid.UUID, request: Request) -> dict:
    """Status, ordered transcript, verified evaluation, flags, timing and the recruiter's decision.

    The evaluation is advisory evidence. There is no recommendation field: `decision` is only what
    the recruiter saved, and nothing here sets it.
    """
    db = request.app.state.db
    try:
        s = await store.get_session(db, session_id)
        interview = await store.get_interview(db, s.interview_id)
    except store.NotFound:
        raise HTTPException(404, "session not found") from None
    transcript = [
        {"event_id": e.id, "seq": e.seq, "speaker": e.speaker, "kind": e.kind, "text": e.text, "created_at": e.created_at}
        for e in await store.list_events(db, session_id)
        if e.kind in ("answer", "playout") and e.text
    ]
    row = await store.get_evaluation(db, session_id)
    if row is not None:
        evaluation = {
            "state": "complete",
            "model": row["model"],
            "prompt_version": row["prompt_version"],
            "rubric_version": row["rubric_version"],
            "transcript_hash": row["transcript_hash"],
            "score": row["score"],
            "coverage": row["coverage"],
            "flags": row["flags"],
            "report": row["verified_report"],
        }
    else:
        job = await store.evaluation_job(db, session_id)
        state = {"pending": "pending", "claimed": "pending", "failed": "failed"}.get(job["state"] if job else "", "not_started")
        evaluation = {"state": state, "attempts": job["attempts"] if job else 0, "error": job["last_error"] if job else None}
    return {
        "id": s.id,
        "status": s.status,
        "role": interview.role,
        "duration_s": interview.duration_s,
        "timing": {"started_at": s.started_at, "deadline_at": s.deadline_at, "ended_at": s.ended_at, "end_reason": s.end_reason},
        "decision": s.decision,
        "decided_at": s.decided_at,
        "transcript": transcript,
        "evaluation": evaluation,
    }


@router.get("/interviews/{interview_id}", dependencies=[Depends(require_recruiter)])
async def get_interview(interview_id: uuid.UUID, request: Request) -> dict:
    """The saved plan (criteria, questions, anchors) and the interview's sessions."""
    for i, sessions in await store.list_interviews(request.app.state.db):
        if i.id == interview_id:
            return {
                "id": i.id,
                "role": i.role,
                "duration_s": i.duration_s,
                "created_at": i.created_at,
                "plan": i.plan.model_dump(mode="json"),
                "prompt_version": i.prompt_version,
                "live_model": i.live_model,
                "sessions": [_session_view(s) for s in sessions],
            }
    raise HTTPException(status_code=404, detail="interview not found")


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["advance", "reject"]


@router.delete("/interviews/{interview_id}", dependencies=[Depends(require_recruiter)])
async def delete_interview(interview_id: uuid.UUID, request: Request) -> dict:
    """Permanent. Refused while any session is active; otherwise everything under the interview goes."""
    try:
        counts = await store.delete_interview(request.app.state.db, interview_id)
    except store.NotFound:
        raise HTTPException(status_code=404, detail="interview not found") from None
    except store.ActiveSession:
        raise HTTPException(
            status_code=409, detail="This interview has an active session. Wait for it to finish, then delete it."
        ) from None
    logger.info("interview_deleted sessions=%d", counts["sessions"])
    return {"deleted": True, **counts}


@router.put("/sessions/{session_id}/decision", dependencies=[Depends(require_recruiter)])
async def save_decision(session_id: uuid.UUID, body: DecisionRequest, request: Request) -> dict:
    """The recruiter's own decision. Nothing in the system sets it automatically."""
    try:
        s = await store.record_decision(request.app.state.db, session_id, body.decision, datetime.now(UTC))
    except store.NotFound:
        raise HTTPException(status_code=404, detail="session not found") from None
    except store.InvalidState as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"decision": s.decision, "decided_at": s.decided_at}


@router.post("/interviews/{interview_id}/invites", dependencies=[Depends(require_recruiter)])
async def create_invite(interview_id: uuid.UUID, request: Request) -> dict:
    state = request.app.state
    try:
        await store.get_interview(state.db, interview_id)
    except store.NotFound:
        raise HTTPException(status_code=404, detail="interview not found") from None
    secret = new_invite_secret()
    expires_at = datetime.now(UTC) + INVITE_TTL
    session = await store.create_session(state.db, interview_id, invite_hash(secret), expires_at)
    # The secret travels in the URL fragment, so it never reaches a server log. It is shown once.
    return {
        "session_id": session.id,
        "url": f"{state.settings.web_origin.rstrip('/')}{LOBBY_PATH}#{secret}",
        "expires_at": session.expires_at,
    }


# --- candidate ---------------------------------------------------------------------------


def _require_unexpired(session: SessionRecord) -> None:
    if session.expires_at <= datetime.now(UTC):
        raise HTTPException(status_code=410, detail="this invite has expired")


@router.get("/candidate")
async def candidate_details(request: Request, session: SessionRecord = Depends(invite_session)) -> dict:
    _require_unexpired(session)
    interview = await store.get_interview(request.app.state.db, session.interview_id)
    return {
        "role": interview.role,
        "duration_s": interview.duration_s,
        "disclosure_version": request.app.state.settings.consent_version,
        "disclosure": DISCLOSURE,
        "status": session.status,
        "deadline_at": session.deadline_at,
        "ended_at": session.ended_at,
        "end_reason": session.end_reason,
    }


@router.post("/candidate/join")
async def candidate_join(
    body: JoinRequest, request: Request, session: SessionRecord = Depends(invite_session)
) -> dict:
    state = request.app.state
    _require_unexpired(session)
    if session.status == "completed" or session.stop_requested:
        raise HTTPException(status_code=409, detail="this interview has ended")
    if not body.consent:
        raise HTTPException(status_code=403, detail="consent is required to join")
    if body.policy_version != state.settings.consent_version:
        raise HTTPException(status_code=409, detail="the disclosure version has changed; review it again")

    # Consent is committed before any room, dispatch or token exists.
    try:
        session = await store.record_consent(state.db, session.id, body.policy_version, datetime.now(UTC))
    except store.SessionCompleted:
        raise HTTPException(status_code=409, detail="this interview has ended") from None

    identity = f"candidate-{session.id.hex}"
    try:
        await state.gateway.ensure_dispatch(session.room, session.id)
        token = state.gateway.token(session.room, identity)
    except Exception as exc:
        logger.error("join_livekit_failed error=%s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="the interview service is unavailable; try again") from None
    return {
        "url": state.settings.livekit_url,
        "token": token,
        "room": session.room,
        "identity": identity,
        "session_id": session.id,
        "status": session.status,
        "deadline_at": session.deadline_at,
    }


@router.post("/candidate/end")
async def candidate_end(request: Request, session: SessionRecord = Depends(invite_session)) -> dict:
    """Persist the stop request. The agent polls it and finalizes. Repeats are safe."""
    updated = await store.request_stop(request.app.state.db, session.id)
    return {"status": updated.status, "stop_requested": updated.stop_requested or updated.status == "completed"}
