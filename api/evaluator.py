"""Evaluator: two independent post-interview passes, verified and reconciled in Python.

Consumes `evaluate` jobs in the API process, after the session is completed. It reads the frozen
transcript and the rubric, makes two fresh concurrent calls with byte-identical requests (neither
sees the other's output, a ledger, a decision or any candidate identity), verifies every claim with
`core.scoring`, and inserts one `evaluations` row. It writes nothing else: no session, event, ledger
or decision. The score is advisory; the recruiter decides. Failures retry within bounds and then the
job stays failed for human review, with no fabricated result. Nothing here logs transcript text,
model output or secrets.
"""

import asyncio
import logging
import random
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from api import jobs
from api.analyst import _rate_limited, _retry_after, _sleep_or_stop
from core import scoring, store
from core.planner import Generate

logger = logging.getLogger("parakh.evaluator")

EVALUATE_KIND = "evaluate"
CALL_TIMEOUT_S = 90.0
LEASE_S = 300.0
IDLE_POLL_S = 3.0
ERROR_BACKOFF_S = 5.0
RETRY_BASE_S = 5.0
RETRY_MAX_S = 120.0
RATE_LIMIT_BACKOFF_S = 30.0
PASSES = 2
GROQ_BASE_URL = "https://api.groq.com/openai/v1"


def groq_generate(api_key: str, model: str) -> Generate:
    """Strict JSON Schema calls to Groq's OpenAI-compatible endpoint. Temperature is the same for both passes."""
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=api_key, base_url=GROQ_BASE_URL, max_retries=0)

    async def generate(instructions: str, request: str) -> str:
        response = await client.chat.completions.create(
            model=model,
            temperature=0.2,
            messages=[{"role": "system", "content": instructions}, {"role": "user", "content": request}],
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "evaluation", "strict": True, "schema": scoring.EVALUATOR_SCHEMA},
            },
        )
        return response.choices[0].message.content or ""

    return generate


MAX_ERROR_MESSAGE_CHARS = 200
RATE_LIMIT_HEADERS = (
    "retry-after",
    "x-ratelimit-limit-requests",
    "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-remaining-tokens",
    "x-ratelimit-reset-requests",
    "x-ratelimit-reset-tokens",
)


def error_details(exc: BaseException) -> dict[str, str]:
    """Safe, bounded fields for a failed provider call. Never the request, a header other than the
    rate-limit allowlist, `failed_generation` or any other part of the response body."""
    details = {"error": type(exc).__name__[:60]}
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        details["status"] = str(status)
    body = getattr(exc, "body", None)
    err = body.get("error", body) if isinstance(body, dict) else None
    code = (err.get("code") or err.get("type")) if isinstance(err, dict) else getattr(exc, "code", None)
    if isinstance(code, str) and code:
        details["code"] = code[:60]
    message = err.get("message") if isinstance(err, dict) else None
    if not isinstance(message, str):
        message = getattr(exc, "message", None)
    if isinstance(message, str) and message:
        details["message"] = " ".join(message.split())[:MAX_ERROR_MESSAGE_CHARS]
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if status == 429 and headers is not None:
        for name in RATE_LIMIT_HEADERS:
            value = headers.get(name)
            if value is not None:
                details[name] = str(value)[:40]
    return details


def _retry_after_header(exc: BaseException) -> float | None:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    try:
        value = float(headers.get("retry-after")) if headers is not None else None
    except (TypeError, ValueError):
        value = None
    return value if value and value > 0 else _retry_after(exc)


class Evaluator:
    def __init__(
        self,
        db,
        generate: Generate,
        model: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.db, self.generate, self.model, self.clock = db, generate, model, clock

    async def run_once(self) -> bool:
        job = await jobs.claim(self.db, EVALUATE_KIND, self.clock(), LEASE_S)
        if job is None:
            return False
        await self._process(job)
        return True

    async def run(self, stop: asyncio.Event | None = None) -> None:
        """Consume jobs until stopped. Never raises: a failing loop must not take the API down."""
        stop = stop or asyncio.Event()
        while not stop.is_set():
            try:
                busy = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("evaluator_loop_error error=%s", type(exc).__name__)
                busy = False
                await _sleep_or_stop(stop, ERROR_BACKOFF_S)
            if not busy:
                await _sleep_or_stop(stop, IDLE_POLL_S)

    async def _process(self, job: jobs.Job) -> None:
        sid = job.session_id
        try:
            if await store.get_evaluation(self.db, sid) is not None:
                await jobs.finish(self.db, job)  # a repeat of finished work: no model call
                logger.info("evaluate_skipped job=%s reason=already_evaluated", job.id)
                return
            session = await store.get_session(self.db, sid)
            if session.status != "completed":
                await jobs.fail(self.db, job, "not_completed")
                logger.warning("evaluate_failed job=%s reason=not_completed", job.id)
                return
            plan = (await store.get_interview(self.db, session.interview_id)).plan
            turns = scoring.freeze_transcript(await store.list_events(self.db, sid))
            if not any(t.speaker == "candidate" for t in turns):
                runs: list = []
                report = scoring.empty_report(plan, "no_candidate_answers")
            else:
                request = scoring.render_request(plan, turns)
                raws = await asyncio.gather(*(self._call(request, n, job.attempts) for n in range(1, PASSES + 1)))
                parsed = [scoring.parse_pass(raw, plan) for raw in raws]
                verified = [scoring.verify_pass(p, turns) for p in parsed]
                report = scoring.build_report(plan, verified[0], verified[1])
                runs = [p.model_dump(mode="json") for p in parsed]
            saved = await store.save_evaluation(
                self.db,
                sid,
                dict(
                    transcript_hash=scoring.transcript_hash(turns, plan),
                    rubric_version=scoring.rubric_version(plan),
                    model=self.model,
                    prompt_version=scoring.EVAL_PROMPT_VERSION,
                    runs_json={"passes": runs},
                    verified_report=report,
                    flags=report["flags"],
                    score=report["score"],
                    coverage=report["coverage"],
                ),
            )
            await jobs.finish(self.db, job)
        except asyncio.CancelledError:
            raise
        except store.NotFound:
            await jobs.fail(self.db, job, "not_found")
            logger.warning("evaluate_failed job=%s reason=not_found", job.id)
            return
        except Exception as exc:
            await self._retry(job, exc)
            return
        logger.info(
            "evaluate_done job=%s saved=%s coverage=%s flags=%d attempts=%d",
            job.id, saved, report["coverage"], len(report["flags"]), job.attempts,
        )

    async def _call(self, request: str, pass_no: int = 0, attempt: int = 0) -> str:
        try:
            return await asyncio.wait_for(self.generate(scoring.EVALUATOR_INSTRUCTIONS, request), CALL_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Logged per pass, so both failures show even though gather surfaces only the first.
            fields = " ".join(f"{k}={v!r}" for k, v in error_details(exc).items())
            logger.warning("evaluate_call_failed pass=%d attempt=%d %s", pass_no, attempt, fields)
            raise

    async def _retry(self, job: jobs.Job, exc: Exception) -> None:
        limited = _rate_limited(exc)
        code = "rate_limited" if limited else type(exc).__name__[:60]
        delay = _retry_after_header(exc)
        if limited:
            delay = delay or RATE_LIMIT_BACKOFF_S
        if delay is None:
            delay = min(RETRY_MAX_S, RETRY_BASE_S * 2 ** (job.attempts - 1))
        delay *= random.uniform(1.0, 1.5)  # jitter; never shorter than the provider asked
        state = await jobs.retry(self.db, job, code, self.clock() + timedelta(seconds=delay))
        logger.warning("evaluate_retry job=%s error=%s attempts=%d state=%s", job.id, code, job.attempts, state)
