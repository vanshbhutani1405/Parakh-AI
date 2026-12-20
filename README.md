<div align="center">

# Parakh AI

**An AI voice interviewer that runs the first technical screen, then hands recruiters evidence they can check.**

<p>
  <img alt="Python 3.11" src="https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="Next.js 15" src="https://img.shields.io/badge/Next.js-15-000000?logo=nextdotjs&logoColor=white">
  <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white">
  <img alt="LiveKit" src="https://img.shields.io/badge/LiveKit-Agents-1F2937">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-Supabase-4169E1?logo=postgresql&logoColor=white">
  <img alt="Status" src="https://img.shields.io/badge/status-MVP-blue">
</p>

[What it is](#what-is-parakh-ai) · [Capabilities](#key-capabilities) · [How it works](#how-it-works) · [Stack](#technology-stack) · [Get started](#getting-started) · [Deployment](#deployment) · [Security](#security-and-privacy) · [**Architecture →**](ARCHITECTURE.md)

<br>

<img src="architecture.png" alt="Parakh AI system architecture" width="900">

<sub>Design-time overview. The current evaluator runs one pass, not two. See <a href="ARCHITECTURE.md#8-evaluation-and-scoring">ARCHITECTURE.md</a> for the implemented system.</sub>

</div>

---

## What is Parakh AI?

Early technical screens take engineering time and are hard to compare between candidates. Parakh AI runs that first conversation by voice, against the same recruiter-defined criteria every time, and returns a report in which every score points at something the candidate actually said.

<table>
<tr>
<td width="50%" valign="top">

**Recruiter**
1. Enter a role, a job description and 3–6 criteria.
2. Review the generated plan: questions, concepts to listen for, scoring anchors.
3. Send a one-time invite link.
4. Read the report: scores, exact quotes with context, flags, full transcript.
5. Record the decision: advance or reject.

</td>
<td width="50%" valign="top">

**Candidate**
1. Open the link and read who processes their data.
2. Consent. Nothing connects before this.
3. Allow the microphone and talk to an AI interviewer for the planned duration.
4. Can end the interview at any time.

No account and no app to install.

</td>
</tr>
</table>

## Key capabilities

| | |
| --- | --- |
| **Real-time voice interviews** | Streaming speech recognition, sentence-level speech synthesis, barge-in handling and silence prompts. |
| **Structured planning** | The job description becomes an immutable plan: ordered criteria, a core question and fallback probes for each, and five behavioural scoring anchors. |
| **Adaptive follow-ups** | The interviewer can probe a vague answer, clarify, or steer back, within strict limits. |
| **Controlled progression** | A deterministic Python Director owns timing, question order, probe limits and termination. The language model only proposes. |
| **Evidence-based evaluation** | After the interview a model scores the transcript. Python then rejects any score that lacks an exact candidate quote. Unsupported criteria stay unassessed. |
| **Human-owned decisions** | Reports are advisory. The advance/reject decision is saved only by a recruiter. |

## How it works

```mermaid
flowchart LR
    R["Recruiter"] --> W["Next.js app"]
    C["Candidate"] --> W
    W -->|"HTTPS"| A["FastAPI"]
    C <-->|"WebRTC"| L["LiveKit Cloud"]
    L <--> G["Agent worker"]
    G <--> V["Gnani speech, LiveKit Inference LLM"]
    A --> D[("Postgres")]
    G --> D
    A -.->|"after the interview"| E["Evaluation"]
```

The agent worker runs the live conversation and records every turn. The API creates plans, invites and rooms, and evaluates finished interviews in the background. Details, sequence diagrams and data model: [ARCHITECTURE.md](ARCHITECTURE.md).

## Technology stack

| Layer | Technology |
| --- | --- |
| **Frontend** | Next.js 15 (App Router), React 19, TypeScript, Tailwind CSS, `livekit-client`, Mermaid (architecture page) |
| **Backend** | Python 3.11, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2 (async), Alembic |
| **Voice** | LiveKit Cloud and LiveKit Agents, Silero VAD, LiveKit turn detection, Gnani Prisma (STT) and Timbre (TTS) |
| **AI / LLM** | Live and planning model through LiveKit Inference (`LIVE_MODEL`, baseline `google/gemma-4-31b-it`); evaluator on Groq (`EVAL_MODEL`, default `openai/gpt-oss-120b`) |
| **Database** | PostgreSQL on Supabase, psycopg 3 |
| **Deployment** | Vercel (web), Render (API), LiveKit Cloud (agent, Docker image), Supabase (database) |

## Project structure

```text
.
├── agent/        Voice agent: worker entrypoint, Director, voice pipeline, session recovery
├── api/          FastAPI app: routes, auth, LiveKit dispatch, Analyst and Evaluator consumers, job queue
├── core/         Shared: schema, store (transactions), plan contract, prompts, scoring, settings
├── migrations/   Alembic revisions
├── web/          Next.js app: recruiter console, candidate lobby and room, /architecture
├── tests/        Unit and in-process tests, plus a local voice harness
├── Dockerfile    Agent worker image (agent/ and core/ only)
├── render.yaml   Render blueprint for the API
├── ARCHITECTURE.md
└── FINAL_ARCHITECTURE.md   Original build brief
```

## Getting started

**Prerequisites:** Python 3.11, Node.js 22 with npm, a PostgreSQL database (Supabase pooler URL), a LiveKit Cloud project, a Gnani API key, a Groq API key.

**1. Backend**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
Copy-Item .env.example .env        # then fill in values; never commit .env
.\.venv\Scripts\python.exe -m livekit.agents download-files
```

On Linux or macOS use `.venv/bin/python` and `cp .env.example .env`.

**2. Database** (review first with `--sql`, then apply with a session or direct connection)

```powershell
.\.venv\Scripts\python.exe -m alembic -c migrations/alembic.ini upgrade head --sql
.\.venv\Scripts\python.exe -m alembic -c migrations/alembic.ini upgrade head
```

**3. Run**

```powershell
.\.venv\Scripts\python.exe -m api.main          # API on :8000 (Windows-safe entry)
.\.venv\Scripts\python.exe -m agent.worker dev  # voice agent
cd web; npm install; npm run dev               # web on :3000
```

On Linux the API can also be started with `uvicorn api.main:app --host 0.0.0.0 --port 8000`.

**4. Configure the web app.** Copy `web/.env.example` to `web/.env.local`. It holds only `NEXT_PUBLIC_API_URL`.

**Environment.** [`.env.example`](.env.example) lists every variable with comments (LiveKit, models, Gnani, `RECRUITER_TOKEN`, `WEB_ORIGIN`, `GROQ_API_KEY`). `RECRUITER_TOKEN` is the sign-in secret for the recruiter console.

**Tests** (no provider calls; SQLite unless `TEST_DATABASE_URL` is set)

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_director tests.test_store tests.test_recovery tests.test_scoring tests.test_analyst tests.test_evaluator tests.test_api
cd web; npm test; npm run typecheck
```

## Deployment

| Service | Host | Configuration |
| --- | --- | --- |
| Web | Vercel, root directory `web` | `NEXT_PUBLIC_API_URL` |
| API and background consumers | Render, always-on web service | [`render.yaml`](render.yaml), health check `/healthz` |
| Agent worker | LiveKit Cloud | [`Dockerfile`](Dockerfile), `python -m agent.worker start` |
| Database | Supabase Postgres | Alembic migrations, applied manually |

Set `WEB_ORIGIN` on the API to the exact web origin (no trailing slash), and use the same `AGENT_NAME` for the API and the agent. The API process also runs the Analyst and Evaluator, so it must not sleep. The repository documents no public URLs. See [ARCHITECTURE.md](ARCHITECTURE.md#11-deployment-architecture) for the full arrangement and migration workflow.

## Security and privacy

- **Consent first.** The candidate sees the disclosure and agrees before any room, token or microphone prompt. Consent time and version are stored.
- **No audio stored by this application.** The agent runs with recording off. Transcripts are stored in PostgreSQL until a recruiter deletes the interview.
- **Named processors.** The disclosure tells candidates that LiveKit, Gnani, Groq and Supabase process their data. Each provider's own retention terms apply.
- **Invites.** Random 256-bit secrets, stored only as hashes, carried in the URL fragment, expiring after 7 days. Candidate room tokens last 15 minutes, cover one room, and can publish a microphone only.
- **Recruiter access.** A single shared bearer secret. There are no per-user accounts yet.
- **Humans decide.** The report has no recommendation field. Only a recruiter can record advance or reject.

## Documentation and contributing

- [ARCHITECTURE.md](ARCHITECTURE.md): components, lifecycle, voice pipeline, Director, LLM roles, evaluation, persistence, security, deployment, trade-offs and current limitations.
- [FINAL_ARCHITECTURE.md](FINAL_ARCHITECTURE.md): the original build brief. Where it differs, ARCHITECTURE.md reflects the code.
- The public `/architecture` page in the web app presents the same system visually.

To contribute, keep changes small and tested, run the commands above before opening a pull request, and never commit `.env` or any credentials. No license file is included in the repository.
