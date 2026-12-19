"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { errorMessage, recruiter } from "@/lib/api";
import { fmtDate, fmtMinutes, sessionLabel, type SessionLabel } from "@/lib/format";
import { useRecruiter } from "@/lib/session";
import type { InterviewListItem } from "@/lib/types";
import { RecruiterShell } from "@/components/RecruiterShell";
import { Badge, Button, Loading, Notice, PageHeader } from "@/components/ui";

const TONE: Record<SessionLabel, "neutral" | "blue" | "green" | "amber"> = {
  Invited: "blue",
  Expired: "neutral",
  "In progress": "amber",
  Completed: "green",
};

export default function Dashboard() {
  const { token, signOut, handleAuthError } = useRecruiter();
  const [items, setItems] = useState<InterviewListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token) return;
    const ctl = new AbortController();
    recruiter
      .listInterviews(token, ctl.signal)
      .then(setItems)
      .catch((e) => {
        if (e instanceof DOMException && e.name === "AbortError") return;
        if (!handleAuthError(e)) setError(errorMessage(e));
      });
    return () => ctl.abort();
  }, [token, handleAuthError]);

  return (
    <RecruiterShell onSignOut={signOut}>
      <PageHeader
        title="Interviews"
        subtitle="Each interview is a saved plan. Invite candidates, then review the evidence."
        actions={
          <Link href="/interviews/new">
            <Button>New interview</Button>
          </Link>
        }
      />
      {error && <Notice title="Could not load interviews">{error}</Notice>}
      {!items && !error && <Loading label="Loading interviews" />}
      {items && items.length === 0 && (
        <div className="card px-6 py-16 text-center">
          <h2 className="text-lg">No interviews yet</h2>
          <p className="mx-auto mt-1.5 max-w-sm text-ink-500">Create one from a role, a job description and the criteria you want to assess.</p>
          <Link href="/interviews/new" className="mt-6 inline-block">
            <Button>Create your first interview</Button>
          </Link>
        </div>
      )}
      {items && items.length > 0 && (
        <ul className="grid gap-4">
          {items.map((i) => (
            <li key={i.id} className="card transition-shadow duration-200 hover:shadow-lift">
              <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-start sm:justify-between">
                <div className="min-w-0">
                  <Link href={`/interviews/${i.id}`} className="rounded text-lg font-semibold text-ink-900 hover:text-brand-600">
                    {i.role}
                  </Link>
                  <p className="mt-1 text-sm text-ink-500">
                    Created {fmtDate(i.created_at)} · {fmtMinutes(i.duration_s)} · {i.criteria.length} criteria
                  </p>
                  <p className="mt-2 line-clamp-2 text-sm text-ink-500">{i.criteria.join(" · ")}</p>
                </div>
                <Link href={`/interviews/${i.id}`} className="shrink-0">
                  <Button variant="secondary">Open</Button>
                </Link>
              </div>
              {i.sessions.length > 0 && (
                <ul className="divide-y divide-ink-200 border-t border-ink-200 bg-surface/60">
                  {i.sessions.map((s) => {
                    const label = sessionLabel(s);
                    return (
                      <li key={s.id} className="flex items-center justify-between gap-3 px-5 py-2.5 text-sm">
                        <span className="flex items-center gap-3">
                          <Badge tone={TONE[label]}>{label}</Badge>
                          <span className="text-ink-500">{s.ended_at ? `Ended ${fmtDate(s.ended_at)}` : `Invited · expires ${fmtDate(s.expires_at)}`}</span>
                        </span>
                        {s.status !== "invited" ? (
                          <Link href={`/sessions/${s.id}`} className="rounded font-medium text-brand-600 hover:text-brand-700">
                            {s.status === "completed" ? "View report" : "View session"}
                          </Link>
                        ) : (
                          <span className="text-ink-500">Awaiting candidate</span>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
    </RecruiterShell>
  );
}
