"""PostgreSQL schema (SQLAlchemy Core) and engine for the private `parakh` schema.

The Alembic revision in `migrations/versions/` creates exactly these tables. UUID keys, UTC
timestamps, JSONB for validated structured fields. Tables never live in `public`, which the
Supabase Data API exposes to browsers.
"""

import asyncio
import os
import sys
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    TypeDecorator,
    UniqueConstraint,
    Uuid,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

if sys.platform == "win32":
    # psycopg's async mode cannot run on Windows' default ProactorEventLoop. Every process that
    # reaches the database imports this module before it creates its event loop.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

SCHEMA = "parakh"

SESSION_STATUSES = ("invited", "active", "completed")
EVENT_KINDS = ("answer", "reply_planned", "playout", "session_started", "ownership", "session_ended")
TRANSCRIPT_KINDS = ("answer", "playout")
JOB_KINDS = ("analyze", "evaluate")
JOB_STATES = ("pending", "claimed", "done", "failed")
DECISIONS = ("advance", "reject")


class UTCDateTime(TypeDecorator):
    """timestamptz that accepts only aware datetimes and always returns UTC."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("naive datetime; use an aware UTC datetime")
        return value.astimezone(UTC) if value is not None else None

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        # SQLite (tests) stores no offset; values were written as UTC.
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


Json = JSON().with_variant(JSONB(), "postgresql")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


metadata = MetaData(
    schema=SCHEMA,
    naming_convention={
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    },
)

interviews = Table(
    "interviews",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("role", Text, nullable=False),
    Column("jd", Text, nullable=False),
    Column("duration_s", Integer, nullable=False),
    Column("plan_json", Json, nullable=False),
    Column("prompt_version", Text, nullable=False),
    Column("live_model", Text, nullable=False),
    Column("created_at", UTCDateTime, nullable=False, server_default=func.now()),
    CheckConstraint("duration_s BETWEEN 300 AND 1800", name="duration"),
)

sessions = Table(
    "sessions",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("interview_id", Uuid, ForeignKey("interviews.id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("invite_hash", Text, nullable=False, unique=True),
    Column("expires_at", UTCDateTime, nullable=False),
    Column("consent_at", UTCDateTime),
    Column("policy_version", Text),
    Column("status", Text, nullable=False, server_default="invited"),
    Column("room", Text, nullable=False, unique=True),
    Column("started_at", UTCDateTime),
    Column("deadline_at", UTCDateTime),
    Column("snapshot", Json),
    Column("version", Integer, nullable=False, server_default="0"),
    Column("owner", Text),
    Column("epoch", Integer, nullable=False, server_default="0"),
    Column("stop_requested", Boolean, nullable=False, server_default=false()),
    Column("ended_at", UTCDateTime),
    Column("end_reason", Text),
    Column("decision", Text),
    Column("decided_at", UTCDateTime),
    Column("created_at", UTCDateTime, nullable=False, server_default=func.now()),
    CheckConstraint(_in("status", SESSION_STATUSES), name="status"),
    CheckConstraint(f"decision IS NULL OR {_in('decision', DECISIONS)}", name="decision"),
    CheckConstraint("(started_at IS NULL) = (deadline_at IS NULL)", name="started_with_deadline"),
    CheckConstraint("status = 'invited' OR deadline_at IS NOT NULL", name="active_has_deadline"),
    CheckConstraint("status <> 'completed' OR ended_at IS NOT NULL", name="completed_has_end"),
)

events = Table(
    "events",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("session_id", Uuid, ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("event_key", Text, nullable=False),
    Column("turn_id", Text),
    Column("kind", Text, nullable=False),
    Column("speaker", Text),
    Column("text", Text),
    Column("payload", Json),
    Column("created_at", UTCDateTime, nullable=False, server_default=func.now()),
    UniqueConstraint("session_id", "seq"),
    UniqueConstraint("session_id", "event_key"),
    CheckConstraint("seq > 0", name="seq_positive"),
    CheckConstraint(_in("kind", EVENT_KINDS), name="kind"),
    CheckConstraint("speaker IS NULL OR speaker IN ('candidate', 'agent')", name="speaker"),
)

ledger_entries = Table(
    "ledger_entries",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("session_id", Uuid, ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("candidate_event_id", Uuid, ForeignKey("events.id", ondelete="RESTRICT"), nullable=False),
    Column("criterion_id", Text, nullable=False),
    Column("evidence_json", Json, nullable=False),
    Column("gaps", Json, nullable=False),
    Column("coverage", Float, nullable=False),
    Column("created_at", UTCDateTime, nullable=False, server_default=func.now()),
    UniqueConstraint("candidate_event_id", "criterion_id"),
    CheckConstraint("coverage >= 0 AND coverage <= 1", name="coverage"),
)

jobs = Table(
    "jobs",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("session_id", Uuid, ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=False),
    Column("kind", Text, nullable=False),
    Column("dedupe_key", Text, nullable=False, unique=True),
    Column("state", Text, nullable=False, server_default="pending"),
    Column("due_at", UTCDateTime, nullable=False),
    Column("claim_until", UTCDateTime),
    Column("claim_token", Uuid),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("last_error", Text),
    Column("created_at", UTCDateTime, nullable=False, server_default=func.now()),
    Index(None, "state", "due_at"),
    CheckConstraint(_in("kind", JOB_KINDS), name="kind"),
    CheckConstraint(_in("state", JOB_STATES), name="state"),
)

evaluations = Table(
    "evaluations",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("session_id", Uuid, ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=False, unique=True),
    Column("transcript_hash", Text, nullable=False),
    Column("rubric_version", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("prompt_version", Text, nullable=False),
    Column("runs_json", Json, nullable=False),
    Column("verified_report", Json),
    Column("flags", Json, nullable=False),
    Column("score", Float),
    Column("coverage", Float),
    Column("created_at", UTCDateTime, nullable=False, server_default=func.now()),
    CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)", name="score"),
    CheckConstraint("coverage IS NULL OR (coverage >= 0 AND coverage <= 1)", name="coverage"),
)


def make_engine(url: str | None = None) -> AsyncEngine:
    """Small pool per process. Prepared statements off for the Supabase transaction pooler."""
    url = url or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return create_async_engine(
        url,
        pool_size=2,
        max_overflow=2,
        pool_pre_ping=True,
        connect_args={"prepare_threshold": None},
    )
