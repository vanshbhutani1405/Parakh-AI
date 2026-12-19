"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { errorMessage, recruiter } from "@/lib/api";
import { fmtDate, fmtDateTime, fmtMinutes, sessionLabel } from "@/lib/format";
import { useRecruiter } from "@/lib/session";
import type { InterviewDetail, Invite } from "@/lib/types";
import { RecruiterShell } from "@/components/RecruiterShell";
import { Badge, Button, CopyButton, Loading, Notice, PageHeader } from "@/components/ui";

export default function InterviewPage() {
  const { id } = useParams<{ id: string }>();
  const { token, signOut, handleAuthError } = useRecruiter();
  const [data, setData] = useState<InterviewDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [invite, setInvite] = useState<Invite | null>(null);
  const [inviting, setInviting] = useState(false);
  const [inviteError, setInviteError] = useState<string | null>(null);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      if (!token) return;
      try {
        setData(await recruiter.getInterview(token, id, signal));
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

  async function createInvite() {
    if (!token) return;
    setInviting(true);
    setInviteError(null);
    try {
      setInvite(await recruiter.createInvite(token, id)); // held in memory only
      await load();
    } catch (e) {
      if (!handleAuthError(e)) setInviteError(errorMessage(e));
    } finally {
      setInviting(false);
    }
  }

  return (
    <RecruiterShell onSignOut={signOut}>
      {error && <Notice title="Could not load this interview">{error}</Notice>}
      {!data && !error && <Loading />}
      {data && (
        <>
          <PageHeader
            title={data.role}
            subtitle={`Created ${fmtDate(data.created_at)} · ${fmtMinutes(data.duration_s)} · ${data.plan.criteria.length} criteria`}
            actions={
              <Button onClick={createInvite} loading={inviting}>
                Generate candidate invite
              </Button>
            }
          />

          {inviteError && <div className="mb-6"><Notice title="Could not create the invite">{inviteError}</Notice></div>}
          {invite && (
            <div className="card mb-8 border-brand-200 p-6 shadow-lift" aria-live="polite">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <h2 className="text-lg">Candidate invite ready</h2>
                  <p className="mt-1 text-sm text-ink-500">Valid until {fmtDateTime(invite.expires_at)}. One link, one candidate.</p>
                </div>
                <Badge tone="amber">Shown once</Badge>
              </div>
              <div className="mt-4 flex flex-col gap-3 sm:flex-row">
                <input readOnly aria-label="Candidate invite URL" value={invite.url} onFocus={(e) => e.currentTarget.select()} className="field font-mono text-[13px]" />
                <CopyButton text={invite.url} label="Copy link" />
              </div>
              <div className="mt-4">
                <Notice tone="amber" title="Copy it now">
                  The secret in this link is not stored anywhere and cannot be shown again. If it is lost, generate a new invite.
                </Notice>
              </div>
            </div>
          )}

          <div className="grid gap-8 lg:grid-cols-[1fr_20rem]">
            <section aria-labelledby="plan-h" className="space-y-4">
              <h2 id="plan-h" className="text-lg">Interview plan</h2>
              {data.plan.criteria.map((c, idx) => (
                <article key={c.id} className="card p-5">
                  <div className="flex items-center gap-3">
                    <span className="grid h-7 w-7 place-items-center rounded-lg bg-brand-50 text-sm font-semibold text-brand-700" aria-hidden>{idx + 1}</span>
                    <h3 className="text-base">{c.name}</h3>
                  </div>
                  <p className="mt-3 text-ink-900">{c.core_question}</p>
                  <dl className="mt-4 grid gap-4 text-sm sm:grid-cols-2">
                    <div>
                      <dt className="font-medium text-ink-900">Listen for</dt>
                      <dd className="mt-1 text-ink-500">{c.listen_for.join(" · ")}</dd>
                    </div>
                    <div>
                      <dt className="font-medium text-ink-900">Follow-up probes</dt>
                      <dd className="mt-1 text-ink-500">{c.fallback_probes.join(" · ")}</dd>
                    </div>
                  </dl>
                  <details className="mt-4 text-sm">
                    <summary className="cursor-pointer rounded font-medium text-brand-600 hover:text-brand-700">Scoring anchors</summary>
                    <ol className="mt-2 space-y-1.5 text-ink-500">
                      {c.anchors.map((a, i) => (
                        <li key={i}><span className="mr-2 font-medium text-ink-900">{i + 1}</span>{a}</li>
                      ))}
                    </ol>
                    <p className="mt-2 text-xs text-ink-500">Anchors are used by the evaluator only. The interviewer never sees them.</p>
                  </details>
                </article>
              ))}
            </section>

            <aside aria-labelledby="sessions-h" className="space-y-4">
              <h2 id="sessions-h" className="text-lg">Candidates</h2>
              {data.sessions.length === 0 && <p className="text-sm text-ink-500">No invites yet.</p>}
              <ul className="space-y-3">
                {data.sessions.map((s, i) => {
                  const label = sessionLabel(s);
                  return (
                    <li key={s.id} className="card p-4 text-sm">
                      <div className="flex items-center justify-between">
                        <span className="font-medium text-ink-900">Invite {i + 1}</span>
                        <Badge tone={label === "Completed" ? "green" : label === "In progress" ? "amber" : label === "Invited" ? "blue" : "neutral"}>{label}</Badge>
                      </div>
                      <p className="mt-1 text-ink-500">{s.ended_at ? `Ended ${fmtDateTime(s.ended_at)}` : `Expires ${fmtDate(s.expires_at)}`}</p>
                      {s.status !== "invited" && (
                        <Link href={`/sessions/${s.id}`} className="mt-2 inline-block rounded font-medium text-brand-600 hover:text-brand-700">
                          Open {s.status === "completed" ? "report" : "session"}
                        </Link>
                      )}
                    </li>
                  );
                })}
              </ul>
              <p className="text-xs text-ink-500">Plans are immutable. To change questions, create a new interview.</p>
            </aside>
          </div>
        </>
      )}
    </RecruiterShell>
  );
}
