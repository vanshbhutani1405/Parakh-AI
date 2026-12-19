import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { ArchitectureImage } from "@/components/ArchitectureImage";
import { Mermaid } from "@/components/Mermaid";
import { Reveal } from "@/components/Reveal";
import { Logo } from "@/components/ui";
import { ANALYST, CONSENT, DIRECTOR, EVALUATOR, LIFECYCLE, SYSTEM, VOICE } from "@/lib/diagrams";

export const metadata: Metadata = {
  title: "Architecture",
  description: "How Parakh AI works: a deterministic Director, a real-time voice pipeline, an asynchronous evidence ledger and a verified, human-decided report.",
  robots: { index: true, follow: true },
};

const NAV = [
  ["overview", "Overview"],
  ["voice", "Voice pipeline"],
  ["director", "Director"],
  ["analyst", "Analyst"],
  ["evaluator", "Evaluator"],
  ["security", "Security"],
  ["stack", "Stack"],
  ["principles", "Principles"],
];

type Tone = "done" | "limit" | "plan";
const TONES: Record<Tone, string> = { done: "bg-ok-50 text-ok-600", limit: "bg-warn-50 text-warn-600", plan: "bg-ink-100 text-ink-700" };
const TONE_LABEL: Record<Tone, string> = { done: "Implemented", limit: "Limitation", plan: "Planned" };

function Chip({ tone }: { tone: Tone }) {
  return <span className={`inline-flex shrink-0 rounded-full px-2.5 py-0.5 text-xs font-medium ${TONES[tone]}`}>{TONE_LABEL[tone]}</span>;
}

function Section({ id, eyebrow, title, lead, children, tint = false }: { id: string; eyebrow: string; title: string; lead: ReactNode; children: ReactNode; tint?: boolean }) {
  return (
    <section id={id} aria-labelledby={`${id}-h`} className={`scroll-mt-20 py-20 sm:py-24 ${tint ? "border-y border-ink-200/70 bg-surface/80" : ""}`}>
      <div className="mx-auto max-w-6xl px-5">
        <Reveal>
          <p className="text-sm font-semibold uppercase tracking-wider text-brand-600">{eyebrow}</p>
          <h2 id={`${id}-h`} className="mt-3 max-w-3xl text-3xl leading-tight sm:text-4xl">{title}</h2>
          <p className="mt-4 max-w-3xl text-lg text-ink-500">{lead}</p>
        </Reveal>
        <div className="mt-12 space-y-10">{children}</div>
      </div>
    </section>
  );
}

function Card({ title, children, chip }: { title: string; children: ReactNode; chip?: Tone }) {
  return (
    <div className="card h-full p-6 transition-shadow duration-200 hover:shadow-lift">
      <div className="flex items-start justify-between gap-3">
        <h3 className="text-base">{title}</h3>
        {chip && <Chip tone={chip} />}
      </div>
      <div className="mt-2 text-[15px] text-ink-500">{children}</div>
    </div>
  );
}

const Grid = ({ children, cols = 3 }: { children: ReactNode; cols?: 2 | 3 | 4 }) => (
  <div className={`grid gap-5 sm:grid-cols-2 ${cols === 3 ? "lg:grid-cols-3" : cols === 4 ? "lg:grid-cols-4" : ""}`}>{children}</div>
);

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <div className="card relative h-full p-6">
      <span className="grid h-8 w-8 place-items-center rounded-lg bg-brand-600 text-sm font-semibold text-white" aria-hidden>{n}</span>
      <h3 className="mt-4 text-base">{title}</h3>
      <p className="mt-1.5 text-[15px] text-ink-500">{children}</p>
    </div>
  );
}

export default function ArchitecturePage() {
  return (
    <div className="relative">
      <div className="ambient" aria-hidden />
      <header className="sticky top-0 z-30 border-b border-ink-200/70 bg-white/90 backdrop-blur-sm">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-4 px-5">
          <Logo href="/architecture" />
          <nav aria-label="Sections" className="hidden gap-1 xl:flex">
            {NAV.map(([id, label]) => (
              <a key={id} href={`#${id}`} className="rounded-lg px-3 py-1.5 text-sm font-medium text-ink-500 transition-colors hover:bg-ink-100 hover:text-ink-900">{label}</a>
            ))}
          </nav>
          <Link href="/" className="whitespace-nowrap rounded-xl border border-ink-300 bg-white px-4 py-2 text-sm font-medium text-ink-900 shadow-sm transition-colors hover:bg-surface">Recruiter sign in</Link>
        </div>
      </header>

      <main>
        {/* 1. Hero */}
        <section className="mx-auto max-w-6xl px-5 pb-8 pt-16 sm:pt-24" aria-labelledby="hero-h">
          <div className="animate-rise max-w-3xl">
            <p className="inline-flex items-center gap-2 rounded-full border border-brand-200 bg-brand-50 px-3 py-1 text-sm font-medium text-brand-700">
              <span className="h-1.5 w-1.5 rounded-full bg-brand-600" aria-hidden /> System architecture
            </p>
            <h1 id="hero-h" className="mt-6 text-4xl leading-[1.08] sm:text-6xl">
              A voice interviewer where code runs the interview and <span className="text-brand-600">people make the decision</span>.
            </h1>
            <p className="mt-6 max-w-2xl text-lg text-ink-500 sm:text-xl">
              Parakh AI conducts a timed technical screen over a real-time voice pipeline. A deterministic Director owns order, time and termination. Every claim in the report is checked against what the candidate actually said.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <a href="#overview" className="inline-flex items-center rounded-xl bg-brand-600 px-5 py-3 text-sm font-medium text-white shadow-sm transition-colors hover:bg-brand-700">Explore the system</a>
              <a href="#principles" className="inline-flex items-center rounded-xl border border-ink-300 bg-white px-5 py-3 text-sm font-medium text-ink-900 shadow-sm transition-colors hover:bg-surface">Principles and limits</a>
            </div>
          </div>

          <figure className="mt-14 sm:mt-16">
            <div className="rounded-[28px] border border-ink-200 bg-gradient-to-b from-white to-surface p-2.5 shadow-lift sm:p-4">
              <ArchitectureImage />
            </div>
            <figcaption className="mt-3 text-center text-sm text-ink-500">Parakh AI system architecture</figcaption>
          </figure>

          <dl className="mt-12 grid grid-cols-2 gap-4 sm:grid-cols-4">
            {[
              ["3 to 6", "criteria per interview"],
              ["5 to 30 min", "hard, absolute deadline"],
              ["1 probe", "maximum per criterion"],
              ["2 passes", "independent evaluations"],
            ].map(([v, l]) => (
              <div key={l} className="card px-5 py-4">
                <dt className="text-2xl font-semibold tracking-tight text-ink-900">{v}</dt>
                <dd className="text-sm text-ink-500">{l}</dd>
              </div>
            ))}
          </dl>
        </section>

        {/* 2. Overview */}
        <Section id="overview" eyebrow="High-level system" title="Four planes with one source of truth" lead="Browsers talk only to the API and to LiveKit. The agent, the API and its two background consumers all meet in Postgres, so any process can restart without losing an interview.">
          <Mermaid chart={SYSTEM} label="High-level system architecture" />
          <Grid cols={4}>
            <Card title="Experience">Next.js on Vercel serves the recruiter screens and the candidate lobby. It is a client of the API only and holds no server secrets.</Card>
            <Card title="Control plane">FastAPI owns recruiter auth, plans, invites, consent, dispatch, tokens, reports and decisions. The Analyst and Evaluator run as consumers in the same process.</Card>
            <Card title="Real time">LiveKit carries WebRTC audio. A named agent worker runs each interview and is dispatched only after consent is saved.</Card>
            <Card title="Data">Supabase Postgres in a private schema holds plans, sessions, an append-only event log, the evidence ledger, jobs and evaluations.</Card>
          </Grid>
          <Mermaid chart={LIFECYCLE} label="Candidate interview lifecycle" />
        </Section>

        {/* 3. Voice */}
        <Section id="voice" tint eyebrow="Real-time voice pipeline" title="Speech in, interruptible speech out" lead="A cascaded pipeline over LiveKit. Each reply is persisted before it is spoken, and what was actually heard is recorded separately from what was planned.">
          <Grid cols={4}>
            <Step n={1} title="Capture and turn detection">Silero VAD and an audio end-of-turn detector decide when an answer is complete. Endpointing waits at least one second after speech ends before committing a turn.</Step>
            <Step n={2} title="Gnani Prisma STT">Final transcript segments only, English, grouped by turn. Partials are never scored or stored as answers.</Step>
            <Step n={3} title="Live model">The model proposes one action and one short utterance from a constrained context. It has no tools, sees no scoring anchors and has eight seconds before a scripted prompt takes over.</Step>
            <Step n={4} title="Gnani Timbre TTS">Speech is synthesised sentence by sentence and can be interrupted by the candidate at any point.</Step>
          </Grid>
          <Mermaid chart={VOICE} label="Real-time voice pipeline, one candidate turn" />
          <Grid>
            <Card title="Persist before speaking" chip="done">The planned reply is written before synthesis and the playout, with the text actually spoken up to any interruption, is written after. Recovery replays this log.</Card>
            <Card title="Interruption and silence" chip="done">Barge-in stops playout. If a candidate stays silent the agent offers to repeat the question after five seconds, with a three second grace after speech so a late transcript is not talked over. It repeats the question once more at most and never spends a probe.</Card>
            <Card title="Capacity" chip="limit">Gnani limits an account to 20 WebSocket connections and each interview uses two, so a standard plan supports roughly ten concurrent interviews. Larger scale needs higher provider limits.</Card>
          </Grid>
        </Section>

        {/* 4. Director */}
        <Section id="director" eyebrow="Interview Director" title="Deterministic control, language-model wording" lead="The Director is a pure function over a persisted snapshot, the immutable plan and the server clock. It calls no model, no network and no database. The language model only proposes wording.">
          <Mermaid chart={DIRECTOR} label="Director workflow" />
          <Grid>
            <Card title="Time budget" chip="done">One absolute deadline is stored when the interview starts and never reset on reconnect. Thirty seconds are reserved for closing and the rest is divided across the remaining criteria. At the deadline speech is cancelled, even during silence.</Card>
            <Card title="Question progression" chip="done">Core questions are asked in plan order. On advance, Python inserts the exact next question, so the model cannot skip, reorder or invent one.</Card>
            <Card title="Probe management" chip="done">At most one probe per criterion, only when time allows. Clarification repeats the current question and costs no probe. Optional candidate questions are skipped first when time is short.</Card>
            <Card title="Validated output" chip="done">Every model reply is checked: one allowed action, one neutral acknowledgement and at most one question, bounded length, no markdown. Anything else becomes a scripted prompt from the plan.</Card>
            <Card title="Recovery" chip="done">State is an event-sourced snapshot with owner, epoch and version checks. A replacement agent takes ownership, restores state, says it was cut off and asks the candidate to repeat the interrupted answer.</Card>
            <Card title="Analyst feedback" chip="limit">The Director can merge Analyst coverage by source sequence, and that logic is tested. The agent does not yet read the evidence ledger, so today the Director decides without live Analyst coverage and falls back to the plan and recent turns.</Card>
          </Grid>
        </Section>

        {/* 5. Analyst */}
        <Section id="analyst" tint eyebrow="Asynchronous Analyst" title="Evidence extraction that never delays the voice" lead="Every committed answer queues an analysis job in the same transaction. A separate consumer in the API process turns it into criterion-linked evidence. The interviewer never waits for it.">
          <Mermaid chart={ANALYST} label="Analyst workflow" />
          <Grid>
            <Card title="Exact quotes" chip="done">Each model-proposed quote must be an exact substring of that candidate turn. It is stored with offsets. Fabricated quotes are dropped and a criterion left without a verified quote earns no coverage.</Card>
            <Card title="Idempotent by design" chip="done">One ledger row per answer and criterion. Duplicate or retried jobs make no second model call and no duplicate evidence. Foreign criterion IDs are rejected.</Card>
            <Card title="Safe failure" chip="done">Malformed output, timeouts and 429s retry with jitter up to three attempts, within a requests and tokens per minute budget. A stuck or failing Analyst cannot block the interview, and it writes only the ledger.</Card>
          </Grid>
          <div className="card flex flex-col gap-3 border-warn-600/20 bg-warn-50/50 p-5 sm:flex-row sm:items-start">
            <Chip tone="limit" />
            <p className="text-[15px] text-ink-700">The ledger is evidence for reviewers. It is not an input to the Evaluator and it does not yet steer the live interview.</p>
          </div>
        </Section>

        {/* 6. Evaluator */}
        <Section id="evaluator" eyebrow="Evaluator and report" title="Two blind passes, checked line by line in Python" lead="After the session completes, the transcript is frozen and hashed. Two fresh Groq calls score it independently. Python then verifies every cited quote before any score is believed.">
          <Mermaid chart={EVALUATOR} label="Evaluator workflow" />
          <Grid>
            <Card title="Independent and blind" chip="done">Both calls receive byte-identical input: the rubric and the transcript with speaker and event IDs. They never see each other, the ledger, a decision, the job description or any candidate identity. Output must match a strict closed JSON schema.</Card>
            <Card title="Python verification" chip="done">Quotes must be exact text from a single candidate turn, never the interviewer. A score needs a verified quote and a demonstrated claim; hypothetical, negated, retracted or other-person claims are not credited. Any invalid quote voids that pass for the criterion.</Card>
            <Card title="Reconciliation" chip="done">Scores within one point use their mean and are flagged. A larger gap, or one pass unscored, is unresolved. Both unscored is unassessed. Unresolved and unassessed criteria are never counted as zero.</Card>
          </Grid>
          <Grid cols={2}>
            <Card title="Advisory score" chip="done">Coverage is assessed criteria over total. The score is computed over assessed criteria only and labelled partial when coverage is below one. It is shown beside every quote, with surrounding text and a link back to the transcript turn.</Card>
            <Card title="Human decision" chip="done">The recruiter reads the evidence and saves advance or reject. There is no automatic decision, no automatic rejection and no AI recommendation anywhere in the system.</Card>
          </Grid>
          <div className="card flex flex-col gap-3 border-warn-600/20 bg-warn-50/50 p-5 sm:flex-row sm:items-start">
            <Chip tone="limit" />
            <p className="text-[15px] text-ink-700">Evaluation quality on real interviews has not yet been measured. Strict JSON schema output on the Groq model was confirmed with one synthetic call, not at scale.</p>
          </div>
        </Section>

        {/* 7. Security */}
        <Section id="security" tint eyebrow="Security and consent" title="Consent first, then the microphone, then the room" lead="Nothing that listens, connects or dispatches happens until the candidate has agreed and the agreement is saved.">
          <Mermaid chart={CONSENT} label="Candidate consent and secure joining" />
          <Grid>
            <Card title="Invite secrets" chip="done">A 256-bit random secret travels in the URL fragment, so it never reaches a server log. Only its SHA-256 hash is stored, the link is shown once and invites expire after seven days.</Card>
            <Card title="Consent before everything" chip="done">Join persists consent and the disclosure version before creating the room, dispatching the agent or issuing a token. Declining triggers none of them. The browser asks for the microphone only after join succeeds.</Card>
            <Card title="Narrow tokens" chip="done">Candidate tokens last 15 minutes, work for one room and can publish a microphone only. LiveKit and database secrets stay on the server.</Card>
            <Card title="Separate credentials" chip="done">Recruiter bearer auth uses a constant-time comparison. Recruiter and candidate credentials are kept apart, held in tab-scoped storage and cleared on sign-out or when the session ends.</Card>
            <Card title="Private data" chip="done">Tables live in a private schema that is never exposed to browsers. The transcript is stored and no audio is recorded or stored by Parakh. CORS allows only the configured frontend origin.</Card>
            <Card title="Untrusted input" chip="done">Job descriptions and candidate speech are treated as quoted data in every prompt. Instructions inside them are ignored and the evaluator discounts accent, fluency and likely ASR artifacts.</Card>
          </Grid>
        </Section>

        {/* 8. Stack */}
        <Section id="stack" eyebrow="Technology stack" title="Boring where it counts" lead="Standard components, pinned models and one database.">
          <div className="card overflow-hidden">
            <table className="w-full text-left text-[15px]">
              <caption className="sr-only">Technology stack</caption>
              <thead className="bg-surface text-sm text-ink-500">
                <tr><th scope="col" className="px-5 py-3 font-medium">Layer</th><th scope="col" className="px-5 py-3 font-medium">Technology</th><th scope="col" className="hidden px-5 py-3 font-medium sm:table-cell">Where it runs</th></tr>
              </thead>
              <tbody className="divide-y divide-ink-200">
                {[
                  ["Web", "Next.js App Router, React, TypeScript, Tailwind", "Vercel"],
                  ["API", "FastAPI, Pydantic v2, SQLAlchemy 2 async, psycopg 3, Alembic", "Render"],
                  ["Real-time", "LiveKit WebRTC and LiveKit Agents, Silero VAD, audio end-of-turn detection", "LiveKit Cloud"],
                  ["Speech", "Gnani Prisma (speech to text), Gnani Timbre (text to speech)", "Gnani"],
                  ["Interview and analysis model", "One pinned live model through LiveKit Inference", "LiveKit"],
                  ["Evaluator model", "openai/gpt-oss-120b with strict JSON schema", "Groq"],
                  ["Database", "PostgreSQL through the Supabase pooler, one private schema", "Supabase"],
                ].map(([a, b, c]) => (
                  <tr key={a} className="align-top">
                    <th scope="row" className="whitespace-nowrap px-5 py-3.5 font-medium text-ink-900">{a}</th>
                    <td className="px-5 py-3.5 text-ink-500">{b}<span className="mt-0.5 block text-xs text-ink-500/80 sm:hidden">{c}</span></td>
                    <td className="hidden px-5 py-3.5 text-ink-500 sm:table-cell">{c}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="card flex flex-col gap-3 border-warn-600/20 bg-warn-50/50 p-5 sm:flex-row sm:items-start">
            <Chip tone="limit" />
            <p className="text-[15px] text-ink-700">Deployment is prepared for these targets but has not been performed yet, so none of the hosted behaviour on this page has been observed in production.</p>
          </div>
        </Section>

        {/* 9. Principles */}
        <Section id="principles" tint eyebrow="Engineering principles" title="Built to be trusted by candidates and recruiters" lead="The rules that shaped the design, and an honest list of what is not finished.">
          <Grid>
            <Card title="Code owns the interview">Order, timing, probes and termination are deterministic Python. The model words things; it never decides what happens.</Card>
            <Card title="Write, then speak">Every output is persisted before it is spoken, so a crash can always be explained and resumed.</Card>
            <Card title="Evidence over impression">A score exists only where an exact quote supports it. Missing evidence stays unassessed instead of becoming a low score.</Card>
            <Card title="Humans decide">Scores are advisory and partial scores are labelled. There is no automatic hiring decision, rejection or recommendation.</Card>
            <Card title="Privacy by default">Consent comes first. No audio is stored. Evaluation never receives candidate identity, and secrets and transcript text stay out of logs.</Card>
            <Card title="Fail visibly">Failed evaluations are shown for human review, retries are bounded and no result is ever invented to fill a gap.</Card>
          </Grid>

          <div className="grid gap-5 lg:grid-cols-2">
            <div className="card p-6">
              <h3 className="text-base">Implemented</h3>
              <ul className="mt-3 space-y-2 text-[15px] text-ink-500">
                {["Voice pipeline, Director and interruption handling", "Event-sourced persistence with ownership fencing and recovery", "Planner, invites, consent-gated join and candidate lifecycle", "Asynchronous Analyst and evidence ledger", "Two-pass Evaluator with quote verification and reconciliation", "Recruiter dashboard, report with evidence links and decision"].map((t) => (
                  <li key={t} className="flex gap-2.5"><span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-ok-600" aria-hidden />{t}</li>
                ))}
              </ul>
            </div>
            <div className="card p-6">
              <h3 className="text-base">Limitations and future work</h3>
              <ul className="mt-3 space-y-2 text-[15px] text-ink-500">
                {["Analyst coverage is not yet fed back to the live Director", "Hosted deployment has not been exercised end to end", "English only, one recruiter identity and one invite per candidate", "Silence-reminder progress is not persisted across an agent restart", "Evaluation quality is unmeasured on real interviews", "Per-process Analyst rate limits and provider connection caps bound scale"].map((t) => (
                  <li key={t} className="flex gap-2.5"><span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-warn-600" aria-hidden />{t}</li>
                ))}
              </ul>
            </div>
          </div>
        </Section>
      </main>

      <footer className="border-t border-ink-200/70 bg-white">
        <div className="mx-auto flex max-w-6xl flex-col items-start justify-between gap-3 px-5 py-8 text-sm text-ink-500 sm:flex-row sm:items-center">
          <Logo href="/architecture" />
          <p>A person makes every hiring decision.</p>
        </div>
      </footer>
    </div>
  );
}
