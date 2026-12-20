"""API tests: recruiter auth, planner, invites, consent-gated join, end.

The app runs in-process over ASGI with the real routes and store on the per-test database from
tests/test_store.py (temporary SQLite by default). LiveKit and the planner model are fakes; no
network, provider or microphone is involved.

Run:  python -m unittest tests.test_api -v
"""

import json
import os
import unittest
import unittest.mock
import uuid
from datetime import UTC, datetime, timedelta

for _name, _value in {
    "DATABASE_URL": "postgresql+psycopg://unused/unused",
    "LIVEKIT_URL": "wss://example.livekit.cloud",
    "LIVEKIT_API_KEY": "test-key",
    "LIVEKIT_API_SECRET": "test-secret-test-secret-test-secret",
    "LIVE_MODEL": "test/live-model",
    "AGENT_NAME": "test-agent",
    "WEB_ORIGIN": "http://localhost:3000",
    "RECRUITER_TOKEN": "recruiter-secret-for-tests",
    "CONSENT_VERSION": "v1",
}.items():
    os.environ.setdefault(_name, _value)

from livekit import api as lk_api  # noqa: E402
from sqlalchemy import select, update  # noqa: E402

from api.auth import invite_hash  # noqa: E402
from api.dispatch import LiveKitGateway  # noqa: E402
from api.main import create_app  # noqa: E402
from core import store  # noqa: E402
from core.db import evaluations as evaluations_table, events as events_table, jobs as jobs_table, ledger_entries as ledger_table, sessions  # noqa: E402
from sqlalchemy import func  # noqa: E402
from core.planner import PlanError, criterion_ids  # noqa: E402
from core.settings import Settings  # noqa: E402
from tests import test_store as ts  # noqa: E402

SETTINGS = Settings(
    database_url="x",
    livekit_url="wss://example.livekit.cloud",
    livekit_api_key="test-key",
    livekit_api_secret="test-secret-test-secret-test-secret",
    live_model="test/live-model",
    agent_name="test-agent",
    web_origin="http://localhost:3000",
    recruiter_token="recruiter-secret-for-tests",
    consent_version="v1",
)
RECRUITER = {"Authorization": f"Bearer {SETTINGS.recruiter_token}"}
CRITERIA = ["API design", "Caching", "Testing"]


def plan_json(n: int = 3) -> str:
    return json.dumps(
        {
            "jd_facts": ["The team builds backend services in Python."],
            "criteria": [
                {
                    "core_question": f"Tell me about a time you worked on topic {i}.",
                    "listen_for": ["a concrete decision", "a measurement"],
                    "anchors": [f"anchor {k}" for k in range(1, 6)],
                    "fallback_probes": ["What exactly did you do?", "How did you measure it?"],
                }
                for i in range(n)
            ],
        }
    )


class FakeGenerate:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls = 0

    async def __call__(self, instructions: str, request: str) -> str:
        self.calls += 1
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


class FakeGateway:
    """Records dispatches and checks, at call time, that consent was already committed."""

    def __init__(self, db) -> None:
        self.db = db
        self.dispatched: list[tuple[str, uuid.UUID]] = []
        self.consent_seen: list[bool] = []
        self.tokens: list[tuple[str, str]] = []
        self.fail = False

    async def ensure_dispatch(self, room: str, session_id: uuid.UUID) -> None:
        self.consent_seen.append((await store.get_session(self.db, session_id)).consent_at is not None)
        if self.fail:
            raise RuntimeError("livekit down")
        self.dispatched.append((room, session_id))

    def token(self, room: str, identity: str) -> str:
        self.tokens.append((room, identity))
        return f"token-for-{identity}"


async def call(app, method: str, path: str, headers: dict | None = None, body: dict | None = None):
    raw = json.dumps(body).encode() if body is not None else b""
    hdrs = {"content-type": "application/json", "host": "test", **(headers or {})}
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "path": path, "raw_path": path.encode(), "query_string": b"", "scheme": "http",
        "server": ("test", 80), "client": ("test", 1),
        "headers": [(k.lower().encode(), v.encode()) for k, v in hdrs.items()],
    }
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    out: list[dict] = []

    async def send(message):
        out.append(message)

    await app(scope, receive, send)
    start = next(m for m in out if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in out if m["type"] == "http.response.body")
    try:
        data = json.loads(payload) if payload else None
    except ValueError:
        data = payload.decode()
    return start["status"], data, {k.decode().lower(): v.decode() for k, v in start["headers"]}


class ApiCase(ts.StoreCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.generate = FakeGenerate(plan_json())
        self.gateway = FakeGateway(self.db)
        self.app = create_app(SETTINGS, db=self.db, gateway=self.gateway, generate=self.generate, start_analyst=False, start_evaluator=False)
        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()

    async def asyncTearDown(self) -> None:
        await self.lifespan.__aexit__(None, None, None)
        await super().asyncTearDown()

    async def invite(self, expires_in: timedelta = timedelta(days=1)) -> tuple[str, uuid.UUID]:
        secret = f"secret-{uuid.uuid4().hex}"
        record = await store.create_session(
            self.db, self.interview_id, invite_hash(secret), datetime.now(UTC) + expires_in
        )
        return secret, record.id

    async def jobs(self, sid: uuid.UUID, kind: str) -> list:
        async with self.db.connect() as conn:
            return list((await conn.execute(select(jobs_table).where(
                jobs_table.c.session_id == sid, jobs_table.c.kind == kind))).mappings())

    async def active(self, owner: str = "agent-a"):
        secret, sid = await self.invite()
        await self.join(secret)
        claimed = await store.claim_ownership(self.db, sid, owner)
        state = ts.SessionState(director=ts.d.start(self.plan, ts.T0).snapshot)
        started = await store.start_session(
            self.db, sid, owner, claimed.version, state,
            ts.to_datetime(ts.T0), ts.to_datetime(state.director.deadline_at),
        )
        return secret, sid, state, started.version

    @staticmethod
    def bearer(secret: str) -> dict:
        return {"Authorization": f"Bearer {secret}"}

    async def row(self, session_id: uuid.UUID):
        async with self.db.connect() as conn:
            return (await conn.execute(select(sessions).where(sessions.c.id == session_id))).mappings().one()

    async def join(self, secret: str, consent: bool = True, version: str = "v1"):
        return await call(
            self.app, "POST", "/v1/candidate/join", self.bearer(secret), {"consent": consent, "policy_version": version}
        )


class RecruiterAuthTest(ApiCase):
    async def test_missing_wrong_and_malformed_tokens_are_rejected(self) -> None:
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": SETTINGS.recruiter_token},
                        {"Authorization": f"Basic {SETTINGS.recruiter_token}"}):
            status, _, _ = await call(self.app, "GET", "/v1/interviews", headers)
            self.assertEqual(status, 401, headers)
        status, _, _ = await call(
            self.app, "POST", "/v1/interviews", {}, {"role": "r", "jd": "j", "criteria": CRITERIA, "duration_s": 900}
        )
        self.assertEqual(status, 401)
        self.assertEqual(self.generate.calls, 0)

    async def test_correct_token_is_accepted(self) -> None:
        status, data, _ = await call(self.app, "GET", "/v1/interviews", RECRUITER)
        self.assertEqual(status, 200)
        self.assertEqual([i["id"] for i in data], [str(self.interview_id)])

    async def test_recruiter_token_does_not_open_candidate_routes(self) -> None:
        status, _, _ = await call(self.app, "GET", "/v1/candidate", RECRUITER)
        self.assertEqual(status, 401)

    async def test_cors_allows_only_the_web_origin(self) -> None:
        ok = await call(self.app, "OPTIONS", "/v1/interviews",
                        {"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET",
                         "Access-Control-Request-Headers": "authorization"})
        self.assertEqual(ok[2].get("access-control-allow-origin"), "http://localhost:3000")
        bad = await call(self.app, "OPTIONS", "/v1/interviews",
                         {"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"})
        self.assertNotIn("access-control-allow-origin", bad[2])

    async def test_cors_preflight_allows_delete_only_from_the_web_origin(self) -> None:
        path = f"/v1/interviews/{uuid.uuid4()}"
        ok = await call(self.app, "OPTIONS", path,
                        {"Origin": "http://localhost:3000", "Access-Control-Request-Method": "DELETE",
                         "Access-Control-Request-Headers": "authorization"})
        self.assertEqual(ok[0], 200)
        self.assertIn("DELETE", ok[2].get("access-control-allow-methods", ""))
        bad = await call(self.app, "OPTIONS", path,
                         {"Origin": "http://evil.example", "Access-Control-Request-Method": "DELETE"})
        self.assertNotIn("access-control-allow-origin", bad[2])
        self.assertEqual((await call(self.app, "OPTIONS", path,
                                     {"Origin": "http://localhost:3000", "Access-Control-Request-Method": "PATCH"}))[0], 400)


class PlannerTest(ApiCase):
    BODY = {"role": "Backend engineer", "jd": "We build services.", "criteria": CRITERIA, "duration_s": 900}

    async def test_creates_validated_plan_with_stable_ids_and_recruiter_names(self) -> None:
        status, data, _ = await call(self.app, "POST", "/v1/interviews", RECRUITER, self.BODY)
        self.assertEqual(status, 200)
        self.assertEqual([c["id"] for c in data["plan"]["criteria"]], ["api-design", "caching", "testing"])
        self.assertEqual([c["name"] for c in data["plan"]["criteria"]], CRITERIA)
        stored = await store.get_interview(self.db, uuid.UUID(data["id"]))
        self.assertEqual(stored.plan.duration_s, 900)
        self.assertEqual(stored.live_model, "test/live-model")

    async def test_malformed_output_is_retried_once(self) -> None:
        self.generate.replies = ["sorry, here is some prose", plan_json()]
        status, _, _ = await call(self.app, "POST", "/v1/interviews", RECRUITER, self.BODY)
        self.assertEqual((status, self.generate.calls), (200, 2))

    async def test_two_malformed_outputs_fail_and_store_nothing(self) -> None:
        self.generate.replies = [plan_json(2)]
        status, _, _ = await call(self.app, "POST", "/v1/interviews", RECRUITER, self.BODY)
        self.assertEqual((status, self.generate.calls), (502, 2))
        _, data, _ = await call(self.app, "GET", "/v1/interviews", RECRUITER)
        self.assertEqual(len(data), 1)

    async def test_invalid_requests_never_reach_the_model(self) -> None:
        for patch in ({"duration_s": 200}, {"duration_s": 2000}, {"criteria": CRITERIA[:2]},
                      {"criteria": [f"c{i}" for i in range(7)]}, {"duration_s": 5 * 60, "criteria": [f"c{i}" for i in range(6)]},
                      {"extra": 1}, {"jd": ""}):
            status, _, _ = await call(self.app, "POST", "/v1/interviews", RECRUITER, {**self.BODY, **patch})
            self.assertEqual(status, 422, patch)
        self.assertEqual(self.generate.calls, 0)

    def test_ids_are_unique_and_schema_valid(self) -> None:
        self.assertEqual(criterion_ids(["Caching", "caching", "Système Design!!", "!!!"]),
                         ["caching", "caching-2", "syst-me-design", "criterion"])

    async def test_plan_error_type_is_exported(self) -> None:
        self.assertTrue(issubclass(PlanError, Exception))


class InviteTest(ApiCase):
    async def test_invite_stores_only_the_hash_and_returns_the_url_once(self) -> None:
        status, data, _ = await call(self.app, "POST", f"/v1/interviews/{self.interview_id}/invites", RECRUITER)
        self.assertEqual(status, 200)
        base, _, secret = data["url"].partition("#")
        self.assertEqual(base, "http://localhost:3000/lobby")
        self.assertGreaterEqual(len(secret), 43)  # 256 bits, base64url
        row = await self.row(uuid.UUID(data["session_id"]))
        self.assertEqual(row["invite_hash"], invite_hash(secret))
        self.assertNotIn(secret, json.dumps({k: str(v) for k, v in row.items()}))
        _, listing, _ = await call(self.app, "GET", "/v1/interviews", RECRUITER)
        self.assertNotIn(secret, json.dumps(listing))

    async def test_invites_are_unique_and_unknown_interview_is_404(self) -> None:
        urls = {(await call(self.app, "POST", f"/v1/interviews/{self.interview_id}/invites", RECRUITER))[1]["url"]
                for _ in range(3)}
        self.assertEqual(len(urls), 3)
        status, _, _ = await call(self.app, "POST", f"/v1/interviews/{uuid.uuid4()}/invites", RECRUITER)
        self.assertEqual(status, 404)


class CandidateLookupTest(ApiCase):
    async def test_valid_invite_returns_public_fields_only(self) -> None:
        secret, _ = await self.invite()
        status, data, _ = await call(self.app, "GET", "/v1/candidate", self.bearer(secret))
        self.assertEqual(status, 200)
        self.assertEqual(set(data), {"role", "duration_s", "disclosure_version", "disclosure", "status", "deadline_at", "ended_at", "end_reason"})
        self.assertEqual((data["disclosure_version"], data["status"]), ("v1", "invited"))
        self.assertNotIn("plan", json.dumps(data))

    async def test_unknown_missing_and_expired_invites(self) -> None:
        self.assertEqual((await call(self.app, "GET", "/v1/candidate", self.bearer("nope")))[0], 401)
        self.assertEqual((await call(self.app, "GET", "/v1/candidate"))[0], 401)
        secret, _ = await self.invite(expires_in=timedelta(seconds=-1))
        self.assertEqual((await call(self.app, "GET", "/v1/candidate", self.bearer(secret)))[0], 410)


class JoinTest(ApiCase):
    async def assert_nothing_issued(self, session_id: uuid.UUID) -> None:
        self.assertEqual((self.gateway.dispatched, self.gateway.tokens), ([], []))

    async def test_declined_consent_gets_no_token_dispatch_or_consent_record(self) -> None:
        secret, sid = await self.invite()
        status, data, _ = await self.join(secret, consent=False)
        self.assertEqual(status, 403)
        self.assertNotIn("token", json.dumps(data))
        await self.assert_nothing_issued(sid)
        self.assertIsNone((await self.row(sid))["consent_at"])

    async def test_stale_policy_version_is_refused(self) -> None:
        secret, sid = await self.invite()
        self.assertEqual((await self.join(secret, version="v0"))[0], 409)
        await self.assert_nothing_issued(sid)
        self.assertIsNone((await self.row(sid))["policy_version"])

    async def test_invalid_expired_and_completed_invites_get_nothing(self) -> None:
        self.assertEqual((await self.join("nope"))[0], 401)
        secret, sid = await self.invite(expires_in=timedelta(seconds=-1))
        self.assertEqual((await self.join(secret))[0], 410)
        secret, sid = await self.invite()
        async with self.db.begin() as conn:
            await conn.execute(update(sessions).where(sessions.c.id == sid).values(
                status="completed", started_at=datetime.now(UTC), deadline_at=datetime.now(UTC),
                ended_at=datetime.now(UTC)))
        self.assertEqual((await self.join(secret))[0], 409)
        await self.assert_nothing_issued(sid)

    async def test_consent_is_committed_before_dispatch_and_token(self) -> None:
        secret, sid = await self.invite()
        status, data, _ = await self.join(secret)
        self.assertEqual(status, 200)
        self.assertEqual(self.gateway.consent_seen, [True])
        row = await self.row(sid)
        self.assertEqual((row["policy_version"], row["consent_at"] is not None), ("v1", True))
        self.assertEqual(self.gateway.dispatched, [(row["room"], sid)])
        self.assertEqual(data["identity"], f"candidate-{sid.hex}")
        self.assertEqual((data["room"], data["deadline_at"]), (row["room"], None))
        self.assertEqual(data["url"], SETTINGS.livekit_url)

    async def test_livekit_failure_returns_502_without_a_token_but_keeps_consent(self) -> None:
        secret, sid = await self.invite()
        self.gateway.fail = True
        status, data, _ = await self.join(secret)
        self.assertEqual(status, 502)
        self.assertNotIn("token", json.dumps(data))
        self.assertIsNotNone((await self.row(sid))["consent_at"])
        self.assertEqual(self.gateway.tokens, [])

    async def test_repeat_join_keeps_identity_consent_time_and_started_deadline(self) -> None:
        secret, sid = await self.invite()
        first = (await self.join(secret))[1]
        consent_at = (await self.row(sid))["consent_at"]
        # The agent claims the session and starts the clock.
        claimed = await store.claim_ownership(self.db, sid, "agent-a")
        state, _ = ts.SessionState(director=ts.d.start(self.plan, ts.T0).snapshot), None
        await store.start_session(
            self.db, sid, "agent-a", claimed.version, state,
            ts.to_datetime(ts.T0), ts.to_datetime(state.director.deadline_at),
        )
        before = await self.row(sid)
        second = (await self.join(secret))[1]
        third = (await self.join(secret))[1]
        after = await self.row(sid)
        self.assertEqual((second["identity"], third["identity"]), (first["identity"], first["identity"]))
        self.assertEqual(second["deadline_at"], third["deadline_at"])
        self.assertEqual(datetime.fromisoformat(second["deadline_at"]), ts.to_datetime(state.director.deadline_at))
        self.assertEqual(after["consent_at"], consent_at)
        self.assertEqual((after["version"], after["snapshot"], after["owner"], after["epoch"]),
                         (before["version"], before["snapshot"], before["owner"], before["epoch"]))

    async def test_join_after_stop_request_is_refused(self) -> None:
        secret, sid = await self.invite()
        await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        self.assertEqual((await self.join(secret))[0], 409)
        await self.assert_nothing_issued(sid)


class DeleteInterviewTest(ApiCase):
    ADMIN = {"Authorization": f"Bearer {SETTINGS.recruiter_token}"}

    async def delete(self, interview_id, headers=None):
        return await call(self.app, "DELETE", f"/v1/interviews/{interview_id}", self.ADMIN if headers is None else headers)

    async def count(self, table, sid=None) -> int:
        async with self.db.connect() as conn:
            q = select(func.count()).select_from(table)
            if sid is not None:
                q = q.where(table.c.session_id == sid)
            return await conn.scalar(q)

    async def completed_session_with_data(self):
        """An ended session with an answer, a ledger row, an evaluation and its jobs."""
        secret, sid, state, version = await self.active()
        answer = await store.append_event(self.db, sid, "agent-a", version, ts.answer_event("t1", "I built a cache"), state)
        await store.append_ledger(self.db, sid, answer.event.id, [store.LedgerEntry(
            criterion_id="python", evidence={"quotes": []}, gaps=[], coverage=0.5)])
        await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        await store.save_evaluation(self.db, sid, dict(
            transcript_hash="h", rubric_version="r", model="m", prompt_version="p", runs_json={},
            verified_report={}, flags=[], score=None, coverage=0.0))
        return sid

    async def test_requires_the_recruiter_token(self) -> None:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            self.assertEqual((await self.delete(self.interview_id, headers))[0], 401)
        secret, _ = await self.invite()
        self.assertEqual((await self.delete(self.interview_id, self.bearer(secret)))[0], 401)  # a candidate invite is not enough
        self.assertEqual(len(await store.list_interviews(self.db)), 1)

    async def test_unknown_interview_is_404(self) -> None:
        self.assertEqual((await self.delete(uuid.uuid4()))[0], 404)

    async def test_an_active_session_blocks_deletion_and_nothing_is_removed(self) -> None:
        _, sid, _, _ = await self.active()
        status, data, _ = await self.delete(self.interview_id)
        self.assertEqual(status, 409)
        self.assertIn("active session", data["detail"])
        self.assertEqual((await self.row(sid))["status"], "active")
        self.assertEqual(len(await store.list_interviews(self.db)), 1)
        self.assertGreater(await self.count(events_table, sid), 0)

    async def test_a_session_an_agent_has_claimed_but_not_started_also_blocks(self) -> None:
        _, sid = await self.invite()
        await store.claim_ownership(self.db, sid, "agent-a")
        self.assertEqual((await self.row(sid))["status"], "invited")
        self.assertEqual((await self.delete(self.interview_id))[0], 409)
        self.assertEqual(len(await store.list_interviews(self.db)), 1)

    async def test_deletes_everything_under_the_interview_and_nothing_else(self) -> None:
        sid = await self.completed_session_with_data()
        _, unstarted = await self.invite()  # an unused invite goes too
        other = await store.create_interview(self.db, self.plan, "jd", "p1", "m")
        other_session = (await store.create_session(self.db, other, "hash-other", datetime.now(UTC) + timedelta(days=1))).id
        await store.claim_ownership(self.db, other_session, "agent-z")  # unrelated and even active-like: untouched
        before_other = await self.count(events_table, other_session)
        self.assertGreater(await self.count(events_table, sid), 1)
        self.assertEqual(await self.count(evaluations_table, sid), 1)
        self.assertEqual(await self.count(ledger_table, sid), 1)
        self.assertGreater(await self.count(jobs_table, sid), 1)

        status, data, _ = await self.delete(self.interview_id)
        self.assertEqual((status, data["deleted"], data["sessions"]), (200, True, 3))  # incl. the base fixture session
        for table in (events_table, evaluations_table, ledger_table, jobs_table):
            self.assertEqual(await self.count(table, sid), 0, table.name)
        for gone in (sid, unstarted, self.sid):
            with self.assertRaises(store.NotFound):
                await store.get_session(self.db, gone)
        self.assertEqual([i.id for i, _ in await store.list_interviews(self.db)], [other])  # the dashboard list
        self.assertEqual(await self.count(events_table, other_session), before_other)
        self.assertEqual((await self.delete(self.interview_id))[0], 404)  # repeat is a clean 404

    async def test_any_failure_rolls_back_every_deletion(self) -> None:
        sid = await self.completed_session_with_data()
        real = store.delete
        calls = []

        def failing(table):
            calls.append(table.name)
            if table is store.interviews:
                raise RuntimeError("boom at the last step")
            return real(table)

        with unittest.mock.patch.object(store, "delete", failing):
            with self.assertRaises(RuntimeError):
                await store.delete_interview(self.db, self.interview_id)
        self.assertIn("events", calls)  # the earlier deletes did run inside the transaction
        for table in (events_table, evaluations_table, ledger_table, jobs_table):
            self.assertGreater(await self.count(table, sid), 0, table.name)
        await store.get_session(self.db, sid)
        self.assertEqual(len(await store.list_interviews(self.db)), 1)

    async def test_a_blocked_deletion_leaves_the_active_session_untouched(self) -> None:
        await self.completed_session_with_data()
        _, active_sid, _, _ = await self.active("agent-y")
        before = await self.row(active_sid)
        self.assertEqual((await self.delete(self.interview_id))[0], 409)
        self.assertEqual(await self.row(active_sid), before)


@unittest.skipUnless(ts.PG_URL, "needs TEST_DATABASE_URL: the guard is a PostgreSQL trigger")
class EventGuardTest(ApiCase):
    """The scoped trigger, installed the way the migrations do, in the test's own throwaway schema."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        from sqlalchemy import text

        from core import guards

        s = self.schema
        async with self.base.begin() as conn:
            await conn.execute(text(
                f"CREATE FUNCTION {s}.reject_change() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                "RAISE EXCEPTION '% on %.% is not allowed', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME; END; $$"))
            await conn.execute(text(
                f"CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON {s}.events "
                f"FOR EACH ROW EXECUTE FUNCTION {s}.reject_change()"))
            for statement in guards.install_statements(s):
                await conn.execute(text(statement))

    async def test_events_stay_protected_outside_an_interview_deletion(self) -> None:
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError

        _, sid, _, _ = await self.active()
        for sql in (f"DELETE FROM {self.schema}.events", f"UPDATE {self.schema}.events SET text = 'x'"):
            with self.assertRaises(DBAPIError):
                async with self.base.begin() as conn:
                    await conn.execute(text(sql))
        # A setting for another interview does not open the guard either.
        with self.assertRaises(DBAPIError):
            async with self.base.begin() as conn:
                await conn.execute(text("SELECT set_config('parakh.deleting_interview', :v, true)"), {"v": str(uuid.uuid4())})
                await conn.execute(text(f"DELETE FROM {self.schema}.events"))
        self.assertGreater(await self.count_events(sid), 0)

    async def count_events(self, sid) -> int:
        async with self.db.connect() as conn:
            return await conn.scalar(select(func.count()).select_from(events_table).where(events_table.c.session_id == sid))

    async def test_authorized_deletion_works_and_the_setting_does_not_outlive_the_transaction(self) -> None:
        from sqlalchemy import text

        _, sid, _, _ = await self.active()
        await call(self.app, "POST", "/v1/candidate/end", self.bearer((await self.invite())[0]))
        await store.request_stop(self.db, sid)
        self.assertEqual((await self.delete(self.interview_id))[0], 200)
        async with self.base.begin() as conn:
            self.assertIn(await conn.scalar(text("SELECT current_setting('parakh.deleting_interview', true)")), (None, ""))


class TokenTest(unittest.TestCase):
    def test_token_is_room_scoped_mic_only_and_short_lived(self) -> None:
        token = LiveKitGateway(SETTINGS).token("room-1", "candidate-abc")
        claims = lk_api.TokenVerifier(SETTINGS.livekit_api_key, SETTINGS.livekit_api_secret).verify(token)
        self.assertEqual(claims.identity, "candidate-abc")
        self.assertEqual((claims.video.room, claims.video.room_join), ("room-1", True))
        self.assertEqual(list(claims.video.can_publish_sources), ["microphone"])
        self.assertFalse(claims.video.room_admin)
        self.assertFalse(claims.video.room_create)
        import jwt

        exp = jwt.decode(token, options={"verify_signature": False})["exp"]
        self.assertLessEqual(exp - datetime.now(UTC).timestamp(), 15 * 60 + 5)


class EndTest(ApiCase):
    async def test_end_before_start_only_persists_the_request(self) -> None:
        secret, sid = await self.invite()
        await self.join(secret)
        before = await self.row(sid)
        first = await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        again = await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        self.assertEqual((first[0], again[0]), (200, 200))
        self.assertEqual(first[1], again[1])
        self.assertTrue(first[1]["stop_requested"])
        after = await self.row(sid)
        self.assertTrue(after["stop_requested"])
        self.assertEqual((after["version"], after["snapshot"], after["owner"]),
                         (before["version"], before["snapshot"], before["owner"]))
        self.assertEqual((after["status"], await self.jobs(sid, "evaluate")), (before["status"], []))

    async def test_end_completes_an_active_session_with_event_and_evaluate_job(self) -> None:
        secret, sid, _, _ = await self.active()
        before = await self.row(sid)
        status, data, _ = await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        self.assertEqual((status, data["status"], data["stop_requested"]), (200, "completed", True))
        after = await self.row(sid)
        self.assertEqual((after["status"], after["end_reason"]), ("completed", "stopped"))
        self.assertIsNotNone(after["ended_at"])
        self.assertEqual((after["version"], after["snapshot"], after["owner"]),
                         (before["version"], before["snapshot"], before["owner"]))
        ended = [e for e in await store.list_events(self.db, sid) if e.kind == "session_ended"]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0].payload["end_reason"], "stopped")
        queued = await self.jobs(sid, "evaluate")
        self.assertEqual([j["dedupe_key"] for j in queued], [f"evaluate:{sid}"])

    async def test_repeated_end_does_not_duplicate_event_job_or_end_time(self) -> None:
        secret, sid, _, _ = await self.active()
        for _ in range(3):
            self.assertEqual((await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret)))[0], 200)
        first = (await self.row(sid))["ended_at"]
        await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        self.assertEqual((await self.row(sid))["ended_at"], first)
        events = [e for e in await store.list_events(self.db, sid) if e.kind == "session_ended"]
        self.assertEqual(len(events), 1)
        self.assertEqual(len(await self.jobs(sid, "evaluate")), 1)

    async def test_end_cannot_complete_another_session(self) -> None:
        secret, sid, _, _ = await self.active()
        other_secret, other, _, _ = await self.active("agent-b")
        await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        self.assertEqual((await self.row(other))["status"], "active")
        self.assertEqual(await self.jobs(other, "evaluate"), [])
        self.assertEqual((await call(self.app, "POST", "/v1/candidate/end", self.bearer("nope")))[0], 401)

    async def test_later_agent_completion_and_writes_are_rejected_without_new_job(self) -> None:
        secret, sid, state, version = await self.active()
        await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        ended = await self.row(sid)
        with self.assertRaises((store.SessionCompleted, store.EventKeyConflict)):
            await store.complete_session(self.db, sid, "agent-a", version, state, "stopped",
                                         ts.to_datetime(ts.T0 + 5))
        with self.assertRaises(store.SessionCompleted):
            await store.append_event(self.db, sid, "agent-a", version, ts.answer_event("late", "late"), state)
        after = await self.row(sid)
        self.assertEqual((after["ended_at"], after["end_reason"], after["version"]),
                         (ended["ended_at"], ended["end_reason"], ended["version"]))
        self.assertEqual(len(await self.jobs(sid, "evaluate")), 1)

    async def test_agent_completion_still_enqueues_one_evaluate_job(self) -> None:
        _, sid, state, version = await self.active()
        await store.complete_session(self.db, sid, "agent-a", version, state, "deadline", ts.to_datetime(ts.T0 + 600))
        self.assertEqual((await self.row(sid))["end_reason"], "deadline")
        self.assertEqual(len(await self.jobs(sid, "evaluate")), 1)
        # An API stop after the agent finished changes nothing and adds nothing.
        await store.request_stop(self.db, sid)
        self.assertEqual(len(await self.jobs(sid, "evaluate")), 1)
        self.assertEqual((await self.row(sid))["end_reason"], "deadline")

    async def test_end_rejects_unknown_invites_and_reports_completed_sessions(self) -> None:
        self.assertEqual((await call(self.app, "POST", "/v1/candidate/end", self.bearer("nope")))[0], 401)
        secret, sid = await self.invite()
        async with self.db.begin() as conn:
            await conn.execute(update(sessions).where(sessions.c.id == sid).values(
                status="completed", started_at=datetime.now(UTC), deadline_at=datetime.now(UTC),
                ended_at=datetime.now(UTC)))
        status, data, _ = await call(self.app, "POST", "/v1/candidate/end", self.bearer(secret))
        self.assertEqual((status, data["status"]), (200, "completed"))
        self.assertFalse((await self.row(sid))["stop_requested"])


if __name__ == "__main__":
    unittest.main()


class HealthAndConsumersTest(ts.StoreCase):
    """Deployment checks: health endpoints, and that both consumers start with the app."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.noop = FakeGenerate("{}")
        self.lifespans = []

    async def asyncTearDown(self) -> None:
        for lifespan in self.lifespans:  # stop the consumers before the database goes away
            await lifespan.__aexit__(None, None, None)
        await super().asyncTearDown()

    async def run_app(self, **kw):
        app = create_app(SETTINGS, db=self.db, gateway=FakeGateway(self.db), generate=self.noop, **kw)
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        self.lifespans.append(lifespan)
        return app

    async def test_health_is_public_and_returns_nothing_sensitive(self) -> None:
        app = await self.run_app(start_analyst=False, start_evaluator=False)
        status, data, _ = await call(app, "GET", "/healthz")
        self.assertEqual((status, data), (200, {"status": "ok"}))
        status, data, _ = await call(app, "GET", "/readyz")
        self.assertEqual((status, data), (200, {"status": "ready"}))

    async def test_not_ready_when_the_database_fails_and_says_nothing_about_why(self) -> None:
        app = await self.run_app(start_analyst=False, start_evaluator=False)

        class Broken:
            def connect(self):
                raise RuntimeError("password=hunter2 host=db.internal")

        app.state.db = Broken()
        status, data, _ = await call(app, "GET", "/readyz")
        self.assertEqual((status, data), (503, {"status": "unavailable"}))

    async def test_analyst_and_evaluator_both_start_in_the_api_process(self) -> None:
        app = await self.run_app(analyst_generate=FakeGenerate("{}"), evaluate_generate=FakeGenerate("{}"))
        self.assertEqual(app.state.consumers, ["analyst", "evaluator"])

    async def test_evaluator_stays_off_without_a_groq_key_but_the_api_runs(self) -> None:
        app = await self.run_app(analyst_generate=FakeGenerate("{}"))
        self.assertEqual(app.state.consumers, ["analyst"])
        status, _, _ = await call(app, "GET", "/healthz")
        self.assertEqual(status, 200)

    async def test_cors_allows_only_the_configured_frontend_origin(self) -> None:
        app = await self.run_app(start_analyst=False, start_evaluator=False)
        for origin, allowed in (("http://localhost:3000", True), ("https://evil.example", False)):
            _, _, headers = await call(app, "GET", "/healthz", {"origin": origin})
            self.assertEqual(headers.get("access-control-allow-origin") == origin, allowed, origin)
