"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { errorMessage, recruiter } from "@/lib/api";
import { useRecruiter } from "@/lib/session";
import { RecruiterShell } from "@/components/RecruiterShell";
import { Button, Notice, PageHeader } from "@/components/ui";

// Limits mirror api/routes.py and core/plan.py; the API remains the authority.
const MIN_CRITERIA = 3;
const MAX_CRITERIA = 6;
const MIN_MINUTES = 5;
const MAX_MINUTES = 30;
const SECONDS_PER_CRITERION = 60;
const OPENING_CLOSING_S = 45;

export default function NewInterview() {
  const router = useRouter();
  const { token, signOut, handleAuthError } = useRecruiter();
  const [role, setRole] = useState("");
  const [jd, setJd] = useState("");
  const [criteria, setCriteria] = useState(["", "", ""]);
  const [minutes, setMinutes] = useState(15);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const filled = criteria.map((c) => c.trim()).filter(Boolean);
  const minNeeded = Math.ceil((SECONDS_PER_CRITERION * Math.max(filled.length, MIN_CRITERIA) + OPENING_CLOSING_S) / 60);
  const problem =
    filled.length < MIN_CRITERIA
      ? `Add at least ${MIN_CRITERIA} criteria.`
      : minutes < minNeeded
        ? `${filled.length} criteria need at least ${minNeeded} minutes.`
        : null;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!token || problem) return;
    setBusy(true);
    setError(null);
    try {
      const created = await recruiter.createInterview(token, {
        role: role.trim(),
        jd: jd.trim(),
        criteria: filled,
        duration_s: minutes * 60,
      });
      router.push(`/interviews/${created.id}`);
    } catch (err) {
      if (!handleAuthError(err)) setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <RecruiterShell onSignOut={signOut}>
      <PageHeader title="New interview" subtitle="Parakh drafts the questions, listening points and scoring anchors from your inputs. You review the plan before inviting anyone." />
      <form onSubmit={submit} className="grid max-w-3xl gap-6">
        <div className="card space-y-5 p-6">
          <div>
            <label htmlFor="role" className="mb-1.5 block text-sm font-medium text-ink-900">Role title</label>
            <input id="role" className="field" value={role} onChange={(e) => setRole(e.target.value)} maxLength={200} required placeholder="e.g. Backend engineer" />
          </div>
          <div>
            <label htmlFor="jd" className="mb-1.5 block text-sm font-medium text-ink-900">Job description</label>
            <textarea id="jd" className="field min-h-44" value={jd} onChange={(e) => setJd(e.target.value)} maxLength={20000} required placeholder="Paste the job description. It is used as reference material only." />
            <p className="mt-1.5 text-xs text-ink-500">The interviewer may only state facts that appear here when a candidate asks about the role.</p>
          </div>
        </div>

        <fieldset className="card p-6">
          <legend className="sr-only">Criteria</legend>
          <div className="mb-4 flex items-end justify-between gap-3">
            <div>
              <h2 className="text-base">Criteria to assess</h2>
              <p className="text-sm text-ink-500">{MIN_CRITERIA} to {MAX_CRITERIA}, asked in this order and weighted equally.</p>
            </div>
            <Button type="button" variant="secondary" disabled={criteria.length >= MAX_CRITERIA} onClick={() => setCriteria([...criteria, ""])}>
              Add criterion
            </Button>
          </div>
          <ol className="space-y-3">
            {criteria.map((c, i) => (
              <li key={i} className="flex items-center gap-3">
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-brand-50 text-sm font-semibold text-brand-700" aria-hidden>{i + 1}</span>
                <input
                  aria-label={`Criterion ${i + 1}`}
                  className="field"
                  value={c}
                  maxLength={200}
                  placeholder={["API design", "Data modelling", "Debugging in production", "Testing strategy", "Caching", "Concurrency"][i]}
                  onChange={(e) => setCriteria(criteria.map((x, j) => (j === i ? e.target.value : x)))}
                />
                <Button
                  type="button"
                  variant="ghost"
                  aria-label={`Remove criterion ${i + 1}`}
                  disabled={criteria.length <= MIN_CRITERIA}
                  onClick={() => setCriteria(criteria.filter((_, j) => j !== i))}
                >
                  Remove
                </Button>
              </li>
            ))}
          </ol>
        </fieldset>

        <div className="card p-6">
          <label htmlFor="minutes" className="mb-1.5 block text-sm font-medium text-ink-900">Interview length</label>
          <div className="flex items-center gap-4">
            <input id="minutes" type="range" min={MIN_MINUTES} max={MAX_MINUTES} step={1} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} className="h-2 w-full max-w-sm cursor-pointer accent-brand-600" />
            <span className="w-20 text-sm font-medium text-ink-900">{minutes} minutes</span>
          </div>
          <p className="mt-1.5 text-xs text-ink-500">At least one minute per criterion plus 45 seconds for the opening and close.</p>
        </div>

        {problem && <Notice tone="amber">{problem}</Notice>}
        {error && <Notice title="Could not create the interview">{error}</Notice>}
        {busy && (
          <Notice tone="blue" title="Designing the interview">
            This takes up to a minute or two. Keep this page open.
          </Notice>
        )}
        <div>
          <Button type="submit" loading={busy} disabled={!!problem || !role.trim() || !jd.trim()}>
            Create interview plan
          </Button>
        </div>
      </form>
    </RecruiterShell>
  );
}
