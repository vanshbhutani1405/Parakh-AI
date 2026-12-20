# Parakh AI

AI voice technical screen. The locked specification is [FINAL_ARCHITECTURE.md](FINAL_ARCHITECTURE.md).

## Setup

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.lock
Copy-Item .env.example .env
.\venv\Scripts\python.exe -m livekit.agents download-files
```

Fill in the secrets in `.env`. Never commit it. The agent needs `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVE_MODEL`, `AGENT_NAME`, `GNANI_API_KEY`, `GNANI_STT_MODEL`, `GNANI_TTS_MODEL` and `GNANI_VOICE`. It refuses to start and names any that are missing.

## Phase 1 voice prototype

Start the agent, then the local harness, each in its own terminal:

```powershell
.\venv\Scripts\python.exe -m agent.worker dev
```

```powershell
.\venv\Scripts\python.exe -m tests.harness.server
```

Open http://127.0.0.1:8787 in Chrome or Edge, click **Connect and speak**, and allow the microphone. The harness server binds to 127.0.0.1 only. It creates a fresh room, dispatches `AGENT_NAME` once, and returns a 10-minute token that can join only that room and publish only a microphone. API secrets never reach the browser.

Scripted real-provider test (16-bit mono WAV clips; prints timings only):

```powershell
.\venv\Scripts\python.exe -m tests.harness.voice_e2e answer1.wav interrupt.wav answer2.wav
```

Offline unit tests:

```powershell
.\venv\Scripts\python.exe -m unittest tests.test_sentence_tts -v
```

## Phase 2 Director

`agent/director.py` is a deterministic interview state machine. It uses pure functions over a frozen `Snapshot`, the immutable `core.plan.InterviewPlan` and a caller-supplied `now`. It calls no model, LiveKit, HTTP or database. The interviewer LLM only proposes an action prefix and an utterance; the Director validates both and decides what is said.

```powershell
.\venv\Scripts\python.exe -m unittest tests.test_director tests.test_sentence_tts -v
```

`core/prompts.py` holds the interviewer contract: fixed instructions, plus the per-turn input that `director.interviewer_input` builds (role facts, current question, `listen_for`, last six turns, allowed actions, time left, probes left, latest coverage; never anchors). `agent/worker.py` still uses its Phase 1 fixture prompt until the Director is wired in.

Values set by the spec: 30 s closing reserve, one probe per criterion, at least 60 s per criterion plus 45 s for opening and closing, 3 to 6 criteria, 5 to 30 minutes. Values chosen here, because the spec gives none: `PROBE_MIN_S = 30`, `CANDIDATE_QA_MIN_S = 60` and `MAX_UTTERANCE_WORDS = 60`.

## Phase 3 Persistence

- `core/db.py` holds the schema: six tables in the private `parakh` Postgres schema.
- `migrations/` holds the Alembic revision.
- `core/store.py` holds the transactions.
- `agent/recovery.py` holds the persisted session state and the resume rules.

Apply the schema once `DATABASE_URL` is set. Use the Supabase pooler URL with the `postgresql+psycopg://` scheme.

```powershell
.\venv\Scripts\python.exe -m alembic -c migrations/alembic.ini upgrade head
```

Preview the SQL without connecting:

```powershell
.\venv\Scripts\python.exe -m alembic -c migrations/alembic.ini upgrade head --sql
```

Run the tests:

```powershell
.\venv\Scripts\python.exe -m unittest tests.test_store tests.test_director tests.test_sentence_tts -v
```

The persistence tests run the real store code on a temporary SQLite database. With `TEST_DATABASE_URL` set to a disposable Postgres database, they run in a throwaway schema there, including a row-lock concurrency test. Never point it at production.

**Agent wiring:**
- A dispatch whose metadata is a session ID runs the persisted interview (`InterviewRun` in `agent/recovery.py`).
- A dispatch without metadata runs the Phase 1 fixture interview, unchanged.
- A session needs an interview and session row first. Phase 4 creates these, along with the dispatch.

`rebuild()` reconstructs session state from the event history. The agent uses it when the stored snapshot is unusable.

```powershell
.\venv\Scripts\python.exe -m unittest tests.test_recovery tests.test_store tests.test_director tests.test_sentence_tts -v
```

**Windows note:** Smart App Control blocks the compiled modules of SQLAlchemy and psycopg.
- **SQLAlchemy:** the Windows venv uses SQLAlchemy's official pure-Python wheel of the same version (`pip install --force-reinstall --no-deps --only-binary=:all: --platform any sqlalchemy==2.1.10`). A plain `pip install -r requirements.lock` on Windows brings the blocked build back.
- **psycopg:** it cannot load on Windows at all. Run migrations and Postgres tests from Linux or WSL, or in deployment.

## Phase 4 API

`api/` is the FastAPI service (`/v1`): recruiter routes (create interview, list, create invite) and candidate routes (details, join, end). Recruiter routes need `Authorization: Bearer $RECRUITER_TOKEN`; candidate routes take the invite secret from the URL fragment as the bearer. `core/planner.py` turns role, JD, criteria and duration into a validated plan through the live model.

Run locally. On Windows use the module entry, because Uvicorn's CLI builds its own event loop and ignores the selector policy psycopg needs. On Linux or Render use the plain command from the spec.

```powershell
.\.venv\Scripts\python.exe -m api.main
```

```powershell
uvicorn api.main:app --host 0.0.0.0 --port $PORT
```

Tests (in-process, SQLite, fake LiveKit and planner):

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_api -v
```

## Engineering notes

### Sentence-level Timbre synthesis (livekit-agents 1.9.6, livekit-plugins-gnani 1.9.6)

- In livekit-agents 1.9 a `SynthesizeStream` carries one segment. Text pushed after its first flush is ignored with a deprecation warning. This is SDK-wide, not Gnani-specific. The Phase 0 note that the Gnani `stream()` drops text after the first flush is this contract.
- AgentSession never flushes mid-reply. It splits LLM output at `FlushSentinel` into separate segments and opens a new stream for each, and the default `tts_node` pushes all chunks and then calls `end_input()` once. So no reply text is dropped. Measured live: every reply logged `input_chars == synth_chars`.
- The Gnani plugin's own `stream()` waits for the whole reply and sends it as one request, so speech cannot start until the LLM finishes. The agent therefore wraps Gnani TTS in `tts.StreamAdapter`. The adapter splits text into sentences with blingfire and awaits one `synthesize()` call per sentence, in order. Each call opens one Timbre WebSocket (`synthesize_method="websocket"`), so at most one Timbre socket is open per reply (measured maximum: 1).
- Known risk: if a sentence's WebSocket fails after sending some audio, the SDK retry re-synthesizes that sentence, and `StreamAdapter` forwards both attempts. That would repeat part of a sentence. This has not been observed.

### Barge-in and cancellation (measured live)

- Interruptions use the SDK defaults: the adaptive detector on LiveKit Cloud, with `resume_false_interruption=True` and `false_interruption_timeout=2.0`. When the candidate speaks, playout is paused at once and the agent switches to listening. Synthesis continues in the background so a cough can resume the sentence. When a Prisma final confirms a real interruption, the speech is marked interrupted, its tasks are cancelled and the buffer is cleared. No agent audio reached the client after the pause in any test run.
- The SDK disables interruptions for the first 3 seconds of the agent's first speech while echo cancellation warms up (`aec_warmup_duration`).
- Cancelling a Timbre request mid-synthesis sends no provider message. The socket is closed, and it took 1.08 to 1.23 seconds to close in live tests (n=5), not 10 seconds. Late frames are discarded because the stream has no consumer.

### Voice

`GNANI_VOICE=Pranav` with `timbre-v2.5` and `language="en-IN"` synthesized successfully on this account (36 sentence requests).

### Windows Smart App Control blocks the live LLM

On this machine Smart App Control is in enforce mode and blocks the unsigned native module `jiter` (Code Integrity event 3077). The `openai` SDK imports `jiter`, and LiveKit Inference uses that SDK for streaming chat, so every LLM call fails before any request is sent. Run the agent where this policy does not apply (for example Linux, WSL or LiveKit Cloud), or change the policy on this machine.

## Phase 5 and 6: Analyst and Evaluator

`python -m api.main` also starts two background consumers. The Analyst writes criterion-linked evidence to `ledger_entries`. After a session completes, the Evaluator makes **one** `EVAL_MODEL` call on Groq (MVP: single-pass, no longer cross-checked by an independent second pass; needs `GROQ_API_KEY`; without it evaluate jobs wait in the queue), verifies every quote, speaker and claim type in Python and stores one advisory evaluation. A score that fails verification is left unresolved for human review. A failed job can be returned to the queue with `python -m api.requeue <session_id> [--apply]` (dry run by default). Read it with `GET /v1/sessions/{id}` (recruiter token). No hiring decision is made automatically.

## Phase 7: Web app

`web/` is the Next.js (App Router, TypeScript, Tailwind) frontend. It is a client of the FastAPI API only.

```powershell
cd web
npm install
$env:NEXT_PUBLIC_API_URL = "http://localhost:8000"   # optional; this is the default
npm run dev                                           # http://localhost:3000
```

Run the API with `python -m api.main` and keep `WEB_ORIGIN=http://localhost:3000` in `.env` (CORS and invite links). Recruiters sign in at `/` with the recruiter token (kept in `sessionStorage` only). Invites open `/lobby#<secret>`; the secret is moved to `sessionStorage` and removed from the address bar. Microphone, join token and LiveKit connection happen only after explicit consent.

## Phase 8: Architecture page and deployment preparation

Nothing below has been deployed. These are the prepared files and the steps to follow.

### Architecture page

`/architecture` is a public page in the Next.js app. It shows `architecture.png` and Mermaid diagrams. Place the image in the repo root, then copy it:

```powershell
Copy-Item architecture.png web/public/architecture.png
```

If the file is missing the page shows a notice instead of the image.

### Target layout

| Part | Host | Prepared file |
| --- | --- | --- |
| Web app | Vercel (root directory `web`) | `web/.env.example` |
| API plus Analyst/Evaluator consumers | Render web service | `render.yaml` |
| Agent worker | LiveKit Cloud | `Dockerfile`, `.dockerignore` |
| Database | Supabase Postgres | `migrations/` |

### Environment variables

Never commit real values. Names only:

| Variable | API | Agent | Web | Notes |
| --- | --- | --- | --- | --- |
| `DATABASE_URL` | yes | yes | no | Use the Supabase transaction pooler (port 6543, `*.pooler.supabase.com`). The direct host `db.<ref>.supabase.co` is IPv6-only and fails from IPv4-only hosts. |
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | yes | yes | no | Confirm whether LiveKit Cloud injects these for the agent. |
| `LIVE_MODEL`, `AGENT_NAME` | yes | yes | no | `AGENT_NAME` must be identical on both sides. |
| `GNANI_API_KEY`, `GNANI_STT_MODEL`, `GNANI_TTS_MODEL`, `GNANI_VOICE` | no | yes | no | |
| `RECRUITER_TOKEN`, `WEB_ORIGIN`, `CONSENT_VERSION` | yes | no | no | `WEB_ORIGIN` is the exact Vercel https origin, no trailing slash. It is the only CORS origin and the invite link base. |
| `GROQ_API_KEY`, `EVAL_MODEL`, `ANALYST_*` | yes | no | no | Without `GROQ_API_KEY` the Evaluator stays off and the API still runs. |
| `NEXT_PUBLIC_API_URL` | no | no | yes | Public API base URL. The only variable the web app reads. |
| `LOG_LEVEL` | optional | | | Default `INFO`. |

### 1. Database (Supabase)

Review the SQL offline first:

```powershell
python -m alembic -c migrations/alembic.ini upgrade head --sql
```

Apply it with a session or direct connection (not the transaction pooler), from a network that can reach it:

```powershell
python -m alembic -c migrations/alembic.ini upgrade head
```

The migration is not part of the Render start command, so a deploy never changes the schema on its own.

### 2. API (Render)

Create a Blueprint from `render.yaml`. Fill in the secrets marked `sync: false`. Use an always-on plan, because the Analyst and Evaluator consumers run inside the API process. Start command: `uvicorn api.main:app --host 0.0.0.0 --port $PORT`. Health checks:

- `GET /healthz` is liveness only.
- `GET /readyz` runs `SELECT 1` and returns 503 when the DB is unreachable. Neither returns details.

Locally on Windows use `python -m api.main`. It selects the event loop psycopg needs. Linux does not need it.

### 3. Agent (LiveKit Cloud)

The `Dockerfile` builds from the repo root and copies only `agent/` and `core/`. Create and deploy with the `lk agent` commands, and pass the agent variables above as secrets. Check `lk agent create --help` for the exact flags. The agent does not depend on the API process.

### 4. Web (Vercel)

Import the repo, set the root directory to `web`, and set `NEXT_PUBLIC_API_URL`. Then set `WEB_ORIGIN` on Render to the resulting origin.

### Not yet verified

- The Docker image build and the hosted deploys have not been run.
- A startup against Supabase from a real deploy host has not been run.
- The Analyst's coverage is not fed into the Director. That is a known limitation.

### Deleting an interview (migration 0002)

`DELETE /v1/interviews/{id}` (recruiter token) permanently deletes an interview, its sessions, events, ledger, jobs and evaluations in one transaction. It returns 409 while any session is active (status `active`, or claimed by an agent and not completed). The `events` table stays append-only: revision `0002` replaces the events trigger function so a DELETE is allowed only inside this operation, for events of that one interview (the transaction sets `parakh.deleting_interview` with `set_config(..., true)`, which ends at commit or rollback). UPDATE is still always rejected and the interviews immutability trigger is unchanged. Apply it before using Delete against Supabase: `python -m alembic -c migrations/alembic.ini upgrade head`. Without it, deleting an interview that has events fails and rolls back. Anyone with database credentials could set the same setting, so this guards against mistakes, not a hostile database role.
