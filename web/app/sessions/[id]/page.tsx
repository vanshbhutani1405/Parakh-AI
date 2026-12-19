"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { errorMessage, recruiter } from "@/lib/api";
import { flagText, fmtDateTime, fmtClock } from "@/lib/format";
import { useRecruiter } from "@/lib/session";
import type { Decision, Evaluation, Quote, Report, ReportCriterion, SessionReport, TranscriptTurn } from "@/lib/types";
import { RecruiterShell } from "@/components/RecruiterShell";
import { Badge, Button, Loading, Notice, PageHeader, Spinner } from "@/components/ui";

type Active = { event_id: string; start: number; end: number } | null;
const POLL_MS = 6000;

export default function SessionPage() {
  const { id } = useParams<{ id: string }>();
  const { token, signOut, handleAuthError } = useRecruiter();
  const [data, setData] = useState<SessionReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState<Active>(null);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      if (!token) return;
      try {
        setData(await recruiter.getSession(token, id, signal));
        setError(null);
      } catch (e) {
        if (e instanceof DOMException && e.name === "AbortError") return;
        if (!handleAuthError(e)) setError(errorMessage(e));
      }
    },
    [token, id, handleAuthError],
  );

  useEffect(() => {
    const ctl = new AbortController();
    void load(ctl.signal);
    return () => ctl.abort();
  }, [load]);

  // Keep refreshing while the interview runs or the evaluation has not finished.
  const waiting = data && (data.status !== "completed" || data.evaluation.state === "pending" || data.evaluation.state === "not_started");
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(t);
  }, [waiting, load]);

  const showQuote = (q: Quote) => {
    setActive({ event_id: q.event_id, start: q.start, end: q.end });
    document.getElementById(`turn-${q.event_id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <RecruiterShell onSignOut={signOut}>
      {error && <Notice title="Could not load this session">{error}</Notice>}
      {!data && !error && <Loading label="Loading report" />}
      {data && (
        <>
          <PageHeader
            title={data.role}
            subtitle={<SessionMeta data={data} />}
            actions={<Link href="/dashboard"><Button variant="secondary">All interviews</Button></Link>}
          />
          <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_24rem]">
            <div className="space-y-6">
              <EvaluationPanel evaluation={data.evaluation} status={data.status} onShow={showQuote} />
              <DecisionPanel data={data} token={token} onSaved={() => load()} onAuthError={handleAuthError} />
            </div>
            <Transcript turns={data.transcript} active={active} />
          </div>
        </>
      )}
    </RecruiterShell>
  );
}

function SessionMeta({ data }: { data: SessionReport }) {
  const { timing } = data;
  const used = timing.started_at && timing.ended_at ? (new Date(timing.ended_at).getTime() - new Date(timing.started_at).getTime()) / 1000 : null;
  return (
    <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <Badge tone={data.status === "completed" ? "green" : data.status === "active" ? "amber" : "blue"}>
        {data.status === "completed" ? "Completed" : data.status === "active" ? "In progress" : "Invited"}
      </Badge>
      {timing.started_at && <span>Started {fmtDateTime(timing.started_at)}</span>}
      {used !== null && <span>Duration {fmtClock(used)}</span>}
      {timing.end_reason && <span>Ended: {timing.end_reason.replace(/_/g, " ")}</span>}
    </span>
  );
}

// --- evaluation ----------------------------------------------------------------------------

function EvaluationPanel({ evaluation, status, onShow }: { evaluation: Evaluation; status: string; onShow: (q: Quote) => void }) {
  if (evaluation.state !== "complete") {
    return (
      <section className="card p-6" aria-live="polite">
        <h2 className="text-lg">Evaluation</h2>
        {evaluation.state === "failed" ? (
          <div className="mt-3">
            <Notice tone="red" title="The automated evaluation failed">
              No scores were produced{evaluation.error ? ` (${evaluation.error})` : ""}. Review the transcript yourself; nothing has been guessed.
            </Notice>
          </div>
        ) : (
          <p className="mt-3 flex items-center gap-3 text-ink-500">
            {status === "completed" ? <><Spinner className="text-brand-600" /> Evaluating the transcript. This page updates by itself.</> : "The evaluation starts when the interview is completed."}
          </p>
        )}
      </section>
    );
  }
  const report = evaluation.report;
  return (
    <>
      <ScoreSummary report={report} model={evaluation.model} />
      <section aria-labelledby="crit-h" className="space-y-4">
        <h2 id="crit-h" className="text-lg">Criteria</h2>
        {report.criteria.map((c) => (
          <CriterionCard key={c.criterion_id} c={c} onShow={onShow} />
        ))}
      </section>
    </>
  );
}

function ScoreSummary({ report, model }: { report: Report; model: string }) {
  const assessed = report.criteria.filter((c) => c.status === "assessed").length;
  return (
    <section className="card p-6" aria-labelledby="sum-h">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 id="sum-h" className="text-lg">Advisory evidence score</h2>
          <p className="mt-1 text-sm text-ink-500">Computed only from assessed criteria. It is not a recommendation.</p>
        </div>
        {report.partial && <Badge tone="amber">Partial score</Badge>}
      </div>
      <div className="mt-5 flex flex-wrap items-end gap-x-10 gap-y-4">
        <div>
          <p className="text-5xl font-semibold tracking-tight text-ink-900">{report.score === null ? "—" : report.score.toFixed(0)}<span className="text-xl text-ink-500">{report.score === null ? "" : " / 100"}</span></p>
          <p className="mt-1 text-sm text-ink-500">{report.score === null ? "Nothing could be assessed" : "Weighted over assessed criteria"}</p>
        </div>
        <div>
          <p className="text-2xl font-semibold text-ink-900">{assessed} of {report.criteria.length}</p>
          <p className="text-sm text-ink-500">criteria assessed ({Math.round(report.coverage * 100)}% coverage)</p>
        </div>
      </div>
      {report.coverage < 1 && (
        <p className="mt-4 text-sm text-ink-500">Unresolved and unassessed criteria are left out, never counted as zero. Review them below before deciding.</p>
      )}
      <p className="mt-3 text-xs text-ink-500">Two independent evaluations by {model}, with every quote checked against the transcript.</p>
    </section>
  );
}

const STATUS = {
  assessed: { tone: "green", label: "Assessed" },
  unresolved: { tone: "amber", label: "Unresolved: needs your review" },
  unassessed: { tone: "neutral", label: "Unassessed" },
} as const;

function CriterionCard({ c, onShow }: { c: ReportCriterion; onShow: (q: Quote) => void }) {
  const st = STATUS[c.status];
  return (
    <article className="card p-5" aria-labelledby={`c-${c.criterion_id}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h3 id={`c-${c.criterion_id}`} className="text-base">{c.name}</h3>
        <div className="flex items-center gap-3">
          <Badge tone={st.tone}>{st.label}</Badge>
          <span className="min-w-12 text-right text-lg font-semibold text-ink-900">{c.score === null ? "—" : `${c.score} / 5`}</span>
        </div>
      </div>
      {c.status !== "assessed" && (
        <p className="mt-2 text-sm text-ink-500">
          {c.status === "unresolved" ? "The two evaluations could not be reconciled, so no score is given." : "There was not enough demonstrated evidence to score this."}
          {c.pass_scores.some((s) => s !== null) && <> Individual evaluations: {c.pass_scores.map((s) => (s === null ? "no score" : s)).join(" and ")}.</>}
        </p>
      )}
      {c.anchors.length > 0 && (
        <p className="mt-3 text-sm"><span className="font-medium text-ink-900">Scale anchor{c.anchors.length > 1 ? "s" : ""}: </span><span className="text-ink-500">{c.anchors.join(" / ")}</span></p>
      )}
      {c.quotes.length > 0 && (
        <ul className="mt-4 space-y-3" aria-label={`Evidence for ${c.name}`}>
          {c.quotes.map((q) => (
            <li key={`${q.event_id}-${q.start}`} className="rounded-xl border border-ink-200 bg-surface p-3.5 text-sm">
              <p className="text-ink-500">
                {q.before && <>…{q.before}</>}
                <mark className="quote font-medium">{q.text}</mark>
                {q.after && <>{q.after}…</>}
              </p>
              <button onClick={() => onShow(q)} className="mt-2 rounded text-xs font-medium text-brand-600 hover:text-brand-700">
                Show in transcript (turn {q.seq})
              </button>
            </li>
          ))}
        </ul>
      )}
      {c.rationales.some(Boolean) && (
        <details className="mt-4 text-sm">
          <summary className="cursor-pointer rounded font-medium text-brand-600 hover:text-brand-700">Evaluator rationale</summary>
          <ul className="mt-2 space-y-2 text-ink-500">
            {c.rationales.map((r, i) => r && <li key={i}><span className="font-medium text-ink-900">Evaluation {i + 1}: </span>{r}</li>)}
          </ul>
        </details>
      )}
      {c.flags.filter((f) => f !== "no_score").length > 0 && (
        <ul className="mt-4 space-y-1.5" aria-label="Review flags">
          {c.flags.filter((f) => f !== "no_score").map((f) => (
            <li key={f} className="flex gap-2 text-sm text-warn-600"><span aria-hidden>⚑</span><span>{flagText(f)}</span></li>
          ))}
        </ul>
      )}
    </article>
  );
}

// --- decision ------------------------------------------------------------------------------

function DecisionPanel({ data, token, onSaved, onAuthError }: { data: SessionReport; token: string | null; onSaved: () => Promise<void>; onAuthError: (e: unknown) => boolean }) {
  const [pending, setPending] = useState<Decision | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const completed = data.status === "completed";

  async function save() {
    if (!token || !pending) return;
    setSaving(true);
    setError(null);
    try {
      await recruiter.saveDecision(token, data.id, pending);
      setPending(null);
      await onSaved();
    } catch (e) {
      if (!onAuthError(e)) setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="card p-6" aria-labelledby="dec-h">
      <h2 id="dec-h" className="text-lg">Your decision</h2>
      <p className="mt-1 text-sm text-ink-500">Parakh never decides and gives no recommendation. This is recorded as your decision.</p>
      {data.decision && (
        <div className="mt-4"><Notice tone="blue" title={`Saved: ${data.decision === "advance" ? "Advance" : "Reject"}`}>Recorded {fmtDateTime(data.decided_at)}. You can change it below.</Notice></div>
      )}
      {!completed ? (
        <p className="mt-4 text-sm text-ink-500">You can decide once the interview is completed.</p>
      ) : pending ? (
        <div className="mt-4 rounded-xl border border-ink-200 bg-surface p-4">
          <p className="font-medium text-ink-900">Save “{pending === "advance" ? "Advance" : "Reject"}” for this candidate?</p>
          <p className="mt-1 text-sm text-ink-500">This is your decision, based on the transcript and evidence you reviewed.</p>
          <div className="mt-3 flex gap-2">
            <Button variant={pending === "reject" ? "danger" : "primary"} loading={saving} onClick={save}>Confirm {pending}</Button>
            <Button variant="ghost" disabled={saving} onClick={() => setPending(null)}>Cancel</Button>
          </div>
        </div>
      ) : (
        <div className="mt-4 flex flex-wrap gap-2">
          <Button disabled={data.decision === "advance"} onClick={() => setPending("advance")}>Advance</Button>
          <Button variant="secondary" disabled={data.decision === "reject"} onClick={() => setPending("reject")}>Reject</Button>
        </div>
      )}
      {error && <div className="mt-3"><Notice>{error}</Notice></div>}
    </section>
  );
}

// --- transcript ----------------------------------------------------------------------------

function Transcript({ turns, active }: { turns: TranscriptTurn[]; active: Active }) {
  const box = useRef<HTMLOListElement>(null);
  return (
    <section aria-labelledby="tr-h" className="lg:sticky lg:top-24 lg:self-start">
      <h2 id="tr-h" className="mb-3 text-lg">Transcript</h2>
      <div className="card">
        {turns.length === 0 ? (
          <p className="p-5 text-sm text-ink-500">No transcript yet.</p>
        ) : (
          <ol ref={box} className="max-h-[70vh] space-y-1 overflow-y-auto p-3">
            {turns.map((t) => {
              const isActive = active?.event_id === t.event_id;
              const mine = t.speaker === "candidate";
              return (
                <li key={t.event_id} id={`turn-${t.event_id}`} className={`rounded-xl px-3 py-2.5 text-sm transition-colors duration-300 ${isActive ? "bg-brand-50 ring-1 ring-brand-200" : ""}`}>
                  <p className="mb-0.5 flex items-center gap-2 text-xs font-medium">
                    <span className={mine ? "text-brand-700" : "text-ink-500"}>{mine ? "Candidate" : "Interviewer"}</span>
                    <span className="text-ink-500/70">turn {t.seq}</span>
                  </p>
                  <p className="whitespace-pre-wrap text-ink-900">
                    {isActive && active ? (
                      <>
                        {t.text.slice(0, active.start)}
                        <mark className="quote">{t.text.slice(active.start, active.end)}</mark>
                        {t.text.slice(active.end)}
                      </>
                    ) : (
                      t.text
                    )}
                  </p>
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </section>
  );
}
