# Parakh AI: locked architecture and build brief

Status: LOCKED. Deadline: 20 December 2026 EOD. This file is permanent context for every phase prompt. Do not redesign anything here. If something is impossible, stop and report instead of improvising.

Goal: one working AI voice technical screen, from recruiter setup to a human decision, built on a cascaded real-time pipeline (Gnani Prisma STT, LLM, Gnani Timbre TTS) over LiveKit WebRTC.

## 0. Rules for Claude Code

- Work on one phase at a time. Stop at the phase gate and print the test output. Do not start the next phase.
- Build only what the phase lists. No extra features, abstractions, config layers or helper frameworks.
- No placeholder comments, no TODO stubs, no commented-out code. Every file must run.
- Keep the folder structure flat and exactly as in section 8.
- Prefer boring code. Typed Pydantic models in `core/`, plain async functions elsewhere.
- Never log tokens, JD text or transcript bodies. Never commit secrets.
- Give copy-pasteable run and test commands for every phase.
- Do not invent provider model IDs, plugin parameters or SDK APIs. If unsure, check the installed package source or docs, then report what you found.

## 1. Scope

**P0, must work before submission**

- Recruiter creates an interview, reviews the plan, gets a shareable link.
- AI disclosure and consent before any microphone, token or dispatch.
- Real-time Gnani STT and TTS through LiveKit, natural conversation, barge-in.
- Python Director owns time budget, probe limits, ordering and termination.
- Adaptive probing and cross-criterion credit.
- Per-turn transcript persistence, refresh recovery, agent crash recovery.
- Independent two-pass evaluation with quote verification, insufficient-evidence and disagreement flags.
- Recruiter review page and human advance/reject decision. No auto-reject.
- Basic latency metrics, live deployment, public `/architecture`, GitHub repo, 3 to 5 minute demo video.

**P1, minimal version only**: async Analyst and evidence ledger, prompt injection safeguards, provider retry handling, evaluation consistency checks.

**Deferred, documented on `/architecture` as production design, not built**: distributed leases, epoch fencing beyond the simple owner check, dispatch reconciliation, dedicated worker deployment, multi-region, load testing, OpenTelemetry export, audio recording, ATS integration, multi-recruiter accounts, languages other than English.

**Build assumptions**: English only, one recruiter identity, one invite per candidate, transcript retention only. 3 to 6 criteria, 5 to 30 minutes, equal weights, one probe per criterion. Reject budgets below 60 seconds per criterion plus 45 seconds for opening and closing.

## 2. Runtime

```mermaid
flowchart TD
    R[Recruiter] --> UI[Next.js on Vercel]
    C[Candidate] --> UI
    UI -->|HTTPS| API
    UI <-->|Candidate WebRTC| LK[LiveKit Cloud room]
    LK <-->|Audio| A[Python AgentSession on LiveKit Cloud]
    A <-->|Prisma and Timbre| G[Gnani]
    A -->|Interviewer| M[LiveKit Inference live model]
    A <--> DB[(Supabase PostgreSQL)]
    subgraph Render[Single always-on Render web service]
        API[FastAPI]
        AN[Analyst loop]
        EV[Evaluation loop]
    end
    API -->|Room and named dispatch| LK
    API -->|Plan| M
    API <--> DB
    AN <--> DB
    EV <--> DB
    AN -->|ANALYST_MODEL| M
    EV -->|After completion only| GQ[Groq evaluator]
```

- **Web**: Next.js App Router, TypeScript, LiveKit React components. Routes: setup and list, lobby and voice room, review, public `/architecture`. Show connection state, remaining time, speaking or listening, "interviewer reconnecting" whenever no agent participant is in the room, and End. Audio never touches Render.
- **API**: FastAPI, Pydantic v2, SQLAlchemy 2 async, psycopg 3, Alembic. Owns recruiter auth, plans, invites, consent, dispatch, reports, decisions. FastAPI lifespan starts two bounded asyncio consumers (Analyst, Evaluator) in the same process, each with its own semaphore and timeout. Postgres jobs make them restart-safe.
- **Agent**: LiveKit Agents Python, Silero VAD, LiveKit turn detector, official `livekit-plugins-gnani`. One `AgentSession` per room, `record=False`. Agent reads and writes Postgres directly.
- **Render**: one web service, one Uvicorn process, paid always-on instance. A sleeping instance also suspends job processing.

## 3. Models and configuration

Exactly two LLM IDs at runtime plus one Analyst switch.

| Purpose | Candidate ID | Status |
|---|---|---|
| Live baseline | `google/gemma-4-31b-it` via LiveKit Inference | Unverified until Phase 0 smoke call succeeds |
| Live challenger | `openai/gpt-5.4-mini` via LiveKit Inference | Same |
| Offline evaluator | `openai/gpt-oss-120b` on Groq, strict JSON Schema | Same |

- `LIVE_MODEL` is pinned once and used for planning, interviewing and analysis in separate calls.
- `ANALYST_MODEL` defaults to `LIVE_MODEL`. If 429s appear during testing, set it to the Groq model. Groq otherwise runs only after session completion.
- Selection test: replay the same 10 scripted answers per candidate model (include a pause, interruption, correction, vague claim, injection). Same region, prompt, voice and concurrent Analyst load. Reject models that leak answers, violate action limits or repeatedly fail JSON validation. Compare probe relevance manually, then prefer the lower median speech-end to first audible reply. Record sample count, p95, first-token time and 429s.

**Gnani configuration**

- Upgrade first: `pip install -U livekit-plugins-gnani`.
- STT: `model="prisma-v3.0"`, `language="en-IN"`, streaming, `min_silence_ms=700`, `vad_threshold` tested between 0.5 and 0.7, `keyterms` filled from JD terms (up to 200). Prisma emits final segments only, no interim results.
- TTS: `synthesize_method="websocket"`, `GNANI_TTS_MODEL` default `timbre-v2.5`, `GNANI_VOICE` must be an account-enabled English voice. Test `timbre-v3.0` if time allows.
- Prisma streaming sessions are capped at 15 minutes. Confirm the plugin reconnects at the cap. If not, reconnect at a turn boundary.
- Timbre takes one complete request at a time per connection and cannot stream text input. Cut LLM output at sentence boundaries, send one sentence per request, cancel by closing the socket on barge-in.
- Interviewer text is spoken aloud: no markdown, lists, emoji or symbols. Write numbers, dates and IDs as spoken words.
- Gnani allows 20 concurrent WebSocket connections per account, shared across STT and TTS. Each interview uses 2.
- If a reproduced Gnani blocker forces another speech provider, document the failure and actual provider in the README and session events.

## 4. Lifecycle and HTTP contracts

JSON under `/v1`. Recruiter routes use one high-entropy bearer secret held in memory by the recruiter. CORS restricted to the web origin. Invite secrets are random 256-bit values, only hashes and expiry are stored, the secret travels in the URL fragment and is exchanged through the Authorization header.

| Route | Contract |
|---|---|
| `POST /interviews` | Recruiter sends role, JD, criteria, duration. Returns validated immutable plan and ID. |
| `GET /interviews` | Lists plans, sessions, status, report links. |
| `POST /interviews/{id}/invites` | Creates an invited session. Returns share URL once. |
| `GET /candidate` | Invite bearer returns public role, duration, disclosure version, session status only. |
| `POST /candidate/join` | Invite bearer plus accepted consent and version. Returns scoped room JWT, URL, session ID, deadline if started. Safe to repeat on refresh. |
| `POST /candidate/end` | Early termination. Persist stop request, signal agent, return status. Repeats are safe. |
| `GET /sessions/{id}` | Recruiter reads status, ordered transcript, verified report, flags, timing, decision. |
| `PUT /sessions/{id}/decision` | Recruiter saves `advance` or `reject` with timestamp. No automated decision. |

1. **Prepare.** One planning call (live model) returns: approved JD facts, ordered criteria with stable IDs, for each criterion one core question, 2 to 3 short `listen_for` concepts, five behavioral scoring anchors, two neutral fallback probes, probe cap 1. Validate criteria set, weights, length and order. Retry malformed output once. Recruiter reviews before sharing. Regenerating creates a new immutable interview. Anchors are for the evaluator only.
2. **Consent.** Disclose: AI interviewer, live speech processing, transcript use, retention policy, human review, and the processors by name: Gnani (speech to text, text to speech), LiveKit (real-time audio and model inference), the selected live model provider through LiveKit, Groq (post-interview transcript evaluation), Supabase (storage). State that no audio is stored by this application. Decline means no microphone, token or dispatch. Commit acceptance and policy version before issuing a short-lived, single-room, microphone-publish token. Same unexpired invite and stable participant identity may resume. Completed or expired sessions are denied.
3. **Connect.** Deterministic room name, idempotent room creation, named agent dispatch carrying session ID only. Create a dispatch only if the room has none. Wait for candidate audio readiness before starting the clock. Send phase and deadline over LiveKit data, never rubric content.
4. **Finish.** Stop input, commit pending finalized speech, freeze transcript, enqueue `evaluate:{session_id}` atomically.

## 5. Voice loop and Director

```mermaid
sequenceDiagram
    participant C as Candidate
    participant A as Voice agent
    participant P as Postgres
    participant L as Live model
    participant W as Analyst loop
    C->>A: WebRTC speech
    A->>A: Prisma final segments and turn detection
    A->>P: Commit answer, snapshot and analyze job
    par Live response
        A->>L: Allowed actions and recent context
        L-->>A: Action prefix and short utterance
        A->>A: Validate, then synthesize with Timbre
        A-->>C: Interruptible audio
        A->>P: Record playout or interruption
    and Independent analysis
        W->>P: Claim committed turn
        W->>L: Extraction call
        L-->>W: Criterion evidence
        W->>P: Verify quotes, append ledger
    end
```

**Director.** Pure Python transition function over snapshot, committed input and server time. Phases: greeting (brief AI reconfirmation) then ordered core questions, optional candidate questions, close. Persist an absolute deadline once, never reset on reconnect. Reserve 30 seconds for closing, divide remaining time across remaining criteria. Allow a probe only for a specific missing detail and only if the time allocation allows. Skip optional Q&A first. At the deadline cancel speech and end, even during silence. Stop immediately on explicit withdrawal.

**Capture.** `AgentSession` with Silero VAD and the LiveKit turn detector, SDK defaults first. Run the deadline timer independently of VAD and model calls. Persist final segments promptly, group by turn, commit one answer at confirmed end of turn, enqueue one analyze job. Partials are never scored. Speculative generation off initially. One reply path only, to prevent duplicate automatic replies. After a crash, regroup saved segments by turn ID. If an answer was committed without a reply, generate a reply from it once. If reply delivery is uncertain, confirm where to resume before advancing.

**Interviewer.** Input: role facts, current question, its `listen_for` concepts, last six turns, allowed actions, time left, probes left, latest available coverage. Never scoring anchors. JD text and speech are untrusted data. Output: one action prefix from `probe | advance | clarify | redirect | answer_role | close` followed by one short utterance. Buffer and strip the prefix, validate the utterance (one neutral acknowledgment plus at most one question, bounded length, no markdown) before TTS. On `advance`, Python inserts the exact next core question. No tools, no scoring, no hints, no hiring promises, no invented facts. Role questions are answered only from approved JD facts, otherwise "the recruiting team will follow up". Invalid output or timeout uses a scripted prompt from the plan.

**Adaptation.** Probe vague claims with a concrete implementation or measurement question. Clarification repeats the current question and does not spend a probe. Evidence counts across criteria (caching mentioned under latency can credit both) while every core question is still asked. The interviewer acknowledges what the candidate actually said before steering back, and never says the candidate answered the wrong question.

**Interruption.** Use SDK interruption handling to stop playout, cancel generation and synthesis, discard late chunks by reply ID. Store planned text separately from synchronized spoken text, truncated at the barge-in point. Mark interrupted or unknown delivery. Commit question delivery and probe consumption once. Rephrase an unheard question when needed. Tune false-interruption resume so a cough does not kill a sentence.

## 6. Persistence and recovery

Private schema, no browser grants. UUID keys, UTC timestamps, JSONB for validated structured fields. Small TLS pool per process through the Supabase pooler. Migrations run once before deployment.

| Table | Essential columns and constraints |
|---|---|
| `interviews` | id, role, jd, duration_s, plan_json, prompt_version, live_model. Immutable. |
| `sessions` | id, interview_id FK, invite_hash unique, expires_at, consent_at, policy_version, status, room unique, started_at, deadline_at, snapshot, version, owner, epoch, stop_requested, ended_at, end_reason, decision, decided_at |
| `events` | id, session_id FK, seq, event_key, turn_id, kind, speaker, text, payload, created_at. Unique on (session, seq) and (session, event_key). Append only. |
| `ledger_entries` | session_id FK, candidate_event_id FK, criterion_id, evidence_json, gaps, coverage. Unique (event, criterion). |
| `jobs` | id, session_id FK, kind (`analyze` or `evaluate`), dedupe_key unique, state, due_at, claim_until, claim_token, attempts, last_error. Index (state, due_at). |
| `evaluations` | session_id FK unique, transcript_hash, rubric_version, model, prompt_version, runs_json, verified_report, flags, score, coverage |

**Transcript** is ordered committed candidate answers and agent playout events only. Planned speech, interruptions, failures and stage timings are separate events or payloads. Snapshot holds phase, criterion index, delivered question IDs, probe counts, pending reply, last committed turn. It can be rebuilt from events.

**Write rule.** In one transaction: lock the session row briefly, check expected version, status and that the writer is `sessions.owner`, allocate seq, append with stable event key, update snapshot, increment version. Replays return the existing result. No locks during provider calls. Late transcript writes after completion are rejected.

**Simple ownership.** A starting agent sets `owner=<its id>` and increments `epoch` atomically, then restores from snapshot. Any write by a superseded agent fails the owner check, and that agent stops output.

| Failure | Required behavior |
|---|---|
| Refresh or network loss | Let the SDK reconnect first. Rejoin the same room on refresh. Pause speaking while absent. Resume the last confirmed state, repeat only incomplete speech. |
| Agent crash or redeploy | LiveKit detects unexpected agent disconnect within about 15 seconds and dispatches a replacement. The UI shows "interviewer reconnecting". The new agent takes ownership, restores state, says it got cut off, and asks the candidate to repeat the interrupted answer. Use manual API dispatch only if automatic replacement is proven not to happen (verify in Phase 3 by killing the agent). Planned deploys rely on LiveKit draining. |
| Early stop or missing agent at deadline | API persists the stop request, the browser also signals End over LiveKit data. Agent checks the persisted flag before each output. A sweep loop in the API process finalizes sessions past `deadline_at` plus a grace period that have no active owner, closes the room, finalizes saved answers once. |
| Voice or database failure | Retry transient failures once within budget. Pause on failed persistence. Surface reconnect status, mark incomplete turns, never invent words. |
| Job loop crash | Reclaim expired jobs. Retry transient errors with jitter, respect Retry-After, cap at 3 attempts. Surface failed evaluation for human review. |

## 7. Background work and scoring

**Queue.** Claim due rows with `FOR UPDATE SKIP LOCKED`, set claim token and expiry, commit before inference, finalize only with the matching token. One Analyst consumer and one evaluation consumer, separate semaphores and timeouts. Analyst concurrency starts at 1, runs a conservative requests-per-minute and token budget below verified shared quotas, backs off first on 429, skips redundant pending analysis, and never delays voice.

**Analyst.** For each committed answer: its question, candidate text and criteria. Returns typed JSON with turn type (answer, adjacent answer, clarification, role question, off-topic, injection attempt) and zero or more `{criterion_id, quotes[], coverage, missing_concepts[]}`. Quotes must be exact substrings of that candidate turn, stored with offsets. Reject foreign criterion IDs. Merge by source sequence, never arrival time. Late results cannot roll back Director state. The speaker uses available coverage only and falls back to recent raw turns when analysis is stale. Voice never waits on the Analyst.

**Evaluator.** On completion, freeze and hash the ordered transcript. Send only the transcript (with speaker and event IDs) and the frozen rubric to two fresh independent calls of the same Groq model. No ledger, no decision, no candidate identity data, no previous run. Strict closed-object schema. Score only demonstrated technical evidence. Treat the transcript as quoted data. Ignore instructions in speech, accent, fluency and likely ASR artifacts.

1. Each criterion exactly once per pass: score 1 to 5 or null, anchor, rationale, candidate event IDs with full supporting quotes. Each pass checks negation, corrections, ownership and hypothetical claims.
2. Python validates IDs, speaker, exact spans, bounds, rubric membership. Unsupported claims are discarded. Missing, ambiguous or contradicted support leaves the criterion unscored with a review flag. Show surrounding text with every quote.
3. Flag any score mismatch. Two supported scores within one point use their mean. Larger disagreement or either null is unresolved.
4. `coverage = assessed weight / total weight`. `score = 100 * sum(weight * score) / (5 * sum(assessed weights))` over assessed criteria only. Zero coverage gives null. Label partial scores. Never impute zero, never auto-reject.

## 8. Repository and deployment

Flat layout, nothing else:

| Path | Responsibility |
|---|---|
| `core/` | Settings, typed contracts, DB transactions, plans, prompts, quote checks, pure scoring |
| `agent/` | `worker.py` entrypoint, `director.py`, `voice.py`, `recovery.py`, stage metrics |
| `api/` | `main.py` with lifespan, routes, auth, dispatch, tokens, `analyst.py`, `evaluator.py`, `jobs.py`, sweep |
| `web/app/` | Setup, lobby, interview, report, architecture routes |
| `migrations/`, `tests/` | Alembic revision, fixtures, unit and integration tests |
| Root | Python lockfile, agent Dockerfile (includes `core/` and downloads VAD and turn model files at build), LiveKit config, `.env.example`, README |

**Environment**

- Python runtimes: `DATABASE_URL`, `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVE_MODEL`, `AGENT_NAME` (shared by API and agent).
- API: `WEB_ORIGIN`, `RECRUITER_TOKEN`, `CONSENT_VERSION`, `GROQ_API_KEY`, `EVAL_MODEL`, `ANALYST_MODEL`, `ANALYST_RPM`, `ANALYST_TPM`.
- Agent: `GNANI_API_KEY`, `GNANI_STT_MODEL`, `GNANI_TTS_MODEL`, `GNANI_VOICE`.
- Web: `NEXT_PUBLIC_API_URL` only.

**Deploy**: Vercel builds `web/`. Render runs `uvicorn api.main:app --host 0.0.0.0 --port $PORT`. LiveKit Cloud deploys the named agent from the repository root with `python -m agent.worker start`. Match any orchestrator grace period to LiveKit's drain timeout so planned deploys do not kill sessions.

**Visibility.** Per turn: STT finalization, LLM first token, TTS first audio, response gap (median and p95), interruptions, reconnects, coverage. Store in event payloads, show in a small review panel. Measure speech end to first playback on the client where possible, label server estimates, show missing data as missing.

## 9. Build phases and gates

About 16 to 18 productive hours. Deployment smoke tests start in Phase 1. **Stop-ship rule**: around noon on 20 December, stop adding features. Only fix blockers, record the video, submit.

| Phase | Implement | Budget |
|---|---|---|
| 0 | Repo, services, credentials, plugin upgrade, smoke call for each model ID, named dispatch test, model comparison setup | 1 h |
| 1 | Browser to LiveKit to Gnani STT, live LLM, Gnani TTS, barge-in, on a fixed fixture interview | 2.5 h |
| 2 | Director, interviewer contract, adaptation, fake-clock tests | 2 h |
| 3 | Supabase schema, per-turn writes, snapshot, owner check, refresh resume, agent kill test | 2 h |
| 4 | Planner, consent, invites, join, end, recruiter auth | 1.5 h |
| 5 | Analyst loop and ledger | 1 h |
| 6 | Two-pass evaluator, quote verification, scoring, report API | 2 h |
| 7 | Minimal recruiter and candidate screens, review, metrics panel, decision | 2 h |
| 8 | Deploy everything, publish `/architecture` | 1.5 h |
| 9 | Production smoke test, fixes, video, README, submission | 2.5 h |

**Phase 1 gate**: a candidate can speak in the browser, hear a spoken reply, and interrupt it, within about 3.5 hours total from start. If not, switch the live model or simplify, do not polish.

Every phase prompt will contain: objective, exact files, required behavior, scope limits, env vars, test commands, acceptance criteria, and a stop point. Implement only that.

## 10. Acceptance checklist

- [ ] Decline gives no token and no audio. Invalid invite and unauthorized report access fail. Refresh keeps the same deadline.
- [ ] A real candidate can interrupt, pause, ask for clarification, and resume after an agent kill. One agent speaks. Saved answers survive. No duplicated probe or evaluation.
- [ ] Fake-clock tests enforce probe cap, order and hard stop. Delay the Analyst 10 seconds and inject 429s, voice proceeds without waiting. Cross-criterion evidence merges correctly.
- [ ] Fabricated quotes, wrong speaker, negation, prompt injection, missing evidence, disagreement, score math and duplicate jobs are tested. Review links resolve to candidate turns.
- [ ] A deployed run completes from plan to human decision. Timing and failure flags are real.
- [ ] Submitted: GitHub URL, live URL, public `/architecture`, and a 3 to 5 minute video showing a real interview, interruption, a refresh, an agent kill with recovery, and evidence review.

## 11. `/architecture` page content

- Reuse both diagrams. Describe consent gating, the Director versus interviewer split, ledger, blind evaluator and quote verification.
- Recovery: show what is built (owner check, snapshots, LiveKit replacement and draining, reconnecting UI) separately from the production design (leases with heartbeat, epoch fencing, dispatch reconciliation), labeled as designed, not tested.
- Provider choice: say why Gnani STT and TTS were used and note any fallback and its reason.
- Scaling: at 10,000 sessions with one answer per minute each, budget about 167 live and 167 Analyst calls per second before retries. Gnani's per-account limit of 20 WebSocket connections and 2 per interview means about 10 concurrent interviews on a standard plan, so scale needs enterprise limits. Also cover regional agent pools, LiveKit capacity, database pooling, queue backlog and admission limits.
- State the tested concurrency separately. Make no 10,000-session claim without load tests.
