"""Persistence tests: schema, write rule, idempotency, ownership, snapshot restore.

By default each test runs the real store code on a fresh file-backed SQLite database built from
`core.db.metadata` (foreign keys on). Set TEST_DATABASE_URL to a disposable PostgreSQL database
to run the same tests there, plus the row-lock concurrency test; each test then uses its own
temporary schema and drops it afterwards. Never point TEST_DATABASE_URL at production.

Run:  python -m unittest tests.test_store -v
"""

import asyncio
import os
import re
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import event, func, insert, select, text, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateTable

from agent import director as d
from agent.director import Action, InterviewerOutput, Phase
from agent.recovery import (
    ReplyStatus,
    RestoreError,
    ReplyPlan,
    Resume,
    SessionState,
    answer_event,
    plan_reply,
    planned_event,
    playout_event,
    record_playout,
    restore,
    resume_point,
    to_datetime,
)
from core import store
from core.db import SCHEMA, events, jobs, make_engine, metadata, sessions
from tests.test_director import make_plan

ROOT = Path(__file__).resolve().parent.parent
PG_URL = os.environ.get("TEST_DATABASE_URL")
T0 = 1_800_000_000.0


class StoreCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        if PG_URL:
            self.schema = f"parakh_test_{uuid.uuid4().hex[:12]}"
            base = make_engine(PG_URL)
            async with base.begin() as conn:
                await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            self.db = base.execution_options(schema_translate_map={SCHEMA: self.schema})
        else:
            self.tmp = tempfile.TemporaryDirectory()
            base = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'test.db'}")
            event.listen(base.sync_engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
            self.db = base.execution_options(schema_translate_map={SCHEMA: None})
        self.base = base
        async with self.db.begin() as conn:
            await conn.run_sync(metadata.create_all)
        self.plan = make_plan(3, 600)
        self.interview_id = await store.create_interview(self.db, self.plan, "jd text", "p1", "google/gemma-4-31b-it")
        self.session = await store.create_session(
            self.db, self.interview_id, f"hash-{uuid.uuid4().hex}", datetime.now(UTC) + timedelta(days=1)
        )
        self.sid = self.session.id

    async def asyncTearDown(self) -> None:
        if PG_URL:
            async with self.base.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.base.dispose()
        if not PG_URL:
            self.tmp.cleanup()

    async def start(self, owner: str = "agent-a") -> tuple[SessionState, int]:
        """Claim the session and start the Director clock; returns state and version."""
        claimed = await store.claim_ownership(self.db, self.sid, owner)
        state = SessionState(director=d.start(self.plan, T0).snapshot)
        result = await store.start_session(
            self.db, self.sid, owner, claimed.version, state,
            to_datetime(state.director.started_at), to_datetime(state.director.deadline_at),
        )
        return state, result.version

    async def turn(self, state: SessionState, version: int, turn_id: str, owner: str = "agent-a",
                   delivered: ReplyStatus = ReplyStatus.DELIVERED) -> tuple[SessionState, int]:
        """One full turn as the agent will write it: answer, planned reply, playout."""
        answer = await store.append_event(self.db, self.sid, owner, version, answer_event(turn_id, "my answer"), state)
        output = InterviewerOutput(action=Action.ADVANCE, utterance="Thanks.")
        decided_at = T0 + 10 * answer.event.seq
        decision = d.on_turn(state.director, self.plan, answer.event.seq, output, decided_at)
        reply_id = f"r-{turn_id}"
        rp = ReplyPlan(
            reply_id=reply_id, trigger="turn", turn_seq=answer.event.seq, decided_at=decided_at,
            action=decision.action, question_id=decision.speech.question_id, output=output,
            coverage=state.director.coverage,
        )
        state = plan_reply(state, decision, reply_id)
        planned = await store.append_event(
            self.db, self.sid, owner, answer.version,
            planned_event(turn_id, "Thanks. Tell me about caching.", rp), state,
        )
        state = record_playout(state, reply_id, delivered)
        played = await store.append_event(
            self.db, self.sid, owner, planned.version,
            playout_event(reply_id, turn_id, "Thanks. Tell me", delivered), state,
        )
        return state, played.version


class SchemaTest(StoreCase):
    def test_tables_constraints_and_indexes(self) -> None:
        self.assertEqual(
            set(metadata.tables),
            {f"{SCHEMA}.{t}" for t in ("interviews", "sessions", "events", "ledger_entries", "jobs", "evaluations")},
        )

        def uniques(table: str) -> set[tuple[str, ...]]:
            t = metadata.tables[f"{SCHEMA}.{table}"]
            found = {tuple(c.name for c in u.columns) for u in t.constraints if u.__class__.__name__ == "UniqueConstraint"}
            return found | {(c.name,) for c in t.columns if c.unique}

        self.assertTrue({("session_id", "seq"), ("session_id", "event_key")} <= uniques("events"))
        self.assertTrue({("invite_hash",), ("room",)} <= uniques("sessions"))
        self.assertIn(("candidate_event_id", "criterion_id"), uniques("ledger_entries"))
        self.assertIn(("dedupe_key",), uniques("jobs"))
        self.assertIn(("session_id",), uniques("evaluations"))
        job_indexes = {tuple(c.name for c in i.columns) for i in metadata.tables[f"{SCHEMA}.jobs"].indexes}
        self.assertIn(("state", "due_at"), job_indexes)

    def test_postgres_types(self) -> None:
        ddl = str(CreateTable(sessions).compile(dialect=postgresql.dialect()))
        self.assertIn("id UUID NOT NULL", ddl)
        self.assertIn("snapshot JSONB", ddl)
        self.assertIn("deadline_at TIMESTAMP WITH TIME ZONE", ddl)
        self.assertIn("CREATE TABLE parakh.sessions", ddl)

    def test_migration_matches_metadata(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "migrations/alembic.ini", "upgrade", "head", "--sql"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        sql = result.stdout
        for table in metadata.sorted_tables:
            block = re.search(rf"CREATE TABLE {SCHEMA}\.{table.name} \((.*?)\n\);", sql, re.S)
            self.assertIsNotNone(block, table.name)
            columns = set(re.findall(r"^\s+(\w+) ", block.group(1), re.M)) - {"CONSTRAINT", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK"}
            self.assertEqual(columns, {c.name for c in table.columns}, table.name)
            for constraint in table.constraints:
                if constraint.name and not str(constraint.name).startswith("_"):
                    self.assertIn(str(constraint.name).replace("%(", ""), block.group(1) + sql, table.name)
        self.assertIn("CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE", sql)
        self.assertIn("CREATE TRIGGER interviews_immutable BEFORE UPDATE", sql)
        self.assertIn("CREATE INDEX ix_jobs_state_due_at ON parakh.jobs (state, due_at)", sql)

    async def test_database_enforces_constraints(self) -> None:
        with self.assertRaises(IntegrityError):
            async with self.db.begin() as conn:
                await conn.execute(update(sessions).where(sessions.c.id == self.sid).values(status="paused"))
        with self.assertRaises(IntegrityError):
            await store.create_session(self.db, self.interview_id, "dup", datetime.now(UTC))
            await store.create_session(self.db, self.interview_id, "dup", datetime.now(UTC))
        with self.assertRaises(IntegrityError):
            await store.create_session(self.db, uuid.uuid4(), "orphan", datetime.now(UTC))
        with self.assertRaises(StatementError):
            await store.create_session(self.db, self.interview_id, "naive", datetime(2030, 1, 1))

    async def test_interview_plan_round_trip(self) -> None:
        record = await store.get_interview(self.db, self.interview_id)
        self.assertEqual(record.plan, self.plan)
        self.assertEqual(record.duration_s, 600)
        self.assertTrue(self.session.room.startswith("parakh-"))
        self.assertEqual((self.session.status, self.session.version, self.session.epoch), ("invited", 0, 0))
        self.assertFalse(self.session.stop_requested)


class EventOrderTest(StoreCase):
    async def test_seq_is_contiguous_and_ordered(self) -> None:
        state, version = await self.start()
        state, version = await self.turn(state, version, "t1")
        state, version = await self.turn(state, version, "t2")
        log = await store.list_events(self.db, self.sid)
        self.assertEqual([e.seq for e in log], list(range(1, 9)))
        self.assertEqual(
            [e.kind for e in log],
            ["ownership", "session_started", "answer", "reply_planned", "playout", "answer", "reply_planned", "playout"],
        )
        self.assertEqual([e.seq for e in await store.list_events(self.db, self.sid, after_seq=6)], [7, 8])
        self.assertEqual(await store.latest_answer_seq(self.db, self.sid), 6)
        self.assertEqual(version, 8)

    async def test_planned_and_spoken_text_are_separate_events(self) -> None:
        state, version = await self.start()
        await self.turn(state, version, "t1", delivered=ReplyStatus.INTERRUPTED)
        log = {e.kind: e for e in await store.list_events(self.db, self.sid)}
        self.assertEqual(log["reply_planned"].text, "Thanks. Tell me about caching.")
        self.assertEqual(log["playout"].text, "Thanks. Tell me")
        self.assertEqual(log["playout"].payload, {"reply_id": "r-t1", "status": "interrupted"})

    @unittest.skipUnless(PG_URL, "row-lock concurrency needs PostgreSQL (TEST_DATABASE_URL)")
    async def test_concurrent_writers_never_share_a_seq(self) -> None:
        state, version = await self.start()
        results = await asyncio.gather(
            *(store.append_event(self.db, self.sid, "agent-a", version, answer_event(f"c{i}", "x"), state) for i in range(5)),
            return_exceptions=True,
        )
        wins = [r for r in results if isinstance(r, store.WriteResult)]
        self.assertEqual(len(wins), 1)
        self.assertTrue(all(isinstance(r, store.VersionConflict) for r in results if r not in wins))


class IdempotencyTest(StoreCase):
    async def test_replayed_event_returns_existing_result(self) -> None:
        state, version = await self.start()
        first = await store.append_event(self.db, self.sid, "agent-a", version, answer_event("t1", "hello"), state)
        replay = await store.append_event(self.db, self.sid, "agent-a", version, answer_event("t1", "hello"), state)
        self.assertTrue(replay.replayed)
        self.assertEqual((replay.event.id, replay.event.seq, replay.version), (first.event.id, first.event.seq, first.version))
        async with self.db.connect() as conn:
            self.assertEqual(await conn.scalar(select(func.count()).select_from(events).where(events.c.kind == "answer")), 1)
            self.assertEqual(await conn.scalar(select(func.count()).select_from(jobs).where(jobs.c.kind == "analyze")), 1)
            self.assertEqual(await conn.scalar(select(jobs.c.dedupe_key)), f"analyze:{first.event.id}")

    async def test_same_key_with_different_content_is_rejected(self) -> None:
        state, version = await self.start()
        first = await store.append_event(self.db, self.sid, "agent-a", version, answer_event("t1", "hello"), state)
        with self.assertRaises(store.EventKeyConflict):
            await store.append_event(self.db, self.sid, "agent-a", first.version, answer_event("t1", "changed"), state)

    async def test_start_replay_is_safe_and_restart_is_rejected(self) -> None:
        state, version = await self.start()
        session = await store.get_session(self.db, self.sid)
        replay = await store.start_session(
            self.db, self.sid, "agent-a", 0, state,
            to_datetime(state.director.started_at), to_datetime(state.director.deadline_at),
        )
        self.assertTrue(replay.replayed)
        self.assertEqual((await store.get_session(self.db, self.sid)).version, session.version)

    async def test_lifecycle_events_cannot_be_appended_directly(self) -> None:
        state, version = await self.start()
        with self.assertRaises(store.InvalidState):
            await store.append_event(self.db, self.sid, "agent-a", version, store.NewEvent(event_key="x", kind="session_ended"), state)


class SnapshotRestoreTest(StoreCase):
    async def test_round_trip_preserves_director_and_pending_reply(self) -> None:
        state, version = await self.start()
        state, version = await self.turn(state, version, "t1", delivered=ReplyStatus.INTERRUPTED)
        restored = restore(await store.get_session(self.db, self.sid))
        self.assertEqual(restored, state)
        self.assertEqual(restored.director.phase, Phase.QUESTIONS)
        self.assertEqual(restored.director.delivered_question_ids, ("python:core",))
        self.assertEqual(restored.director.last_committed_turn, 3)
        self.assertEqual(restored.pending_reply.status, ReplyStatus.INTERRUPTED)
        self.assertEqual(restored.pending_reply.question_id, "python:core")

    async def test_restore_before_start_fails(self) -> None:
        with self.assertRaises(RestoreError):
            restore(await store.get_session(self.db, self.sid))


class DeadlineTest(StoreCase):
    async def test_deadline_survives_takeover_and_cannot_be_reset(self) -> None:
        state, version = await self.start()
        deadline = (await store.get_session(self.db, self.sid)).deadline_at
        self.assertEqual(deadline, to_datetime(T0 + 600))
        taken = await store.claim_ownership(self.db, self.sid, "agent-b")
        self.assertEqual(taken.deadline_at, deadline)
        self.assertEqual(restore(taken).director.deadline_at, T0 + 600)
        later = SessionState(director=d.start(self.plan, T0 + 300).snapshot)
        with self.assertRaises(store.EventKeyConflict):
            await store.start_session(
                self.db, self.sid, "agent-b", taken.version, later,
                to_datetime(T0 + 300), to_datetime(T0 + 900),
            )
        self.assertEqual((await store.get_session(self.db, self.sid)).deadline_at, deadline)

    async def test_restore_rejects_snapshot_with_a_different_deadline(self) -> None:
        state, version = await self.start()
        moved = state.director.model_copy(update={"deadline_at": T0 + 900})
        record = await store.get_session(self.db, self.sid)
        with self.assertRaises(RestoreError):
            restore(record.model_copy(update={"snapshot": SessionState(director=moved).model_dump(mode="json")}))


class OwnershipTest(StoreCase):
    async def test_superseded_owner_is_rejected(self) -> None:
        state, version = await self.start("agent-a")
        taken = await store.claim_ownership(self.db, self.sid, "agent-b")
        self.assertEqual((taken.owner, taken.epoch), ("agent-b", 2))
        with self.assertRaises(store.NotOwner):
            await store.append_event(self.db, self.sid, "agent-a", taken.version, answer_event("t1", "x"), state)
        result = await store.append_event(self.db, self.sid, "agent-b", taken.version, answer_event("t1", "x"), state)
        self.assertFalse(result.replayed)

    async def test_unclaimed_session_cannot_be_started(self) -> None:
        state = SessionState(director=d.start(self.plan, T0).snapshot)
        with self.assertRaises(store.NotOwner):
            await store.start_session(self.db, self.sid, "agent-a", 0, state, to_datetime(T0), to_datetime(T0 + 600))


class VersionTest(StoreCase):
    async def test_stale_version_conflicts_and_writes_nothing(self) -> None:
        state, version = await self.start()
        await store.append_event(self.db, self.sid, "agent-a", version, answer_event("t1", "x"), state)
        with self.assertRaises(store.VersionConflict) as caught:
            await store.append_event(self.db, self.sid, "agent-a", version, answer_event("t2", "y"), state)
        self.assertEqual((caught.exception.expected, caught.exception.actual), (version, version + 1))
        self.assertEqual(len(await store.list_events(self.db, self.sid)), 3)


class CompletionTest(StoreCase):
    async def complete(self) -> tuple[SessionState, int]:
        state, version = await self.start()
        state, version = await self.turn(state, version, "t1")
        ended = SessionState(director=d.withdraw(state.director, T0 + 60).snapshot)
        result = await store.complete_session(
            self.db, self.sid, "agent-a", version, ended, ended.director.end_reason.value, to_datetime(T0 + 60)
        )
        return ended, result.version

    async def test_completion_freezes_session_and_enqueues_one_evaluation(self) -> None:
        ended, version = await self.complete()
        record = await store.get_session(self.db, self.sid)
        self.assertEqual((record.status, record.end_reason), ("completed", "withdrawn"))
        self.assertEqual(resume_point(restore(record), 99), Resume.ENDED)
        async with self.db.connect() as conn:
            keys = (await conn.scalars(select(jobs.c.dedupe_key).where(jobs.c.kind == "evaluate"))).all()
        self.assertEqual(keys, [f"evaluate:{self.sid}"])

    async def test_writes_after_completion_are_rejected(self) -> None:
        ended, version = await self.complete()
        with self.assertRaises(store.SessionCompleted):
            await store.append_event(self.db, self.sid, "agent-a", version, answer_event("late", "x"), ended)
        with self.assertRaises(store.SessionCompleted):
            await store.claim_ownership(self.db, self.sid, "agent-c")
        replay = await store.complete_session(
            self.db, self.sid, "agent-a", version - 1, ended, "withdrawn", to_datetime(T0 + 60)
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(len(await store.list_events(self.db, self.sid)), 6)


class RecoveryRulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = make_plan(3, 600)
        self.state = SessionState(director=d.start(self.plan, T0).snapshot)

    def decided(self, turn_seq: int) -> SessionState:
        decision = d.on_turn(self.state.director, self.plan, turn_seq, InterviewerOutput(action=Action.ADVANCE, utterance="Thanks."), T0 + 5)
        return plan_reply(self.state, decision, "r1")

    def test_answer_without_reply_is_replied_once(self) -> None:
        self.assertEqual(resume_point(self.state, latest_answer_seq=3), Resume.REPLY)
        self.assertEqual(resume_point(self.decided(3), latest_answer_seq=3), Resume.CONFIRM)

    def test_uncertain_delivery_confirms_before_advancing(self) -> None:
        state = record_playout(self.decided(3), "r1", ReplyStatus.UNKNOWN)
        self.assertEqual(resume_point(state, 3), Resume.CONFIRM)

    def test_interrupted_question_is_repeated(self) -> None:
        state = record_playout(self.decided(3), "r1", ReplyStatus.INTERRUPTED)
        self.assertEqual(resume_point(state, 3), Resume.REPEAT_QUESTION)

    def test_delivered_reply_waits_for_the_candidate(self) -> None:
        state = record_playout(self.decided(3), "r1", ReplyStatus.DELIVERED)
        self.assertIsNone(state.pending_reply)
        self.assertEqual(resume_point(state, 3), Resume.WAIT)

    def test_late_playout_for_another_reply_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            record_playout(self.decided(3), "old-reply", ReplyStatus.DELIVERED)
        with self.assertRaises(ValueError):
            playout_event("r1", "t1", "x", ReplyStatus.PLANNED)


if __name__ == "__main__":
    unittest.main()
