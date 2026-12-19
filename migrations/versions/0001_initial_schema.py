"""Initial schema: interviews, sessions, events, ledger_entries, jobs, evaluations.

Revision ID: 0001
Revises:
Create Date: 2026-12-19
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

S = "parakh"
NOW = sa.text("now()")


def _ts(name: str, nullable: bool = True, **kw) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, **kw)


def upgrade() -> None:
    op.create_table(
        "interviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("jd", sa.Text(), nullable=False),
        sa.Column("duration_s", sa.Integer(), nullable=False),
        sa.Column("plan_json", postgresql.JSONB(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("live_model", sa.Text(), nullable=False),
        _ts("created_at", nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name="pk_interviews"),
        sa.CheckConstraint("duration_s BETWEEN 300 AND 1800", name="ck_interviews_duration"),
        schema=S,
    )
    op.create_table(
        "sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("interview_id", sa.Uuid(), nullable=False),
        sa.Column("invite_hash", sa.Text(), nullable=False),
        _ts("expires_at", nullable=False),
        _ts("consent_at"),
        sa.Column("policy_version", sa.Text()),
        sa.Column("status", sa.Text(), nullable=False, server_default="invited"),
        sa.Column("room", sa.Text(), nullable=False),
        _ts("started_at"),
        _ts("deadline_at"),
        sa.Column("snapshot", postgresql.JSONB()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("owner", sa.Text()),
        sa.Column("epoch", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("stop_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        _ts("ended_at"),
        sa.Column("end_reason", sa.Text()),
        sa.Column("decision", sa.Text()),
        _ts("decided_at"),
        _ts("created_at", nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name="pk_sessions"),
        sa.ForeignKeyConstraint(["interview_id"], [f"{S}.interviews.id"], name="fk_sessions_interview_id", ondelete="RESTRICT"),
        sa.UniqueConstraint("invite_hash", name="uq_sessions_invite_hash"),
        sa.UniqueConstraint("room", name="uq_sessions_room"),
        sa.CheckConstraint("status IN ('invited', 'active', 'completed')", name="ck_sessions_status"),
        sa.CheckConstraint("decision IS NULL OR decision IN ('advance', 'reject')", name="ck_sessions_decision"),
        sa.CheckConstraint("(started_at IS NULL) = (deadline_at IS NULL)", name="ck_sessions_started_with_deadline"),
        sa.CheckConstraint("status = 'invited' OR deadline_at IS NOT NULL", name="ck_sessions_active_has_deadline"),
        sa.CheckConstraint("status <> 'completed' OR ended_at IS NOT NULL", name="ck_sessions_completed_has_end"),
        schema=S,
    )
    op.create_index("ix_sessions_interview_id", "sessions", ["interview_id"], schema=S)
    op.create_table(
        "events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_key", sa.Text(), nullable=False),
        sa.Column("turn_id", sa.Text()),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("speaker", sa.Text()),
        sa.Column("text", sa.Text()),
        sa.Column("payload", postgresql.JSONB()),
        _ts("created_at", nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name="pk_events"),
        sa.ForeignKeyConstraint(["session_id"], [f"{S}.sessions.id"], name="fk_events_session_id", ondelete="RESTRICT"),
        sa.UniqueConstraint("session_id", "seq", name="uq_events_session_id_seq"),
        sa.UniqueConstraint("session_id", "event_key", name="uq_events_session_id_event_key"),
        sa.CheckConstraint("seq > 0", name="ck_events_seq_positive"),
        sa.CheckConstraint(
            "kind IN ('answer', 'reply_planned', 'playout', 'session_started', 'ownership', 'session_ended')",
            name="ck_events_kind",
        ),
        sa.CheckConstraint("speaker IS NULL OR speaker IN ('candidate', 'agent')", name="ck_events_speaker"),
        schema=S,
    )
    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("candidate_event_id", sa.Uuid(), nullable=False),
        sa.Column("criterion_id", sa.Text(), nullable=False),
        sa.Column("evidence_json", postgresql.JSONB(), nullable=False),
        sa.Column("gaps", postgresql.JSONB(), nullable=False),
        sa.Column("coverage", sa.Float(), nullable=False),
        _ts("created_at", nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name="pk_ledger_entries"),
        sa.ForeignKeyConstraint(["session_id"], [f"{S}.sessions.id"], name="fk_ledger_entries_session_id", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["candidate_event_id"], [f"{S}.events.id"], name="fk_ledger_entries_candidate_event_id", ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("candidate_event_id", "criterion_id", name="uq_ledger_entries_candidate_event_id_criterion_id"),
        sa.CheckConstraint("coverage >= 0 AND coverage <= 1", name="ck_ledger_entries_coverage"),
        schema=S,
    )
    op.create_index("ix_ledger_entries_session_id", "ledger_entries", ["session_id"], schema=S)
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="pending"),
        _ts("due_at", nullable=False),
        _ts("claim_until"),
        sa.Column("claim_token", sa.Uuid()),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text()),
        _ts("created_at", nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name="pk_jobs"),
        sa.ForeignKeyConstraint(["session_id"], [f"{S}.sessions.id"], name="fk_jobs_session_id", ondelete="RESTRICT"),
        sa.UniqueConstraint("dedupe_key", name="uq_jobs_dedupe_key"),
        sa.CheckConstraint("kind IN ('analyze', 'evaluate')", name="ck_jobs_kind"),
        sa.CheckConstraint("state IN ('pending', 'claimed', 'done', 'failed')", name="ck_jobs_state"),
        schema=S,
    )
    op.create_index("ix_jobs_state_due_at", "jobs", ["state", "due_at"], schema=S)
    op.create_table(
        "evaluations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("transcript_hash", sa.Text(), nullable=False),
        sa.Column("rubric_version", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("runs_json", postgresql.JSONB(), nullable=False),
        sa.Column("verified_report", postgresql.JSONB()),
        sa.Column("flags", postgresql.JSONB(), nullable=False),
        sa.Column("score", sa.Float()),
        sa.Column("coverage", sa.Float()),
        _ts("created_at", nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name="pk_evaluations"),
        sa.ForeignKeyConstraint(["session_id"], [f"{S}.sessions.id"], name="fk_evaluations_session_id", ondelete="RESTRICT"),
        sa.UniqueConstraint("session_id", name="uq_evaluations_session_id"),
        sa.CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)", name="ck_evaluations_score"),
        sa.CheckConstraint("coverage IS NULL OR (coverage >= 0 AND coverage <= 1)", name="ck_evaluations_coverage"),
        schema=S,
    )

    # Interviews are immutable and events are append-only, enforced in the database too.
    op.execute(
        f"""
        CREATE FUNCTION {S}.reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% on %.% is not allowed', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME;
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER interviews_immutable BEFORE UPDATE ON {S}.interviews "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.reject_change()"
    )
    op.execute(
        f"CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON {S}.events "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.reject_change()"
    )
    # No browser grants: Supabase's API roles get nothing in this schema. Skipped where they do not exist.
    op.execute(
        f"""
        DO $$
        DECLARE r text;
        BEGIN
            FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                    EXECUTE format('REVOKE ALL ON SCHEMA {S} FROM %I', r);
                    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA {S} FROM %I', r);
                END IF;
            END LOOP;
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER events_append_only ON {S}.events")
    op.execute(f"DROP TRIGGER interviews_immutable ON {S}.interviews")
    op.execute(f"DROP FUNCTION {S}.reject_change()")
    op.drop_table("evaluations", schema=S)
    op.drop_index("ix_jobs_state_due_at", table_name="jobs", schema=S)
    op.drop_table("jobs", schema=S)
    op.drop_index("ix_ledger_entries_session_id", table_name="ledger_entries", schema=S)
    op.drop_table("ledger_entries", schema=S)
    op.drop_table("events", schema=S)
    op.drop_index("ix_sessions_interview_id", table_name="sessions", schema=S)
    op.drop_table("sessions", schema=S)
    op.drop_table("interviews", schema=S)
