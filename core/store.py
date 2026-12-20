"""Database transactions for interviews, sessions and events.

Every session write follows the write rule in one short transaction: lock the session row,
return the existing result for a replayed event key, check status, owner and expected version,
allocate the next seq, append the event, store the snapshot and increment the version.
Callers never hold a transaction across a provider call. Nothing here logs text.
"""

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from sqlalchemy.exc import IntegrityError

from core.guards import DELETE_SETTING
from core.db import DECISIONS, evaluations, events, interviews, jobs, ledger_entries, sessions
from core.plan import InterviewPlan

EventKind = Literal["answer", "reply_planned", "playout", "session_started", "ownership", "session_ended"]
APPEND_KINDS = ("answer", "reply_planned", "playout")


class StoreError(Exception):
    pass


class NotFound(StoreError):
    pass


class NotOwner(StoreError):
    """The writer is not `sessions.owner`: it was superseded and must stop output."""


class VersionConflict(StoreError):
    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"expected version {expected}, session is at {actual}")
        self.expected = expected
        self.actual = actual


class SessionCompleted(StoreError):
    """Late write after completion."""


class ActiveSession(StoreError):
    """An interview with a running or starting session cannot be deleted."""


class InvalidState(StoreError):
    pass


class EventKeyConflict(StoreError):
    """The event key exists with different content."""


class InterviewRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    role: str
    duration_s: int
    plan: InterviewPlan
    prompt_version: str
    live_model: str
    created_at: datetime


class SessionRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    interview_id: uuid.UUID
    status: str
    room: str
    expires_at: datetime
    consent_at: datetime | None
    policy_version: str | None
    started_at: datetime | None
    deadline_at: datetime | None
    snapshot: dict[str, Any] | None
    version: int
    owner: str | None
    epoch: int
    stop_requested: bool
    ended_at: datetime | None
    end_reason: str | None
    decision: str | None
    decided_at: datetime | None


class NewEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event_key: str
    kind: EventKind
    turn_id: str | None = None
    speaker: Literal["candidate", "agent"] | None = None
    text: str | None = None
    payload: dict[str, Any] | None = None


class EventRecord(NewEvent):
    id: uuid.UUID
    seq: int
    created_at: datetime


class WriteResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    event: EventRecord
    version: int
    """Session version after the write. Pass it as `expected_version` next time."""
    replayed: bool


# --- interviews and sessions ------------------------------------------------------------


async def create_interview(
    db: AsyncEngine, plan: InterviewPlan, jd: str, prompt_version: str, live_model: str
) -> uuid.UUID:
    interview_id = uuid.uuid4()
    async with db.begin() as conn:
        await conn.execute(
            insert(interviews).values(
                id=interview_id,
                role=plan.role,
                jd=jd,
                duration_s=plan.duration_s,
                plan_json=plan.model_dump(mode="json"),
                prompt_version=prompt_version,
                live_model=live_model,
            )
        )
    return interview_id


async def get_interview(db: AsyncEngine, interview_id: uuid.UUID) -> InterviewRecord:
    async with db.connect() as conn:
        row = (await conn.execute(select(interviews).where(interviews.c.id == interview_id))).mappings().first()
    if row is None:
        raise NotFound(f"interview {interview_id}")
    return InterviewRecord(
        id=row["id"],
        role=row["role"],
        duration_s=row["duration_s"],
        plan=InterviewPlan.model_validate(row["plan_json"]),
        prompt_version=row["prompt_version"],
        live_model=row["live_model"],
        created_at=row["created_at"],
    )


async def list_interviews(db: AsyncEngine) -> list[tuple[InterviewRecord, list[SessionRecord]]]:
    """Every interview, newest first, with its sessions in creation order."""
    async with db.connect() as conn:
        interview_rows = (await conn.execute(select(interviews).order_by(interviews.c.created_at.desc()))).mappings().all()
        session_rows = (await conn.execute(select(sessions).order_by(sessions.c.created_at))).mappings().all()
    by_interview: dict[uuid.UUID, list[SessionRecord]] = {}
    for r in session_rows:
        by_interview.setdefault(r["interview_id"], []).append(
            SessionRecord.model_validate({k: r[k] for k in SessionRecord.model_fields})
        )
    return [
        (
            InterviewRecord(
                id=r["id"],
                role=r["role"],
                duration_s=r["duration_s"],
                plan=InterviewPlan.model_validate(r["plan_json"]),
                prompt_version=r["prompt_version"],
                live_model=r["live_model"],
                created_at=r["created_at"],
            ),
            by_interview.get(r["id"], []),
        )
        for r in interview_rows
    ]


async def create_session(
    db: AsyncEngine, interview_id: uuid.UUID, invite_hash: str, expires_at: datetime
) -> SessionRecord:
    session_id = uuid.uuid4()
    async with db.begin() as conn:
        await conn.execute(
            insert(sessions).values(
                id=session_id,
                interview_id=interview_id,
                invite_hash=invite_hash,
                expires_at=expires_at,
                room=f"parakh-{session_id.hex}",
            )
        )
    return await get_session(db, session_id)


async def get_session(db: AsyncEngine, session_id: uuid.UUID) -> SessionRecord:
    async with db.connect() as conn:
        return await _session(conn, session_id, lock=False)


async def get_session_by_invite(db: AsyncEngine, invite_hash: str) -> SessionRecord:
    async with db.connect() as conn:
        row = (await conn.execute(select(sessions).where(sessions.c.invite_hash == invite_hash))).mappings().first()
    if row is None:
        raise NotFound("invite")
    return SessionRecord.model_validate({k: row[k] for k in SessionRecord.model_fields})


# API-side session writes. They never touch `version` or `snapshot`, which belong to the agent
# owner: bumping the version would make the running agent fail its next write and stop.


async def record_consent(db: AsyncEngine, session_id: uuid.UUID, policy_version: str, at: datetime) -> SessionRecord:
    """Persist acceptance of a policy version. A repeat with the same version keeps the original time."""
    async with db.begin() as conn:
        s = await _session(conn, session_id, lock=True)
        if s.status == "completed":
            raise SessionCompleted(f"session {session_id} is completed")
        if s.consent_at is None or s.policy_version != policy_version:
            await conn.execute(
                update(sessions).where(sessions.c.id == session_id).values(consent_at=at, policy_version=policy_version)
            )
        return await _session(conn, session_id, lock=False)


async def request_stop(db: AsyncEngine, session_id: uuid.UUID) -> SessionRecord:
    """Candidate stop. Completes an active session and enqueues its evaluation in one transaction.

    The agent's snapshot and `version` are left alone, so its later writes fail the completed check
    instead of racing this one. A session that has not started only records the request. Repeats are safe.
    """
    async with db.begin() as conn:
        s = await _session(conn, session_id, lock=True)
        if s.status == "completed":
            return s
        values: dict[str, Any] = {"stop_requested": True}
        if s.status == "active":
            ended_at = datetime.now(UTC)
            values.update(status="completed", ended_at=ended_at, end_reason="stopped")
            await _append(
                conn,
                session_id,
                NewEvent(
                    event_key="session_ended",
                    kind="session_ended",
                    payload={"end_reason": "stopped", "ended_at": ended_at.isoformat()},
                ),
            )
            await _enqueue(conn, session_id, "evaluate", f"evaluate:{session_id}")
        await conn.execute(update(sessions).where(sessions.c.id == session_id).values(**values))
        return await _session(conn, session_id, lock=False)


async def delete_interview(db: AsyncEngine, interview_id: uuid.UUID) -> dict[str, int]:
    """Permanently delete an interview and everything under it, in one transaction.

    The interview row is locked first (a new invite or session needs a share lock on it), then every
    session row (the agent's start, claim and writes lock the session), so no session can become active
    between the check and the delete. Active means status `active`, or an agent has claimed a session
    that is not completed yet. Any failure rolls everything back. On PostgreSQL the events trigger is
    opened only for this interview, only for this transaction (see `core.guards`).
    """
    async with db.begin() as conn:
        found = (await conn.execute(select(interviews.c.id).where(interviews.c.id == interview_id).with_for_update())).first()
        if found is None:
            raise NotFound(f"interview {interview_id}")
        rows = (
            await conn.execute(select(sessions).where(sessions.c.interview_id == interview_id).with_for_update())
        ).mappings().all()
        if any(r["status"] == "active" or (r["status"] != "completed" and r["owner"] is not None) for r in rows):
            raise ActiveSession("an interview with an active session cannot be deleted")
        ids = [r["id"] for r in rows]
        if conn.dialect.name == "postgresql":
            await conn.execute(text("SELECT set_config(:name, :value, true)"), {"name": DELETE_SETTING, "value": str(interview_id)})
        counts = {"sessions": len(ids)}
        if ids:
            counts["evaluations"] = (await conn.execute(delete(evaluations).where(evaluations.c.session_id.in_(ids)))).rowcount
            counts["ledger_entries"] = (await conn.execute(delete(ledger_entries).where(ledger_entries.c.session_id.in_(ids)))).rowcount
            counts["jobs"] = (await conn.execute(delete(jobs).where(jobs.c.session_id.in_(ids)))).rowcount
            counts["events"] = (await conn.execute(delete(events).where(events.c.session_id.in_(ids)))).rowcount
            await conn.execute(delete(sessions).where(sessions.c.id.in_(ids)))
        await conn.execute(delete(interviews).where(interviews.c.id == interview_id))
        return counts


async def record_decision(
    db: AsyncEngine, session_id: uuid.UUID, decision: str, at: datetime
) -> SessionRecord:
    """Save the recruiter's decision on a completed session. Only a person calls this.

    A repeat of the same decision keeps its original time. Like the other API writes it never
    touches `version` or `snapshot`.
    """
    if decision not in DECISIONS:
        raise InvalidState(f"unknown decision {decision!r}")
    async with db.begin() as conn:
        s = await _session(conn, session_id, lock=True)
        if s.status != "completed":
            raise InvalidState("a decision can be saved only after the interview is completed")
        if s.decision != decision:
            await conn.execute(update(sessions).where(sessions.c.id == session_id).values(decision=decision, decided_at=at))
        return await _session(conn, session_id, lock=False)


async def claim_ownership(db: AsyncEngine, session_id: uuid.UUID, owner: str) -> SessionRecord:
    """A starting agent takes the session: set owner, increment epoch and version atomically.

    Any later write by the previous owner fails the owner check. Returns the record to restore from.
    """
    async with db.begin() as conn:
        s = await _session(conn, session_id, lock=True)
        if s.status == "completed":
            raise SessionCompleted(f"session {session_id} is completed")
        epoch = s.epoch + 1
        await conn.execute(
            update(sessions)
            .where(sessions.c.id == session_id)
            .values(owner=owner, epoch=epoch, version=s.version + 1)
        )
        await _append(
            conn,
            session_id,
            NewEvent(event_key=f"ownership:{epoch}", kind="ownership", payload={"epoch": epoch}),
        )
        return await _session(conn, session_id, lock=False)


# --- session writes ---------------------------------------------------------------------


async def start_session(
    db: AsyncEngine,
    session_id: uuid.UUID,
    owner: str,
    expected_version: int,
    snapshot: BaseModel,
    started_at: datetime,
    deadline_at: datetime,
) -> WriteResult:
    """Start the clock. The absolute deadline is written here once and never changed."""

    async def check(s: SessionRecord) -> None:
        if s.status != "invited" or s.deadline_at is not None:
            raise InvalidState("session already started; restore it instead")

    return await _write(
        db, session_id, owner, expected_version,
        # The deadline is part of the event, so a start with another deadline is a key conflict, not a replay.
        NewEvent(
            event_key="session_started",
            kind="session_started",
            payload={"started_at": started_at.isoformat(), "deadline_at": deadline_at.isoformat()},
        ),
        snapshot, check,
        {"status": "active", "started_at": started_at, "deadline_at": deadline_at},
    )


async def append_event(
    db: AsyncEngine,
    session_id: uuid.UUID,
    owner: str,
    expected_version: int,
    event: NewEvent,
    snapshot: BaseModel,
) -> WriteResult:
    """Append one answer, planned reply or playout event with the snapshot that follows it.

    A committed answer also enqueues one analyze job in the same transaction.
    """
    if event.kind not in APPEND_KINDS:
        raise InvalidState(f"{event.kind} events are written by their own operation")
    return await _write(db, session_id, owner, expected_version, event, snapshot, _require_active, {})


async def complete_session(
    db: AsyncEngine,
    session_id: uuid.UUID,
    owner: str,
    expected_version: int,
    snapshot: BaseModel,
    end_reason: str,
    ended_at: datetime,
) -> WriteResult:
    """Freeze the session and enqueue `evaluate:{session_id}` atomically."""
    return await _write(
        db, session_id, owner, expected_version,
        NewEvent(
            event_key="session_ended",
            kind="session_ended",
            payload={"end_reason": end_reason, "ended_at": ended_at.isoformat()},
        ),
        snapshot, _require_active,
        {"status": "completed", "ended_at": ended_at, "end_reason": end_reason},
    )


async def list_events(db: AsyncEngine, session_id: uuid.UUID, after_seq: int = 0) -> list[EventRecord]:
    async with db.connect() as conn:
        rows = (
            await conn.execute(
                select(events)
                .where(events.c.session_id == session_id, events.c.seq > after_seq)
                .order_by(events.c.seq)
            )
        ).mappings()
        return [_event(r) for r in rows]


async def latest_answer_seq(db: AsyncEngine, session_id: uuid.UUID) -> int:
    """Seq of the newest committed answer, or 0. Used to find an answer still needing a reply."""
    async with db.connect() as conn:
        value = await conn.scalar(
            select(func.max(events.c.seq)).where(events.c.session_id == session_id, events.c.kind == "answer")
        )
    return value or 0


# --- evidence ledger --------------------------------------------------------------------
# Read-only access to events plus inserts into `ledger_entries`. Nothing here writes sessions or
# events, so the Analyst cannot affect progression, the deadline, the snapshot or any reply.


class AnalysisInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    answer: EventRecord
    question: str | None
    """The last agent speech delivered before the answer, as actually spoken."""
    plan: InterviewPlan


class LedgerEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    criterion_id: str
    evidence: dict[str, Any]
    gaps: list[str]
    coverage: float


async def analysis_input(db: AsyncEngine, session_id: uuid.UUID, event_id: uuid.UUID) -> AnalysisInput:
    """What the Analyst needs for one committed candidate answer. NotFound if it is not one."""
    async with db.connect() as conn:
        row = (
            await conn.execute(
                select(events).where(
                    events.c.id == event_id,
                    events.c.session_id == session_id,
                    events.c.kind == "answer",
                    events.c.speaker == "candidate",
                )
            )
        ).mappings().first()
        if row is None:
            raise NotFound(f"answer {event_id}")
        answer = _event(row)
        plan_json = await conn.scalar(
            select(interviews.c.plan_json)
            .select_from(sessions.join(interviews, sessions.c.interview_id == interviews.c.id))
            .where(sessions.c.id == session_id)
        )
        question = await conn.scalar(
            select(events.c.text)
            .where(
                events.c.session_id == session_id,
                events.c.kind == "playout",
                events.c.seq < answer.seq,
                events.c.text.is_not(None),
            )
            .order_by(events.c.seq.desc())
            .limit(1)
        )
    return AnalysisInput(answer=answer, question=question or None, plan=InterviewPlan.model_validate(plan_json))


async def append_ledger(
    db: AsyncEngine, session_id: uuid.UUID, event_id: uuid.UUID, entries: list[LedgerEntry]
) -> int:
    """Insert entries not already stored for (event, criterion). Safe to repeat; returns rows added."""
    async with db.begin() as conn:
        have = set(
            (await conn.scalars(select(ledger_entries.c.criterion_id).where(ledger_entries.c.candidate_event_id == event_id))).all()
        )
        fresh = [e for e in entries if e.criterion_id not in have]
        for e in fresh:
            await conn.execute(
                insert(ledger_entries).values(
                    id=uuid.uuid4(),
                    session_id=session_id,
                    candidate_event_id=event_id,
                    criterion_id=e.criterion_id,
                    evidence_json=e.evidence,
                    gaps=e.gaps,
                    coverage=e.coverage,
                )
            )
        return len(fresh)


async def ledger_has(db: AsyncEngine, event_id: uuid.UUID) -> bool:
    async with db.connect() as conn:
        return bool(
            await conn.scalar(select(func.count()).select_from(ledger_entries).where(ledger_entries.c.candidate_event_id == event_id))
        )


async def list_ledger(db: AsyncEngine, session_id: uuid.UUID) -> list[dict[str, Any]]:
    """Ledger rows in source order (event seq), then criterion."""
    async with db.connect() as conn:
        rows = (
            await conn.execute(
                select(
                    events.c.seq,
                    ledger_entries.c.candidate_event_id,
                    ledger_entries.c.criterion_id,
                    ledger_entries.c.evidence_json,
                    ledger_entries.c.gaps,
                    ledger_entries.c.coverage,
                )
                .select_from(ledger_entries.join(events, ledger_entries.c.candidate_event_id == events.c.id))
                .where(ledger_entries.c.session_id == session_id)
                .order_by(events.c.seq, ledger_entries.c.criterion_id)
            )
        ).mappings()
        return [dict(r) for r in rows]


# --- evaluation -------------------------------------------------------------------------
# One `evaluations` row per session, written once by the Evaluator. Reads of sessions and events
# are read-only; nothing here changes the decision, which only the recruiter sets.


async def get_evaluation(db: AsyncEngine, session_id: uuid.UUID) -> dict[str, Any] | None:
    async with db.connect() as conn:
        row = (await conn.execute(select(evaluations).where(evaluations.c.session_id == session_id))).mappings().first()
    return dict(row) if row is not None else None


async def save_evaluation(db: AsyncEngine, session_id: uuid.UUID, values: dict[str, Any]) -> bool:
    """Insert the evaluation once. False when one already exists (a repeat or a lost race)."""
    try:
        async with db.begin() as conn:
            if await conn.scalar(select(func.count()).select_from(evaluations).where(evaluations.c.session_id == session_id)):
                return False
            await conn.execute(insert(evaluations).values(id=uuid.uuid4(), session_id=session_id, **values))
        return True
    except IntegrityError:
        return False


async def evaluation_job(db: AsyncEngine, session_id: uuid.UUID) -> dict[str, Any] | None:
    """State of the session's evaluate job, for the report when no evaluation exists yet."""
    async with db.connect() as conn:
        row = (
            await conn.execute(
                select(jobs.c.state, jobs.c.attempts, jobs.c.last_error).where(jobs.c.dedupe_key == f"evaluate:{session_id}")
            )
        ).mappings().first()
    return dict(row) if row is not None else None


# --- internals --------------------------------------------------------------------------


async def _require_active(s: SessionRecord) -> None:
    if s.status != "active":
        raise InvalidState(f"session is {s.status}, not active")


async def _write(
    db: AsyncEngine,
    session_id: uuid.UUID,
    owner: str,
    expected_version: int,
    event: NewEvent,
    snapshot: BaseModel,
    check,
    session_values: dict[str, Any],
) -> WriteResult:
    async with db.begin() as conn:
        s = await _session(conn, session_id, lock=True)
        existing = (
            await conn.execute(
                select(events).where(events.c.session_id == session_id, events.c.event_key == event.event_key)
            )
        ).mappings().first()
        if existing is not None:
            record = _event(existing)
            if NewEvent.model_validate(record.model_dump(include=set(NewEvent.model_fields))) != event:
                raise EventKeyConflict(f"event key {event.event_key} exists with different content")
            return WriteResult(event=record, version=s.version, replayed=True)

        if s.status == "completed":
            raise SessionCompleted(f"session {session_id} is completed")
        if s.owner != owner:
            raise NotOwner(f"session {session_id} is owned by another agent")
        if s.version != expected_version:
            raise VersionConflict(expected_version, s.version)
        await check(s)

        record = await _append(conn, session_id, event)
        version = s.version + 1
        await conn.execute(
            update(sessions)
            .where(sessions.c.id == session_id)
            .values(snapshot=snapshot.model_dump(mode="json"), version=version, **session_values)
        )
        if event.kind == "answer":
            await _enqueue(conn, session_id, "analyze", f"analyze:{record.id}")
        if event.kind == "session_ended":
            await _enqueue(conn, session_id, "evaluate", f"evaluate:{session_id}")
        return WriteResult(event=record, version=version, replayed=False)


async def _append(conn: AsyncConnection, session_id: uuid.UUID, event: NewEvent) -> EventRecord:
    """Append under the session row lock, so max(seq) + 1 is safe; the unique key is the backstop."""
    seq = (await conn.scalar(select(func.max(events.c.seq)).where(events.c.session_id == session_id)) or 0) + 1
    row = (
        await conn.execute(
            insert(events)
            .values(id=uuid.uuid4(), session_id=session_id, seq=seq, **event.model_dump())
            .returning(*events.c)
        )
    ).mappings().one()
    return _event(row)


async def _enqueue(conn: AsyncConnection, session_id: uuid.UUID, kind: str, dedupe_key: str) -> None:
    await conn.execute(
        insert(jobs).values(id=uuid.uuid4(), session_id=session_id, kind=kind, dedupe_key=dedupe_key, due_at=func.now())
    )


async def _session(conn: AsyncConnection, session_id: uuid.UUID, lock: bool) -> SessionRecord:
    query = select(sessions).where(sessions.c.id == session_id)
    row = (await conn.execute(query.with_for_update() if lock else query)).mappings().first()
    if row is None:
        raise NotFound(f"session {session_id}")
    return SessionRecord.model_validate({k: row[k] for k in SessionRecord.model_fields})


def _event(row) -> EventRecord:
    return EventRecord.model_validate({k: row[k] for k in EventRecord.model_fields})
