import type { SessionView } from "./types";

const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export const fmtDate = (iso: string | null) => (iso ? date.format(new Date(iso)) : "—");
export const fmtDateTime = (iso: string | null) => (iso ? dateTime.format(new Date(iso)) : "—");
export const fmtMinutes = (s: number) => `${Math.round(s / 60)} min`;

export function fmtClock(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export type SessionLabel = "Invited" | "Expired" | "In progress" | "Completed";

/** Display status of a session: an unused invite past its expiry reads as expired. */
export function sessionLabel(s: SessionView): SessionLabel {
  if (s.status === "completed") return "Completed";
  if (s.status === "active") return "In progress";
  return new Date(s.expires_at).getTime() <= Date.now() ? "Expired" : "Invited";
}

export const FLAG_TEXT: Record<string, string> = {
  invalid_quote: "A cited quote could not be verified in the transcript, so that score was discarded.",
  unsupported: "The score had no supporting quote, so it was discarded.",
  anchor_mismatch: "The score and the chosen anchor did not match, so it was discarded.",
  claim_hypothetical: "The evidence was hypothetical (what the candidate would do), not experience.",
  claim_negated: "The evidence was negated, so it was not credited.",
  claim_other_person: "The evidence described someone else's work.",
  claim_retracted: "The candidate retracted or corrected the evidence.",
  claim_none: "No usable claim was found.",
  context_cue: "Negation or conditional wording appears near a quote. Check the context.",
  no_score: "This evaluation found no demonstrated evidence.",
  score_mismatch: "The two evaluations differed by a point; the mean is shown.",
  disagreement: "The two evaluations disagreed by more than a point.",
  one_pass_unscored: "Only one evaluation could score this criterion.",
  insufficient_evidence: "There was not enough evidence to score this criterion.",
  no_candidate_answers: "The candidate gave no answers to evaluate.",
};
export const flagText = (code: string) => FLAG_TEXT[code] ?? code.replace(/_/g, " ");
