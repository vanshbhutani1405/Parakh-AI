"""Evaluator tests: job flow, independence, persistence, idempotency, retry, isolation, report route.

Model calls are fakes and the database is the per-test store database (SQLite by default).

Run:  python -m unittest tests.test_evaluator -v
"""

import asyncio
import json
import re
import unittest
import unittest.mock
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, insert, select

from agent import director as d
from agent.recovery import ReplyStatus, SessionState, answer_event, playout_event, to_datetime
from api import jobs
from api.evaluator import Evaluator, error_details, parse_duration, rate_limit_delay, requeue_failed
from core import scoring, store
from core.db import evaluations, events, jobs as jobs_table, ledger_entries, sessions
from tests import test_api as ta
from tests import test_store as ts
from tests.test_director import T0

ROOT = Path(__file__).resolve().parent.parent
QUESTION = "Tell me about your caching work and what you measured."
ANSWER = "I designed a Redis cache with a five minute TTL and measured a ninety percent hit rate in production."
QUOTE = "Redis cache with a five minute TTL"
MARK = "TRANSCRIPT_SECRET_xyz"


class RateLimited(Exception):
    status_code = 429

    def __init__(self, retry_after=None) -> None:
        super().__init__("rate limited")
        self.retry_after = retry_after


def turns_of(request: str) -> list[dict]:
    body = request.split("Transcript (one JSON object per turn, in order):\n")[1]
    return [json.loads(line) for line in body.splitlines()]


def build(request: str, scores=(4, 4, None), quote=QUOTE, claim="demonstrated", rationale="ok") -> str:
    cand = next(t["event_id"] for t in turns_of(request) if t["speaker"] == "candidate")
    items = []
    for cid, score in zip(("python", "caching", "testing"), scores):
        items.append({
            "criterion_id": cid, "score": score, "anchor": score,
            "claim_type": "none" if score is None else claim, "rationale": rationale,
            "evidence": [] if score is None else [{"event_id": cand, "quote": quote}],
        })
    return json.dumps({"criteria": items})


class Fake:
    """Each call takes the next scripted step: a callable(request), a string, or an exception."""

    def __init__(self, *script) -> None:
        self.script, self.requests = list(script), []

    @property
    def calls(self) -> int:
        return len(self.requests)

    async def __call__(self, instructions: str, request: str) -> str:
        i = len(self.requests)
        self.requests.append(request)
        step = self.script[min(i, len(self.script) - 1)]
        if isinstance(step, BaseException):
            raise step
        return step(request) if callable(step) else step


class Completed:
    """Helpers that finish an interview with a real transcript."""

    async def finish_interview(self, answer: str | None = ANSWER) -> uuid.UUID | None:
        state, version = await self.start()
        event_id = None
        r = await store.append_event(
            self.db, self.sid, "agent-a", version, playout_event("r0", "t0", QUESTION, ReplyStatus.DELIVERED), state
        )
        version = r.version
        if answer is not None:
            r = await store.append_event(self.db, self.sid, "agent-a", version, answer_event("t1", answer), state)
            version, event_id = r.version, r.event.id
        await store.complete_session(self.db, self.sid, "agent-a", version, state, "completed", datetime.now(UTC))
        self.now = datetime.now(UTC) + timedelta(seconds=2)  # past the job's due time (1 s DB clock resolution)
        return event_id

    async def evaluation(self) -> dict | None:
        return await store.get_evaluation(self.db, self.sid)

    async def job(self) -> dict:
        async with self.db.connect() as conn:
            return dict((await conn.execute(select(jobs_table).where(jobs_table.c.dedupe_key == f"evaluate:{self.sid}"))).mappings().one())

    def evaluator(self, generate) -> Evaluator:
        return Evaluator(self.db, generate, "test/eval-model", clock=lambda: self.now)


class EvaluatorCase(Completed, ts.StoreCase):
    pass


class FlowTests(EvaluatorCase):
    async def test_completion_makes_one_call_and_persists_one_verified_evaluation(self) -> None:
        await self.finish_interview()
        fake = Fake(lambda r: build(r, (4, 5, None), rationale="ONLY-PASS"))
        self.assertTrue(await self.evaluator(fake).run_once())
        self.assertEqual(fake.calls, 1)
        row = await self.evaluation()
        self.assertEqual((row["model"], row["prompt_version"], row["rubric_version"]), ("test/eval-model", scoring.EVAL_PROMPT_VERSION, scoring.rubric_version(self.plan)))
        self.assertEqual(len(row["runs_json"]["passes"]), 1)
        report = row["verified_report"]
        self.assertEqual(report["method"], "single_pass")
        by = {c["criterion_id"]: c for c in report["criteria"]}
        self.assertEqual((by["python"]["status"], by["python"]["score"], by["python"]["pass_scores"]), ("assessed", 4.0, [4]))
        self.assertEqual((by["caching"]["status"], by["caching"]["score"]), ("assessed", 5.0))
        self.assertEqual((by["testing"]["status"], by["testing"]["score"]), ("unassessed", None))
        self.assertEqual(by["python"]["rationales"], ["ONLY-PASS"])
        self.assertEqual(report["coverage"], round(2 / 3, 4))
        self.assertEqual(row["score"], 90.0)  # 100 * (4 + 5) / (5 * 2)
        self.assertEqual((await self.job())["state"], "done")

    async def test_request_has_only_rubric_and_transcript(self) -> None:
        await self.finish_interview()
        fake = Fake(build)
        await self.evaluator(fake).run_once()
        request = fake.requests[0]
        self.assertEqual([t["speaker"] for t in turns_of(request)], ["agent", "candidate"])
        for word in ("ledger", "decision", "jd text", "invite", "consent"):
            self.assertNotIn(word, request.lower().replace("decisions", ""))

    async def test_the_evaluator_changes_no_session_event_ledger_or_decision(self) -> None:
        await self.finish_interview()
        async with self.db.connect() as conn:
            before = dict((await conn.execute(select(sessions))).mappings().one())
            n = await conn.scalar(select(func.count()).select_from(events))
        await self.evaluator(Fake(build)).run_once()
        async with self.db.connect() as conn:
            after = dict((await conn.execute(select(sessions))).mappings().one())
            self.assertEqual(await conn.scalar(select(func.count()).select_from(events)), n)
            self.assertEqual(await conn.scalar(select(func.count()).select_from(ledger_entries)), 0)
        self.assertEqual(before, after)
        self.assertIsNone(after["decision"])

    async def test_fabricated_quote_leaves_the_criterion_unresolved_not_scored(self) -> None:
        await self.finish_interview()
        fake = Fake(lambda r: build(r, (4, 4, None), quote="a sentence the candidate never said"))
        await self.evaluator(fake).run_once()
        report = (await self.evaluation())["verified_report"]
        by = {c["criterion_id"]: c for c in report["criteria"]}
        self.assertEqual((by["python"]["status"], by["python"]["score"]), ("unresolved", None))
        self.assertIn("invalid_quote", by["python"]["flags"])
        self.assertEqual((report["score"], report["coverage"]), (None, 0.0))  # nothing assessed; never a zero

    async def test_hypothetical_claim_is_unresolved(self) -> None:
        await self.finish_interview()
        await self.evaluator(Fake(lambda r: build(r, (4, 4, None), claim="hypothetical"))).run_once()
        by = {c["criterion_id"]: c for c in (await self.evaluation())["verified_report"]["criteria"]}
        self.assertEqual((by["python"]["status"], by["caching"]["status"]), ("unresolved", "unresolved"))
        self.assertIn("claim_hypothetical", by["caching"]["flags"])

    async def test_no_candidate_answers_means_no_call_and_everything_unassessed(self) -> None:
        await self.finish_interview(answer=None)
        fake = Fake(build)
        await self.evaluator(fake).run_once()
        row = await self.evaluation()
        self.assertEqual((fake.calls, row["score"], row["coverage"]), (0, None, 0.0))
        self.assertTrue(all(c["status"] == "unassessed" for c in row["verified_report"]["criteria"]))

    async def test_incomplete_session_is_not_evaluated(self) -> None:
        await self.start()
        async with self.db.begin() as conn:
            await conn.execute(insert(jobs_table).values(
                id=uuid.uuid4(), session_id=self.sid, kind="evaluate", dedupe_key=f"evaluate:{self.sid}", due_at=func.now()))
        self.now = datetime.now(UTC) + timedelta(seconds=2)
        fake = Fake(build)
        await self.evaluator(fake).run_once()
        self.assertEqual((fake.calls, await self.evaluation(), (await self.job())["last_error"]), (0, None, "not_completed"))

    async def test_logs_never_contain_transcript_text(self) -> None:
        await self.finish_interview(f"{ANSWER} {MARK}")
        with self.assertLogs("parakh.evaluator", level="INFO") as logs:
            await self.evaluator(Fake(lambda r: build(r, rationale=MARK))).run_once()
        self.assertNotIn(MARK, "\n".join(logs.output))


class IdempotencyTests(EvaluatorCase):
    async def test_a_duplicate_job_makes_no_call_and_no_second_row(self) -> None:
        await self.finish_interview()
        fake = Fake(build)
        await self.evaluator(fake).run_once()
        async with self.db.begin() as conn:
            await conn.execute(insert(jobs_table).values(
                id=uuid.uuid4(), session_id=self.sid, kind="evaluate", dedupe_key=f"evaluate:{self.sid}:again", due_at=func.now()))
        self.assertTrue(await self.evaluator(fake).run_once())
        async with self.db.connect() as conn:
            self.assertEqual(await conn.scalar(select(func.count()).select_from(evaluations)), 1)
        self.assertEqual(fake.calls, 1)  # the first run's single call only

    async def test_completion_enqueues_one_evaluate_job_and_save_is_repeatable(self) -> None:
        await self.finish_interview()
        async with self.db.connect() as conn:
            self.assertEqual(await conn.scalar(select(func.count()).select_from(jobs_table).where(jobs_table.c.kind == "evaluate")), 1)
        values = dict(transcript_hash="h", rubric_version="r", model="m", prompt_version="p", runs_json={}, verified_report={}, flags=[], score=None, coverage=0.0)
        self.assertTrue(await store.save_evaluation(self.db, self.sid, values))
        self.assertFalse(await store.save_evaluation(self.db, self.sid, values))

    async def test_transcript_hash_is_stable_across_runs(self) -> None:
        await self.finish_interview()
        turns = scoring.freeze_transcript(await store.list_events(self.db, self.sid))
        self.assertEqual(scoring.transcript_hash(turns, self.plan), scoring.transcript_hash(scoring.freeze_transcript(await store.list_events(self.db, self.sid)), self.plan))
        await self.evaluator(Fake(build)).run_once()
        self.assertEqual((await self.evaluation())["transcript_hash"], scoring.transcript_hash(turns, self.plan))


class RetryTests(EvaluatorCase):
    async def test_transient_failure_retries_later_and_saves_once(self) -> None:
        await self.finish_interview()
        fake = Fake(RuntimeError("boom"), build)
        e = self.evaluator(fake)
        await e.run_once()
        row = await self.job()
        self.assertEqual((row["state"], row["attempts"], row["last_error"]), ("pending", 1, "RuntimeError"))
        self.assertIsNone(await self.evaluation())
        self.assertFalse(await e.run_once())  # not due yet
        self.now += timedelta(minutes=5)
        self.assertTrue(await e.run_once())
        self.assertEqual((await self.job())["state"], "done")
        async with self.db.connect() as conn:
            self.assertEqual(await conn.scalar(select(func.count()).select_from(evaluations)), 1)

    async def test_malformed_pass_is_retried_then_fails_with_no_fabricated_result(self) -> None:
        await self.finish_interview()
        fake = Fake("not json")
        e = self.evaluator(fake)
        for _ in range(5):
            await e.run_once()
            self.now += timedelta(minutes=10)
        row = await self.job()
        self.assertEqual((row["state"], row["attempts"], row["last_error"]), ("failed", jobs.MAX_ATTEMPTS, "EvalFormatError"))
        self.assertIsNone(await self.evaluation())

    async def test_malformed_output_saves_nothing_and_retries(self) -> None:
        await self.finish_interview()
        fake = Fake("{}")
        await self.evaluator(fake).run_once()
        self.assertIsNone(await self.evaluation())
        self.assertEqual(((await self.job())["state"], fake.calls), ("pending", 1))

    async def test_a_bare_array_root_is_rejected_not_accepted(self) -> None:
        await self.finish_interview()
        fake = Fake(lambda r: json.dumps(json.loads(build(r))["criteria"]))
        await self.evaluator(fake).run_once()
        self.assertIsNone(await self.evaluation())
        self.assertEqual((await self.job())["last_error"], "EvalFormatError")

    async def test_rate_limit_honours_retry_after(self) -> None:
        await self.finish_interview()
        await self.evaluator(Fake(RateLimited(retry_after=40))).run_once()
        row = await self.job()
        self.assertEqual((row["state"], row["last_error"]), ("pending", "rate_limited"))
        self.assertGreaterEqual(row["due_at"], self.now + timedelta(seconds=40))

    async def test_timeout_is_retryable(self) -> None:
        await self.finish_interview()

        async def hang(*_):
            await asyncio.sleep(60)

        with unittest.mock.patch("api.evaluator.CALL_TIMEOUT_S", 0.05):
            await self.evaluator(hang).run_once()
        self.assertEqual((await self.job())["last_error"], "TimeoutError")


class ProviderError(Exception):
    """Shaped like openai.APIStatusError."""

    def __init__(self, status, body, headers=None) -> None:
        super().__init__("provider error")
        self.status_code, self.body = status, body
        self.response = unittest.mock.Mock(headers=headers or {})


class DiagnosticsTests(EvaluatorCase):
    SECRET = "failed_generation_SECRET"

    def error(self, status=400, message="Failed to generate JSON.\n" + "x" * 500, headers=None) -> ProviderError:
        body = {"error": {"message": message, "type": "invalid_request_error", "code": "json_validate_failed",
                          "failed_generation": self.SECRET}}
        return ProviderError(status, body, headers)

    def test_details_are_bounded_and_never_include_failed_generation_or_auth(self) -> None:
        details = error_details(self.error(headers={"authorization": "Bearer sk-SECRET", "retry-after": "7"}))
        self.assertEqual((details["status"], details["code"]), ("400", "json_validate_failed"))
        self.assertLessEqual(len(details["message"]), 200)
        self.assertNotIn("\n", details["message"])
        self.assertNotIn("retry-after", details)  # headers only for 429
        self.assertNotIn(self.SECRET, repr(details))
        self.assertNotIn("sk-SECRET", repr(details))

    def test_rate_limit_headers_are_an_allowlist(self) -> None:
        headers = {"retry-after": "12", "x-ratelimit-remaining-tokens": "0", "authorization": "Bearer sk-SECRET",
                   "set-cookie": "a=b"}
        details = error_details(self.error(429, "Rate limit reached", headers))
        self.assertEqual((details["retry-after"], details["x-ratelimit-remaining-tokens"]), ("12", "0"))
        self.assertNotIn("sk-SECRET", repr(details))
        self.assertNotIn("set-cookie", details)

    def test_plain_exceptions_give_only_the_class(self) -> None:
        self.assertEqual(error_details(RuntimeError("boom with MARK")), {"error": "RuntimeError"})

    async def test_the_failing_call_is_logged_with_attempt_and_job_behaviour_is_unchanged(self) -> None:
        await self.finish_interview()
        fake = Fake(self.error(429, "Rate limit", {"retry-after": "9"}))
        e = self.evaluator(fake)
        with self.assertLogs("parakh.evaluator", "WARNING") as logs:
            await e.run_once()
        text = "\n".join(logs.output)
        self.assertIn("evaluate_call_failed pass=1 attempt=1", text)
        self.assertEqual(fake.calls, 1)
        for forbidden in (self.SECRET, ANSWER, MARK, "Bearer"):
            self.assertNotIn(forbidden, text)
        row = await self.job()
        self.assertEqual((row["state"], row["attempts"]), ("pending", 1))
        self.assertIsNone(await self.evaluation())


class ReliabilityTests(EvaluatorCase):
    def provider(self, status, code, headers=None) -> ProviderError:
        return ProviderError(status, {"error": {"code": code, "message": "m"}}, headers)

    def test_reset_durations_parse(self) -> None:
        for text, want in (("58.5s", 58.5), ("1m2.3s", 62.3), ("250ms", 0.25), ("2m", 120.0), ("23", 23.0), ("x", None)):
            self.assertEqual(parse_duration(text), want, text)

    def test_delay_is_the_longest_provider_wait(self) -> None:
        exc = self.provider(429, "rate_limit_exceeded", {"retry-after": "24", "x-ratelimit-reset-tokens": "58.5s"})
        self.assertEqual(rate_limit_delay(exc), 58.5)
        self.assertIsNone(rate_limit_delay(self.provider(429, "x")))

    async def test_429_waits_for_the_token_window_and_without_headers_longer_than_a_minute(self) -> None:
        await self.finish_interview()
        exc = self.provider(429, "rate_limit_exceeded", {"retry-after": "24", "x-ratelimit-reset-tokens": "58.5s"})
        await self.evaluator(Fake(exc)).run_once()
        self.assertGreaterEqual((await self.job())["due_at"], self.now + timedelta(seconds=58.5))
        self.assertEqual((await self.job())["last_error"], "rate_limited")

    async def test_429_without_timing_waits_over_one_minute(self) -> None:
        await self.finish_interview()
        await self.evaluator(Fake(self.provider(429, "rate_limit_exceeded"))).run_once()
        self.assertGreaterEqual((await self.job())["due_at"], self.now + timedelta(seconds=60))

    async def test_json_validate_failed_retries_with_a_fresh_single_call(self) -> None:
        await self.finish_interview()
        fake = Fake(self.provider(400, "json_validate_failed"), lambda r: build(r))
        e = self.evaluator(fake)
        await e.run_once()
        row = await self.job()
        self.assertEqual((row["state"], row["last_error"], fake.calls), ("pending", "json_validate_failed", 1))
        self.now += timedelta(minutes=5)
        await e.run_once()
        self.assertEqual((fake.calls, (await self.job())["state"]), (2, "done"))
        self.assertEqual(len((await self.evaluation())["runs_json"]["passes"]), 1)

    async def test_one_call_per_attempt_never_concurrent(self) -> None:
        await self.finish_interview()
        running = peak = 0

        async def gen(instructions: str, request: str) -> str:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return build(request)

        await self.evaluator(gen).run_once()
        self.assertEqual(peak, 1)

    def test_request_asks_for_a_root_object_and_strict_schema_is_unchanged(self) -> None:
        self.assertIn("Never reply with a bare array", scoring.EVALUATOR_INSTRUCTIONS)
        self.assertEqual(scoring.EVALUATOR_SCHEMA["type"], "object")
        self.assertIs(scoring.EVALUATOR_SCHEMA["additionalProperties"], False)

    async def test_groq_call_is_strict_low_reasoning_single_request(self) -> None:
        import api.evaluator as mod

        created = []

        class Completions:
            async def create(self, **kw):
                created.append(kw)
                msg = unittest.mock.Mock(content="{}")
                return unittest.mock.Mock(choices=[unittest.mock.Mock(message=msg)])

        client = unittest.mock.Mock(chat=unittest.mock.Mock(completions=Completions()))
        with unittest.mock.patch("openai.AsyncOpenAI", return_value=client):
            await mod.groq_generate("k", "m")("i", "r")
        (kw,) = created
        self.assertTrue(kw["response_format"]["json_schema"]["strict"])
        self.assertEqual(kw["extra_body"], {"reasoning_effort": "low"})
        self.assertEqual(kw["response_format"]["json_schema"]["schema"], scoring.EVALUATOR_SCHEMA)

    async def test_other_bad_requests_fail_at_once_without_retry(self) -> None:
        await self.finish_interview()
        fake = Fake(self.provider(400, "invalid_request_error"))
        await self.evaluator(fake).run_once()
        row = await self.job()
        self.assertEqual((row["state"], row["last_error"], row["attempts"]), ("failed", "bad_request", 1))
        self.assertEqual(fake.calls, 1)

    async def test_requeue_is_guarded_and_idempotent(self) -> None:
        await self.finish_interview()
        self.assertEqual(await requeue_failed(self.db, self.sid, apply=True), "not_failed")
        e = self.evaluator(Fake(self.provider(400, "invalid_request_error")))
        await e.run_once()
        self.assertEqual((await self.job())["state"], "failed")
        self.assertEqual(await requeue_failed(self.db, self.sid), "would_requeue")
        self.assertEqual((await self.job())["state"], "failed")
        self.assertEqual(await requeue_failed(self.db, self.sid, apply=True, now=self.now), "requeued")
        row = await self.job()
        self.assertEqual((row["state"], row["attempts"], row["last_error"], row["claim_token"]), ("pending", 0, None, None))
        self.assertEqual(await requeue_failed(self.db, self.sid, apply=True), "not_failed")
        await self.evaluator(Fake(build)).run_once()
        self.assertEqual((await self.job())["state"], "done")
        async with self.db.connect() as conn:
            self.assertEqual(await conn.scalar(select(func.count()).select_from(jobs_table).where(jobs_table.c.kind == "evaluate")), 1)
        self.assertEqual(await requeue_failed(self.db, self.sid, apply=True), "already_evaluated")
        self.assertEqual(await requeue_failed(self.db, uuid.uuid4(), apply=True), "no_job")


class IsolationTests(EvaluatorCase):
    async def test_a_stuck_evaluator_does_not_block_a_live_interview(self) -> None:
        await self.finish_interview()
        other = await store.create_session(self.db, self.interview_id, f"hash-{uuid.uuid4().hex}", datetime.now(UTC) + timedelta(days=1))
        claimed = await store.claim_ownership(self.db, other.id, "agent-b")
        state = SessionState(director=d.start(self.plan, T0).snapshot)
        started = await store.start_session(
            self.db, other.id, "agent-b", claimed.version, state,
            to_datetime(state.director.started_at), to_datetime(state.director.deadline_at),
        )
        release, entered = asyncio.Event(), asyncio.Event()

        async def stuck(*_):
            entered.set()
            await release.wait()
            return "{}"

        stop = asyncio.Event()
        task = asyncio.create_task(self.evaluator(stuck).run(stop))
        await asyncio.wait_for(entered.wait(), 5)
        try:
            r = await asyncio.wait_for(
                store.append_event(self.db, other.id, "agent-b", started.version, answer_event("t1", "live answer"), state), 5
            )
            self.assertFalse(r.replayed)
        finally:
            stop.set()
            release.set()
            await asyncio.wait_for(task, 5)

    def test_voice_agent_never_imports_api_and_evaluator_writes_only_evaluations(self) -> None:
        for path in (ROOT / "agent").glob("*.py"):
            self.assertIsNone(re.search(r"^\s*(from|import)\s+api\b", path.read_text(encoding="utf-8"), re.M), path.name)
        source = (ROOT / "api" / "evaluator.py").read_text(encoding="utf-8")
        for forbidden in ("append_event", "complete_session", "start_session", "claim_ownership", "append_ledger",
                          "request_stop", "decision=", "decided_at", "update(sessions"):
            self.assertNotIn(forbidden, source, forbidden)


class ReportRouteTests(Completed, ta.ApiCase):
    async def test_requires_the_recruiter_token_and_404s_unknown_sessions(self) -> None:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            status, _, _ = await ta.call(self.app, "GET", f"/v1/sessions/{self.sid}", headers)
            self.assertEqual(status, 401)
        status, _, _ = await ta.call(self.app, "GET", f"/v1/sessions/{uuid.uuid4()}", ta.RECRUITER)
        self.assertEqual(status, 404)

    async def test_report_has_transcript_evidence_flags_and_no_automatic_decision(self) -> None:
        await self.finish_interview()
        status, data, _ = await ta.call(self.app, "GET", f"/v1/sessions/{self.sid}", ta.RECRUITER)
        self.assertEqual((status, data["status"], data["evaluation"]["state"]), (200, "completed", "pending"))
        await self.evaluator(Fake(build)).run_once()
        _, data, _ = await ta.call(self.app, "GET", f"/v1/sessions/{self.sid}", ta.RECRUITER)
        ev = data["evaluation"]
        self.assertEqual((ev["state"], ev["report"]["advisory"]), ("complete", True))
        self.assertEqual([t["speaker"] for t in data["transcript"]], ["agent", "candidate"])
        quote = ev["report"]["criteria"][0]["quotes"][0]
        turn = next(t for t in data["transcript"] if t["event_id"] == quote["event_id"])  # review link resolves to the candidate turn
        self.assertEqual((turn["speaker"], turn["text"][quote["start"] : quote["end"]]), ("candidate", QUOTE))
        self.assertIsNone(data["decision"])
        self.assertFalse({"recommendation", "hire", "verdict"} & set(data) | {"recommendation", "hire", "verdict"} & set(ev))

    async def test_decision_is_recruiter_only_completed_only_and_saved_as_given(self) -> None:
        path = f"/v1/sessions/{self.sid}/decision"
        status, _, _ = await ta.call(self.app, "PUT", path, {}, {"decision": "advance"})
        self.assertEqual(status, 401)
        # still invited: not completed yet
        status, _, _ = await ta.call(self.app, "PUT", path, ta.RECRUITER, {"decision": "advance"})
        self.assertEqual(status, 409)
        await self.finish_interview()
        for bad in ({"decision": "hire"}, {"decision": "advance", "extra": 1}, {}):
            status, _, _ = await ta.call(self.app, "PUT", path, ta.RECRUITER, bad)
            self.assertEqual(status, 422, bad)
        async with self.db.connect() as conn:
            before = dict((await conn.execute(select(sessions))).mappings().one())
        status, data, _ = await ta.call(self.app, "PUT", path, ta.RECRUITER, {"decision": "advance"})
        self.assertEqual((status, data["decision"]), (200, "advance"))
        first = data["decided_at"]
        _, again, _ = await ta.call(self.app, "PUT", path, ta.RECRUITER, {"decision": "advance"})
        self.assertEqual(again["decided_at"], first)  # a repeat keeps the original time
        _, report, _ = await ta.call(self.app, "GET", path.rsplit("/decision", 1)[0], ta.RECRUITER)
        self.assertEqual(report["decision"], "advance")
        async with self.db.connect() as conn:
            after = dict((await conn.execute(select(sessions))).mappings().one())
        for k in ("version", "snapshot", "owner", "deadline_at", "status"):
            self.assertEqual(before[k], after[k], k)  # the API write never touches agent-owned state
        status, _, _ = await ta.call(self.app, "PUT", f"/v1/sessions/{uuid.uuid4()}/decision", ta.RECRUITER, {"decision": "reject"})
        self.assertEqual(status, 404)

    async def test_nothing_in_the_system_sets_a_decision_automatically(self) -> None:
        await self.finish_interview()
        await self.evaluator(Fake(build)).run_once()
        _, data, _ = await ta.call(self.app, "GET", f"/v1/sessions/{self.sid}", ta.RECRUITER)
        self.assertEqual((data["evaluation"]["state"], data["decision"], data["decided_at"]), ("complete", None, None))

    async def test_interview_detail_returns_the_plan_for_recruiters_only(self) -> None:
        path = f"/v1/interviews/{self.interview_id}"
        status, _, _ = await ta.call(self.app, "GET", path, {})
        self.assertEqual(status, 401)
        status, data, _ = await ta.call(self.app, "GET", path, ta.RECRUITER)
        self.assertEqual((status, [c["id"] for c in data["plan"]["criteria"]]), (200, ["python", "caching", "testing"]))
        self.assertEqual([s["id"] for s in data["sessions"]], [str(self.sid)])
        status, _, _ = await ta.call(self.app, "GET", f"/v1/interviews/{uuid.uuid4()}", ta.RECRUITER)
        self.assertEqual(status, 404)

    async def test_failed_evaluation_is_surfaced_for_review(self) -> None:
        await self.finish_interview()
        e = self.evaluator(Fake("not json"))
        for _ in range(4):
            await e.run_once()
            self.now += timedelta(minutes=10)
        _, data, _ = await ta.call(self.app, "GET", f"/v1/sessions/{self.sid}", ta.RECRUITER)
        self.assertEqual((data["evaluation"]["state"], data["evaluation"]["error"]), ("failed", "EvalFormatError"))


if __name__ == "__main__":
    unittest.main()
