// Mermaid sources for /architecture. Each one was written against the implementation, not the aspiration:
// the Analyst and Director are deliberately drawn without a feedback edge because none is wired yet.

export const SYSTEM = `flowchart TB
  CAN(["Candidate browser<br/>Next.js on Vercel"])
  REC(["Recruiter browser<br/>Next.js on Vercel"])
  subgraph R["API on Render"]
    API["FastAPI<br/>auth, plans, invites,<br/>consent, reports, decisions"]
    AN["Analyst consumer"]
    EV["Evaluator consumer"]
  end
  subgraph L["LiveKit Cloud"]
    RM["Room<br/>WebRTC audio"]
    AG["Voice agent worker<br/>Director + interviewer"]
    RM <--> AG
  end
  CAN -->|"HTTPS, invite secret"| API
  REC -->|"HTTPS, recruiter token"| API
  CAN <-->|"audio"| RM
  API -->|"room, dispatch, token"| RM
  AG --> STT["Gnani Prisma STT"]
  AG --> LLM["Live model<br/>LiveKit Inference"]
  AG --> TTS["Gnani Timbre TTS"]
  AN --> LLM
  EV --> GQ["Groq<br/>evaluator model"]
  API --> DB
  AG --> DB
  AN --> DB
  EV --> DB[("Supabase Postgres<br/>private schema")]
  classDef core fill:#eff4ff,stroke:#155eff,color:#0b1220;
  classDef data fill:#ffffff,stroke:#004eeb,color:#0b1220,stroke-width:2px;
  class API,AG,AN,EV core;
  class DB data;`;

export const LIFECYCLE = `flowchart TB
  A["Recruiter creates interview plan"] --> B["Invite link, secret shown once"]
  B --> C["Candidate opens lobby and reads the disclosure"]
  C --> D{"Explicit consent?"}
  D -- "no" --> X(["Nothing starts:<br/>no mic, token or dispatch"])
  D -- "yes" --> E["Join: consent saved, agent dispatched, token issued"]
  E --> F["Microphone permission, then LiveKit connect"]
  F --> G["Live interview under the Director"]
  G --> H["Session completed, transcript frozen"]
  G -. "each answer" .-> K["Analyst writes evidence ledger"]
  H --> I["Evaluation: two verified passes"]
  I --> J(["Recruiter reviews evidence and decides"])
  classDef human fill:#eff4ff,stroke:#155eff,color:#0b1220,stroke-width:2px;
  class J human;`;

export const VOICE = `sequenceDiagram
  autonumber
  participant C as Candidate
  participant LK as LiveKit
  participant A as Agent
  participant S as STT
  participant D as Postgres
  participant M as Live model
  participant T as TTS
  C->>LK: speech
  LK->>A: audio
  A->>S: stream audio
  S-->>A: final transcript
  A->>A: VAD, end of turn
  A->>D: commit answer, enqueue analysis
  A->>M: allowed actions, recent context
  M-->>A: action and short utterance
  A->>A: Director validates or falls back
  A->>D: persist planned reply
  loop each sentence
    A->>T: synthesize
    T-->>A: audio
    A-->>LK: interruptible playout
  end
  LK-->>C: interviewer voice
  A->>D: record what was heard`;

export const DIRECTOR = `flowchart TB
  G["Greeting: asks if the candidate is ready"] --> ASK
  subgraph Q["Core questions in plan order"]
    ASK["Ask exact core question"] --> ANS["Answer committed"]
    ANS --> ACT{"Model proposes an action<br/>Director validates it"}
    ACT -- "probe, once per criterion" --> ASK
    ACT -- "clarify or redirect" --> ASK
    ACT -- "advance" --> NEXT["Python inserts next question"]
    NEXT --> ASK
  end
  ACT -- "all criteria done" --> QA["Optional candidate questions<br/>skipped first if time is short"]
  QA --> CL["Closing, 30 s reserved"]
  ACT -- "all criteria done" --> CL
  CL --> END(["Ended"])
  DL["Absolute deadline<br/>persisted once, never reset"] -. "ends even during silence" .-> END
  WD["Withdrawal or End"] -. "stops immediately" .-> END
  classDef gate fill:#eff4ff,stroke:#155eff,color:#0b1220;
  class ACT gate;`;

export const ANALYST = `flowchart TB
  A["Answer committed:<br/>analyze job enqueued in the same transaction"] --> B["Claim job with token and lease"]
  B --> C{"Already analysed?"}
  C -- "yes" --> Z(["Finish, no model call"])
  C -- "no" --> D["Wait for rate budget"]
  D --> E["One model call:<br/>question, answer, criteria"]
  E --> F["Validate JSON, turn type,<br/>criterion IDs"]
  F --> G["Quotes must be exact substrings<br/>stored with offsets"]
  G --> H[("Ledger entries<br/>unique per answer and criterion")]
  E -. "malformed, timeout, 429" .-> R["Retry with jitter, max 3"]
  R -.-> B
  classDef data fill:#ffffff,stroke:#004eeb,color:#0b1220,stroke-width:2px;
  class H data;`;

export const EVALUATOR = `flowchart TB
  A["Session completed:<br/>evaluate job enqueued"] --> B["Freeze and hash transcript and rubric"]
  B --> P1["Pass 1<br/>Groq, strict schema"]
  B --> P2["Pass 2<br/>Groq, strict schema"]
  P1 --> V1["Python verification"]
  P2 --> V2["Python verification"]
  V1 --> M["Reconcile the two passes"]
  V2 --> M
  M --> S["Coverage and advisory score<br/>assessed criteria only"]
  S --> DB[("Evaluation saved once")]
  DB --> RV["Recruiter report"]
  RV --> H(["Human decision"])
  classDef data fill:#ffffff,stroke:#004eeb,color:#0b1220,stroke-width:2px;
  class DB data;
  classDef human fill:#eff4ff,stroke:#155eff,color:#0b1220,stroke-width:2px;
  class H human;`;

export const CONSENT = `sequenceDiagram
  autonumber
  participant R as Recruiter
  participant API as API
  participant DB as Postgres
  participant C as Candidate
  participant LK as LiveKit
  R->>API: create invite
  API->>DB: store SHA-256 hash only
  API-->>R: link, secret in fragment, once
  C->>C: open link, store secret in tab, clear URL
  C->>API: details (secret as bearer)
  API-->>C: role, duration, disclosure
  C->>C: explicit consent
  C->>API: join (consent, policy version)
  API->>DB: persist consent
  API->>LK: ensure room, dispatch agent once
  API-->>C: 15 min token, one room, mic only
  C->>C: request microphone
  C->>LK: connect`;
