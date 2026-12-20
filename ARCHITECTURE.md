# Parakh AI: Architecture

Technical reference for how Parakh AI is built. For a product overview and setup, see the [README](README.md). [FINAL_ARCHITECTURE.md](FINAL_ARCHITECTURE.md) is the original build brief; where it differs from this document, **this document describes the implementation** (for example, evaluation is single-pass, see [section 8](#8-evaluation-and-scoring)).

**Contents**
[1 Overview](#1-system-overview) · [2 System](#2-high-level-system-architecture) · [3 Lifecycle](#3-candidate-interview-lifecycle) · [4 Voice pipeline](#4-real-time-voice-pipeline) · [5 Director](#5-interview-director) · [6 LLM roles](#6-llm-architecture) · [7 Analyst](#7-analyst-and-evidence-extraction) · [8 Evaluation](#8-evaluation-and-scoring) · [9 Persistence](#9-backend-and-persistence) · [10 Security](#10-security-and-privacy) · [11 Deployment](#11-deployment-architecture) · [12 Decisions](#12-engineering-decisions-and-trade-offs) · [13 Limitations](#13-current-limitations)

---

## 1. System overview

Parakh AI conducts a spoken technical screen with a candidate, then produces an evidence-linked evaluation for a recruiter. A recruiter defines a role, a job description and 3–6 criteria. The system plans the interview, issues an invite link, runs a live voice interview with an AI interviewer, and afterwards scores the transcript against the plan. A person makes every decision.

<p align="center">
  <img src="architecture.png" alt="Parakh AI system architecture diagram" width="100%">
</p>

> **Reading the diagram.** `architecture.png` is the design-time overview. Two details differ from the current code: the evaluation box shows the original two independent passes (the implementation runs **one** pass, see [section 8](#8-evaluation-and-scoring)), and the Analyst is drawn inside the agent worker, whereas it runs in the **API process** ([section 7](#7-analyst-and-evidence-extraction)). The Mermaid diagrams below reflect the current implementation.

| Component | Responsibility | Where |
| --- | --- | --- |
| **Web app** | Recruiter console, candidate lobby and live room, public architecture page | `web/` (Next.js) |
| **API** | Recruiter auth, planning, invites, consent, room/dispatch/token, reports, decisions, plus the Analyst and Evaluator background consumers | `api/` (FastAPI) |
| **Agent worker** | One `AgentSession` per interview: speech in, Director-controlled replies out, persistence of every turn | `agent/` (LiveKit Agents) |
| **Core** | Schema, transactions, plan contract, prompts, scoring. Shared by API and agent | `core/` |
| **Database** | Plans, sessions, append-only events, ledger, jobs, evaluations | Supabase PostgreSQL (schema `parakh`) |

---

## 2. High-level system architecture

```mermaid
flowchart LR
    subgraph Clients
        R["Recruiter browser"]
        C["Candidate browser"]
    end
    subgraph Web["Next.js frontend"]
        UI["Recruiter console and candidate lobby"]
    end
    subgraph API["FastAPI service"]
        RT["REST routes /v1"]
        AN["Analyst consumer"]
        EV["Evaluator consumer"]
    end
    subgraph Voice["Real-time voice"]
        LK["LiveKit Cloud room"]
        AG["Agent worker"]
    end
    subgraph Providers["Model providers"]
        GN["Gnani Prisma STT and Timbre TTS"]
        LI["LiveKit Inference live model"]
        GQ["Groq evaluator model"]
    end
    DB[("Supabase PostgreSQL")]

    R --> UI
    C --> UI
    UI -->|"HTTPS, bearer token"| RT
    C <-->|"WebRTC audio"| LK
    LK <-->|"audio"| AG
    RT -->|"room, dispatch, token"| LK
    RT -->|"planning"| LI
    AG <-->|"speech"| GN
    AG -->|"interviewer"| LI
    AG <-->|"events, state"| DB
    RT <--> DB
    AN <--> DB
    EV <--> DB
    AN --> LI
    EV -->|"after completion"| GQ
```

**Communication paths**

| Path | Protocol | Notes |
| --- | --- | --- |
| Browser → API | HTTPS JSON, `Authorization: Bearer` | Recruiter token or candidate invite secret. CORS allows exactly one origin (`WEB_ORIGIN`). |
| Candidate ↔ LiveKit | WebRTC | Token is room-bound and microphone-only. Audio never passes through the API. |
| LiveKit → agent | Named agent dispatch | Dispatch metadata carries the session ID only. |
| Agent → Gnani | WebSocket | STT stream for the session; one TTS socket per synthesized sentence. |
| Agent / API → Postgres | SQLAlchemy async + psycopg 3 | Both write directly. Ownership fencing keeps the agent the only writer of interview state. |
| API consumers → models | HTTPS | Analyst through LiveKit Inference; Evaluator to Groq's OpenAI-compatible endpoint. |

---

## 3. Candidate interview lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor Rec as Recruiter
    actor Cand as Candidate
    participant Web as Next.js
    participant API as FastAPI
    participant LK as LiveKit
    participant Ag as Agent worker
    participant DB as PostgreSQL

    Rec->>Web: role, JD, criteria, duration
    Web->>API: POST /v1/interviews
    API->>DB: validated immutable plan
    Rec->>Web: create invite
    Web->>API: POST /v1/interviews/{id}/invites
    API->>DB: session with hashed secret, 7 day expiry
    API-->>Rec: invite link, secret in URL fragment

    Cand->>Web: open link, read disclosure
    Note over Cand,Web: No microphone, room or token exists yet
    Cand->>Web: agree
    Web->>API: POST /v1/candidate/join (consent, version)
    API->>DB: persist consent and policy version
    API->>LK: create room, dispatch agent if none
    API-->>Web: 15 minute microphone-only token
    Web->>Web: request microphone
    Web->>LK: connect

    LK->>Ag: dispatch (session ID)
    Ag->>DB: claim ownership, start clock, persist deadline
    loop each turn
        Cand-->>Ag: speech
        Ag->>DB: answer event (+ analyze job)
        Ag->>DB: planned reply, then speak, then playout
    end

    Ag->>DB: complete session (+ evaluate job), same transaction
    Note over Cand,API: or POST /v1/candidate/end, which completes an active session itself
    API->>DB: Analyst and Evaluator consume jobs
    Rec->>Web: open report
    Web->>API: GET /v1/sessions/{id}
    Rec->>Web: advance or reject
    Web->>API: PUT /v1/sessions/{id}/decision
```

**Before consent** the candidate can only read the public role, duration and disclosure (`GET /v1/candidate`). **After consent**, in this order: consent and policy version are committed, the room and agent dispatch are created, a token is issued, and only then does the browser ask for microphone permission. Declining creates nothing. If microphone permission is denied, consent stays saved and the candidate can retry. The same call is idempotent.

**Completion paths.** The agent completes the session when the Director ends it (completed, time exhausted, deadline, withdrawn, stop). `POST /v1/candidate/end` also completes an *active* session directly and enqueues the evaluation in the same transaction, so ending does not depend on the agent still being connected. A later agent finish is rejected harmlessly.

---

## 4. Real-time voice pipeline

```mermaid
flowchart LR
    MIC["Candidate audio"] --> VAD["Silero VAD"]
    MIC --> STT["Gnani Prisma STT"]
    VAD --> TD["Turn detection and endpointing"]
    STT --> TD
    TD -->|"committed turn"| RUN["InterviewRun"]
    RUN -->|"persist answer"| DBW[("PostgreSQL")]
    RUN --> LLM["Interviewer LLM"]
    LLM -->|"action + utterance"| DIR["Director validation"]
    DIR -->|"persist planned reply"| DBW
    DIR --> SPLIT["Sentence splitter"]
    SPLIT --> TTS["Gnani Timbre TTS, one socket per sentence"]
    TTS --> PLAY["Audio playback to candidate"]
    PLAY -.->|"barge-in"| TD
```

| Stage | Implementation |
| --- | --- |
| **STT** | Gnani Prisma (`GNANI_STT_MODEL`, `en-IN`), streaming, server-side VAD `min_silence_ms=700`, threshold 0.6. Keyterms from criterion names and `listen_for` concepts (up to 200). Prisma emits final segments only. |
| **Turn detection** | Silero VAD plus LiveKit's cloud turn detector, with an endpointing minimum delay of 1.0 s so a thinking pause stays one answer. Preemptive generation is off. |
| **Reply path** | The SDK's automatic reply is suppressed (`StopResponse`). `InterviewRun.on_answer` is the only path: persist the answer, check the stop flag, build the interviewer input, call the model (8 s timeout), let the Director validate, persist the planned reply, then speak. |
| **Interviewer LLM** | Called directly through LiveKit Inference (`LIVE_MODEL`), full completion collected before parsing, because the output must be validated before any word is spoken. |
| **TTS** | Gnani Timbre over WebSocket. `StreamAdapter` splits the reply into sentences and synthesizes them one at a time, in order. Each sentence is one WebSocket request. |
| **Playout record** | After speech ends, a `playout` event stores the text actually spoken and whether it was delivered, interrupted or unknown. |

**Interruption.** Barge-in uses the SDK's interruption handling: playout pauses at once when the candidate speaks, and is cancelled if a final transcript confirms a real interruption. A cough can resume the sentence (`resume_false_interruption`, 2 s). Cancelling a Timbre request closes its socket. What is persisted is the *spoken* text, truncated at the interruption point, so the transcript reflects what the candidate heard.

**Silence.** After a delivered question, 5 s of silence triggers a spoken offer to repeat; a second period of silence repeats the question itself. That is at most 2 reminders, only while more than 40 s remain, with a 3 s grace after speech so a late transcript is not talked over. Reminders never spend a probe. The reminder stage is not persisted (see [limitations](#13-current-limitations)).

**Known costs.** Provider latency (STT finalization, TTS first audio) and local orchestration (database writes before speech, per-sentence connection setup) both contribute to the gap between the candidate finishing and the first reply audio. Timing is logged as durations only (`llm_request`, `tts_sentence`, `db_write`, `db_get_session`). No transcript text is logged. The TLS context for Timbre sockets is built once at worker prewarm and reused, to avoid blocking the event loop.

---

## 5. Interview Director

The Director (`agent/director.py`) is a **pure Python state machine**. It calls no model, LiveKit, HTTP or database and never reads the clock: callers pass `now`. The LLM only *proposes* an action and a short utterance; the Director decides what is actually said and done.

```mermaid
flowchart TD
    T["Committed candidate turn"] --> PH{"Phase"}
    PH -->|"greeting"| G["Start first criterion"]
    PH -->|"questions"| Q["Interviewer proposes action and utterance"]
    PH -->|"candidate_qa"| QA["answer_role or close"]
    Q --> V{"Allowed now?"}
    V -->|"probe: cap 1, enough criterion time left"| P["Probe"]
    V -->|"advance"| A["Exact next core question from the plan"]
    V -->|"clarify or redirect"| CL["Repeat or steer back, no probe spent"]
    V -->|"invalid, refused or timed out"| F["Scripted fallback from the plan"]
    A --> L{"Time or criteria left?"}
    L -->|"no"| CLOSE["Closing"]
    L -->|"yes"| NEXT["Next criterion"]
    CLOSE --> END["Ended"]
    TICK["Deadline timer, independent of turns"] -->|"deadline"| END
```

| Concern | Rule |
| --- | --- |
| **Phases** | `greeting` → `questions` → `candidate_qa` (optional) → `closing` → `ended` |
| **Allowed actions** | `probe`, `advance`, `clarify`, `redirect`, `answer_role`, `close`. The allowed set is recomputed from state and time on every turn. |
| **Time budget** | One absolute deadline, written once at start and never reset on reconnect. 30 s are reserved for closing; the rest is divided across the remaining criteria. |
| **Probing** | At most one probe per criterion, and only if at least 30 s of that criterion's allocation remain. |
| **Candidate questions** | Offered only if 60 s remain beyond the closing reserve. Role questions are answered only from approved JD facts, otherwise "the recruiting team will follow up". |
| **Utterance checks** | At most 60 words, no markdown, validated before speech. On `advance` the Director inserts the exact next core question. |
| **Termination** | `completed`, `time_exhausted`, `deadline` (speech cancelled even in silence), `withdrawn`, `stopped`. |
| **Fallback** | Malformed output, refusal or an 8 s model timeout is replaced by scripted text from the plan, so the interview always progresses. |

---

## 6. LLM architecture

Three separate model roles with different inputs, latency needs and failure behaviour.

```mermaid
flowchart LR
    subgraph Live["Synchronous: voice path"]
        INT["Interviewer"]
    end
    subgraph Async["Asynchronous: API process"]
        ANL["Analyst"]
        EVA["Evaluator"]
    end
    DIR["Director"] -->|"allowed actions, current question, last 6 turns"| INT
    INT -->|"action + utterance"| DIR
    TURN["Committed answer"] -->|"analyze job"| ANL
    ANL -->|"verified evidence"| LED[("Evidence ledger")]
    DONE["Completed session"] -->|"evaluate job"| EVA
    EVA -->|"verified report"| REP[("Evaluations")]
    LED -.->|"not read by Director"| DIR
    LED -.->|"not sent to Evaluator"| EVA
```

| Role | Runs | Model and provider (configuration) | Input | Output |
| --- | --- | --- | --- | --- |
| **Planner** | At interview creation, in the API | `LIVE_MODEL` through LiveKit Inference | Role, JD (as data), criteria, duration | Validated immutable plan |
| **Interviewer** | During the call, per turn | `LIVE_MODEL` through LiveKit Inference. `.env.example` baseline: `google/gemma-4-31b-it` | Role facts, current question, `listen_for`, last 6 turns, allowed actions, time and probes left. **Never scoring anchors.** | One action and one short utterance |
| **Analyst** | After each committed answer, async | `ANALYST_MODEL`, defaulting to `LIVE_MODEL`, through LiveKit Inference | Question, answer, criteria (id, name, concepts) | Evidence per criterion |
| **Evaluator** | After completion, async | `EVAL_MODEL` on Groq's OpenAI-compatible API. Default `openai/gpt-oss-120b` | Frozen transcript and rubric only | Structured scores with quotes |

The deployed values come from environment variables; the table shows code defaults and `.env.example`/`render.yaml`, not a guarantee about any specific deployment. Voice never waits for the Analyst or Evaluator. The Analyst's ledger is persisted but is **not** currently read by the Director or the Evaluator.

---

## 7. Analyst and evidence extraction

`api/analyst.py` consumes `analyze` jobs inside the API process.

1. A committed answer inserts an `analyze:{event_id}` job in the same transaction as the answer.
2. The consumer claims a due job, builds a request (criteria carry only id, name and concepts; anchors are never sent) and calls the model under a requests-and-tokens-per-minute budget (`ANALYST_RPM`, `ANALYST_TPM`, defaults 20 and 20,000) with a shared back-off after a 429.
3. The model classifies the turn (`answer`, `adjacent_answer`, `clarification`, `role_question`, `off_topic`, `injection_attempt`) and, for answers, returns per-criterion quotes, a coverage fraction and missing concepts.
4. Python validates the output: criterion IDs must exist in the plan, every quote must be an **exact substring** of the candidate's answer (stored with offsets), and coverage without a verified quote is set to 0.
5. Rows go to `ledger_entries`, unique on (event, criterion). A repeated job makes no second model call and no duplicate rows.

**Limitations.** The ledger is written and queryable, but the Director does not use it: `director.record_analysis` exists and is unit-tested, but the agent never calls it, so coverage does not currently influence probing or advancement. The Evaluator also ignores the ledger by design.

---

## 8. Evaluation and scoring

> **Current implementation: single pass.** One model call per evaluation. The original design used two independent passes with reconciliation. That was simplified for the MVP after rate-limit and structured-output failures. The result is therefore **not** independently cross-checked; the Python verification below is the safeguard. The two-pass functions remain in `core/scoring.py` but are unused.

```mermaid
flowchart TD
    J["evaluate job claimed"] --> E{"Evaluation exists?"}
    E -->|"yes"| SK["Finish job, no model call"]
    E -->|"no"| S{"Session completed?"}
    S -->|"no"| FL["Fail job: not_completed"]
    S -->|"yes"| FR["Freeze transcript: committed answers and spoken replies"]
    FR --> N{"Any candidate answers?"}
    N -->|"no"| EMP["All criteria unassessed, no model call"]
    N -->|"yes"| M["One Groq call: transcript + rubric, strict JSON schema"]
    M --> P["Parse: root object, every criterion exactly once"]
    P --> VV["Verify each scored criterion in Python"]
    VV --> R["Report: assessed, unresolved, unassessed"]
    R --> AG["Score and coverage over assessed criteria only"]
    EMP --> SV[("Save one evaluation row")]
    AG --> SV
```

**Model call.** Strict JSON Schema output, temperature 0.2, `reasoning_effort=low`. The request contains the rubric (criterion id, name, five behavioural anchors) and the transcript as JSON lines, each with an event ID. No ledger, job description, decision or candidate identity is sent. The prompt requires a root object, `{"criteria": [...]}`, and a bare array is rejected by the parser.

**Verification per criterion** (`core/scoring.verify_pass`). A score is kept only if all hold:

| Check | Rule |
| --- | --- |
| Evidence exists | At least one quote |
| Exact quote | Each quote (15–500 characters) is found verbatim in the cited turn |
| Speaker | The cited turn is a **candidate** turn, never the interviewer |
| Claim type | `demonstrated`. Hypothetical, negated, other-person and retracted claims void the score |
| Anchor | The model's anchor equals its score |

An invalid quote voids that criterion's score entirely; there is no partial credit. A cue word near a quote (`not`, `would`, `if we`…) adds a non-blocking `context_cue` flag for the reviewer.

**Outcome per criterion**

| Status | Meaning |
| --- | --- |
| `assessed` | Score survived verification |
| `unassessed` | The model returned null: not enough demonstrated evidence |
| `unresolved` | The model scored but verification rejected it: needs human review |

`coverage = assessed / total criteria`. `score = 100 · Σ scores / (5 · assessed)` over assessed criteria only, equal weights, and null when nothing is assessed. Unscored criteria are **never counted as zero**. Reports are marked `advisory` and `partial` when coverage is below 1.

**Reliability.** A job has at most 3 attempts. 429 responses wait for the provider's `Retry-After` or token-reset headers (the longest wins, with jitter that never shortens it; 65 s when no timing is given). `json_validate_failed` is retried as a fresh call; any other 400 fails immediately. A failed job can be returned to the queue with `python -m api.requeue <session_id> [--apply]` (dry run by default; only for a failed job without an evaluation). Failed calls log the provider's error code and a truncated message, never transcript text.

**Why a person decides.** The output is evidence for review: scores link to exact quotes with surrounding context. There is no recommendation field. `decision` (`advance` or `reject`) is written only by `PUT /v1/sessions/{id}/decision`, only by an authenticated recruiter, and only for a completed session.

---

## 9. Backend and persistence

**API responsibilities.** Recruiter auth, interview planning, invites, candidate details/join/end, report and decision endpoints, interview deletion, health checks (`/healthz` liveness, `/readyz` runs `SELECT 1`, neither exposes details), and the two consumers started in the FastAPI lifespan.

```mermaid
erDiagram
    interviews ||--o{ sessions : has
    sessions ||--o{ events : appends
    sessions ||--o{ ledger_entries : records
    events ||--o{ ledger_entries : "evidence for"
    sessions ||--o{ jobs : queues
    sessions ||--o| evaluations : "scored once"

    interviews {
        uuid id PK
        text role
        jsonb plan_json "immutable"
        text live_model
    }
    sessions {
        uuid id PK
        text invite_hash UK
        text status "invited, active, completed"
        timestamptz consent_at
        text policy_version
        jsonb snapshot "Director state"
        int version
        text owner
        int epoch
        timestamptz deadline_at
        text end_reason
        text decision "advance or reject"
    }
    events {
        uuid id PK
        int seq "unique per session"
        text event_key "unique per session"
        text kind "answer, reply_planned, playout, ..."
        text text
    }
    ledger_entries {
        text criterion_id
        jsonb evidence_json
        float coverage
    }
    jobs {
        text kind "analyze or evaluate"
        text dedupe_key UK
        text state "pending, claimed, done, failed"
        int attempts
    }
    evaluations {
        uuid session_id UK
        text transcript_hash
        jsonb verified_report
        float score
        float coverage
    }
```

**Event persistence.** Everything that happens in an interview is an event: `ownership`, `session_started`, `answer`, `reply_planned`, `playout`, `session_ended`. The Director `snapshot` on the session row can be rebuilt from the events if it is unusable.

**Write rule.** Each agent write is one transaction: lock the session row, check the writer is `sessions.owner` and the expected `version`, check status, allocate `seq`, append the event with a stable `event_key`, update the snapshot, bump `version`. A replay of the same key and content returns the existing result; the same key with different content is rejected.

**Ownership and recovery.** A starting agent sets `owner` and increments `epoch` atomically, then restores state. A superseded agent's next write fails the owner check and it stops speaking. API-side session writes (consent, stop, decision) never touch `version` or `snapshot`, so they cannot make a running agent fail its next write.

**Database guards.** `interviews` rows cannot be updated. `events` rows cannot be updated, and can be deleted only inside the interview-deletion transaction: it sets a transaction-local setting naming one interview, and the trigger permits deletes only for events of that interview's sessions (migration `0002`). Deleting an interview locks the interview row and its sessions first, refuses if any session is active, deletes all dependent rows in one transaction and rolls back on any failure.

**Job lifecycle.**

```mermaid
stateDiagram-v2
    [*] --> pending: enqueued in the same transaction as its trigger
    pending --> claimed: claim (token + lease, SKIP LOCKED)
    claimed --> done: finished by the token holder
    claimed --> pending: transient error, retry later
    claimed --> failed: attempts used up or permanent error
    claimed --> pending: lease expired, reclaimed
    failed --> pending: manual requeue (guarded)
    done --> [*]
```

A claim is its own short transaction; model calls run with no transaction open. Only the holder of the matching token can finish a job. Expired leases (120 s Analyst, 300 s Evaluator) are reclaimed; a job out of attempts is marked failed. Enqueue is atomic with the event that causes it (answer → `analyze`, session end → `evaluate`), and `dedupe_key` is unique, so retries never create a second job. `evaluations.session_id` is unique, so a repeated evaluation cannot create a second report.

---

## 10. Security and privacy

| Area | Implementation |
| --- | --- |
| **Recruiter auth** | One shared high-entropy bearer secret (`RECRUITER_TOKEN`), compared in constant time. The browser keeps it in `sessionStorage`. There are no per-user accounts. |
| **Invite secrets** | 256 random bits, URL-safe. Only the SHA-256 hash is stored. The secret sits in the URL **fragment** (not sent to servers in the request line) and is sent as an `Authorization` header. Unknown secrets all return the same 401. Invites expire after 7 days. |
| **Consent** | `POST /v1/candidate/join` requires `consent: true` and the current `CONSENT_VERSION`. Consent time and version are persisted before any room, dispatch or token exists. The browser asks for the microphone only after the join call succeeds. |
| **LiveKit token** | 15-minute expiry, one room, identity derived from the session, can publish **microphone only**. The deterministic room closes after 300 s empty. |
| **API surface** | CORS allows only `WEB_ORIGIN` (methods GET, POST, PUT, DELETE). Health endpoints return no internals. Provider and model errors are stored as short codes, not provider text. Logs carry durations, counts and states, not transcript content. Next.js sets security headers including a `Permissions-Policy` that limits the microphone to the app itself. |
| **Database** | Private `parakh` schema; the migration revokes Supabase's `anon` and `authenticated` roles. Secrets are never in the frontend: the web app reads only `NEXT_PUBLIC_API_URL`. |

**Audio and transcript retention.** The agent runs with `record=False`. This application stores **no audio**. Final transcripts of answers and the agent's spoken replies are stored in PostgreSQL and kept until a recruiter deletes the interview (hard delete). There is no automatic expiry and no candidate self-service deletion.

**Data flow to external providers** (as stated in the disclosure shown to candidates):

| Provider | Receives | Purpose |
| --- | --- | --- |
| LiveKit | Real-time audio, interviewer prompts and answers (LiveKit Inference) | Transport and live/analysis model access |
| Gnani | Speech audio and reply text | Speech-to-text, text-to-speech |
| Groq | Transcript and rubric, after completion | Evaluation |
| Supabase | Stored plans, transcripts, evidence, reports | Database |

This describes the code and the disclosure text. It is not a legal or compliance assessment, and provider-side retention follows each provider's own terms.

---

## 11. Deployment architecture

```mermaid
flowchart LR
    subgraph Browser
        B["Recruiter / candidate"]
    end
    subgraph Vercel
        W["Next.js app, root dir web"]
    end
    subgraph Render["Render web service, always-on"]
        API["uvicorn api.main:app"]
        CON["Analyst + Evaluator consumers, same process"]
    end
    subgraph LiveKitCloud["LiveKit Cloud"]
        RM["Rooms and dispatch"]
        AGW["Agent worker, Docker image"]
        INF["LiveKit Inference"]
    end
    SB[("Supabase Postgres, pooler")]
    GNA["Gnani"]
    GRQ["Groq"]

    B --> W
    W -->|"HTTPS"| API
    B <-->|"WebRTC"| RM
    API --> RM
    API --> SB
    CON --> SB
    CON --> INF
    CON --> GRQ
    RM <--> AGW
    AGW --> SB
    AGW --> GNA
    AGW --> INF
```

| Service | Host | Deployed from | Start |
| --- | --- | --- | --- |
| Web | Vercel, project root `web` | `web/` | Next.js build |
| API + consumers | Render, `starter` (always-on) plan | [`render.yaml`](render.yaml) | `uvicorn api.main:app --host 0.0.0.0 --port $PORT`, health check `/healthz`, auto-deploy off |
| Agent | LiveKit Cloud | [`Dockerfile`](Dockerfile) (only `agent/` and `core/`, non-root) | `python -m agent.worker start` |
| Database | Supabase Postgres | `migrations/` | Alembic |

The API process must stay running because the Analyst and Evaluator live in it; a sleeping instance stops analysis and evaluation. Both Python services use the Supabase **transaction pooler** URL (`DATABASE_URL`, `postgresql+psycopg://`); the pooler is IPv4-capable, the direct host is IPv6-only. The API and agent must share the same `AGENT_NAME`.

**Environment** (names only, see [`.env.example`](.env.example) and [`web/.env.example`](web/.env.example))

| Group | Variables |
| --- | --- |
| API and agent | `DATABASE_URL`, `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVE_MODEL`, `AGENT_NAME` |
| API only | `WEB_ORIGIN`, `RECRUITER_TOKEN`, `CONSENT_VERSION`, `GROQ_API_KEY`, `EVAL_MODEL`, `ANALYST_MODEL`, `ANALYST_RPM`, `ANALYST_TPM` |
| Agent only | `GNANI_API_KEY`, `GNANI_STT_MODEL`, `GNANI_TTS_MODEL`, `GNANI_VOICE` |
| Web only | `NEXT_PUBLIC_API_URL` (public value) |

**Migrations** are applied manually, never at deploy time: review with `python -m alembic -c migrations/alembic.ini upgrade head --sql`, then run without `--sql` using a session or direct connection (not the transaction pooler). Revisions: `0001` initial schema and triggers, `0002` scoped event deletion. Platform-side steps, including `lk agent` flags, are not scripted in the repository.

---

## 12. Engineering decisions and trade-offs

| Decision | Why | Trade-off |
| --- | --- | --- |
| **Cascaded pipeline** (STT → LLM → TTS) instead of one speech-to-speech model | Every turn becomes inspectable text: it can be validated, persisted, replayed and evaluated with exact quotes. Providers are swappable per stage. | Higher latency than end-to-end audio models and more moving parts. |
| **Deterministic Director** | Time, question order, probe limits and termination must be exact and testable. A model can vary or drift; Python cannot. Pure functions are unit-tested with no mocks. | The LLM has less freedom. Conversation quality depends on the validated action set and fallbacks. |
| **Separate Interviewer and Analyst** | The voice path needs low latency and must never wait. Evidence extraction is slower and can be retried. Splitting them means an analysis failure never interrupts a candidate. | Analysis results are not yet used live (see limitations). |
| **Post-interview evaluation** | Scoring needs the full transcript and should not share a latency budget with a live conversation. A frozen, hashed transcript makes the result reproducible. | The recruiter waits for the report. Evaluation depends on a rate-limited provider. |
| **Evidence-first scoring** | A score without a verbatim candidate quote is discarded. This turns model output into checkable claims and keeps unsupported scores out of the report. | Some real strengths are left `unresolved` rather than guessed. Single pass means no second opinion. |
| **Append-only event history** | Recovery, audit and rebuild come from one ordered log. Triggers enforce it in the database, with one narrowly scoped deletion path. | More writes on the critical path; storage grows until an interview is deleted. |
| **Human-in-the-loop decisions** | The system produces advisory evidence only. The decision field is writable only by a recruiter. | Recruiters still do the final review. |
| **One process for API and consumers** | One service to deploy, restart-safe through Postgres jobs. | The API instance must stay awake, and heavy analysis competes with API requests for the same process. |

---

## 13. Current limitations

| Status | Item |
| --- | --- |
| **Not wired** | The Analyst's coverage does not feed the Director. `record_analysis` is implemented and tested but not called by the agent. |
| **Reduced** | Evaluation is single-pass with no independent cross-check. Quality of the evaluator's scores has not been measured against human reviewers. |
| **Provider limits** | Gnani allows about 20 concurrent WebSocket connections per account and each interview uses 2, so roughly 10 concurrent interviews. Groq's evaluator model has tight per-minute token limits (8,000 tokens per minute was observed), which is why a failed evaluation may need a retry or requeue. |
| **Not implemented** | No deadline sweeper in the API for sessions whose agent never ran (the original brief described one). Candidate End and the agent's own clock are the completion paths. |
| **Not implemented** | The silence-reminder stage is not persisted. After an agent restart the reminder count restarts. |
| **Not implemented** | No automatic transcript expiry, no candidate self-service deletion, no per-recruiter accounts or roles. |
| **Scope** | English (`en-IN` speech) only. Equal criterion weights. One invite per candidate. |
| **Observability** | Structured log lines with durations and counts. No metrics backend, tracing or alerting is configured in the repository. |
| **Test coverage** | Unit and in-process tests cover the store, Director, recovery, scoring, evaluator, API and parts of the frontend using fakes and SQLite. PostgreSQL-only tests (row locks, trigger scope) are skipped unless `TEST_DATABASE_URL` is set, and whether they have been run against a real database is unconfirmed. Voice behaviour has been checked by manual end-to-end runs, not automated ones. No load or concurrency benchmark exists. |
| **Documentation** | `architecture.png` and parts of `FINAL_ARCHITECTURE.md` show the earlier two-pass design. |
