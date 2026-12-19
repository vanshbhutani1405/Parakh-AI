"""Postgres-backed job queue: claim, finish and retry. Restart-safe, no locks held during inference.

A claim sets a token and a lease in its own short transaction, so the model call runs with no
transaction open. A job is finalized only by the holder of the matching token. An expired lease is
reclaimed by the next claim; a job whose attempts are used up is marked failed instead. Errors are
stored as short codes, never as provider or candidate text.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db import jobs

MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Job:
    id: uuid.UUID
    session_id: uuid.UUID
    kind: str
    dedupe_key: str
    token: uuid.UUID
    attempts: int
    """Attempts including this one."""


async def claim(db: AsyncEngine, kind: str, now: datetime, lease_s: float) -> Job | None:
    """Claim the oldest due job of a kind, or None."""
    async with db.begin() as conn:
        await conn.execute(
            update(jobs)
            .where(jobs.c.kind == kind, jobs.c.state == "claimed", jobs.c.claim_until < now, jobs.c.attempts >= MAX_ATTEMPTS)
            .values(state="failed", last_error="lease_expired", claim_token=None, claim_until=None)
        )
        row = (
            await conn.execute(
                select(jobs)
                .where(
                    jobs.c.kind == kind,
                    jobs.c.attempts < MAX_ATTEMPTS,
                    or_(
                        and_(jobs.c.state == "pending", jobs.c.due_at <= now),
                        and_(jobs.c.state == "claimed", jobs.c.claim_until < now),
                    ),
                )
                .order_by(jobs.c.due_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).mappings().first()
        if row is None:
            return None
        token = uuid.uuid4()
        attempts = row["attempts"] + 1
        await conn.execute(
            update(jobs)
            .where(jobs.c.id == row["id"])
            .values(state="claimed", claim_token=token, claim_until=now + timedelta(seconds=lease_s), attempts=attempts)
        )
        return Job(row["id"], row["session_id"], row["kind"], row["dedupe_key"], token, attempts)


async def _finalize(db: AsyncEngine, job: Job, **values) -> bool:
    async with db.begin() as conn:
        result = await conn.execute(
            update(jobs)
            .where(jobs.c.id == job.id, jobs.c.state == "claimed", jobs.c.claim_token == job.token)
            .values(claim_token=None, claim_until=None, **values)
        )
        return result.rowcount == 1


async def finish(db: AsyncEngine, job: Job) -> bool:
    """Mark done. False when the lease was lost to another claimant."""
    return await _finalize(db, job, state="done", last_error=None)


async def fail(db: AsyncEngine, job: Job, error: str) -> bool:
    """Permanent failure: no further attempts."""
    return await _finalize(db, job, state="failed", last_error=error)


async def retry(db: AsyncEngine, job: Job, error: str, due_at: datetime) -> str | None:
    """Return the job to pending at `due_at`, or mark it failed when attempts are used up.

    Returns the new state, or None when the lease was lost.
    """
    if job.attempts >= MAX_ATTEMPTS:
        return "failed" if await _finalize(db, job, state="failed", last_error=error) else None
    return "pending" if await _finalize(db, job, state="pending", last_error=error, due_at=due_at) else None
