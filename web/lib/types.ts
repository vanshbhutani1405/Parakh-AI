// Response shapes of the FastAPI `/v1` routes (api/routes.py). Kept in step with the backend by hand.

export type SessionStatus = "invited" | "active" | "completed";

export interface SessionView {
  id: string;
  status: SessionStatus;
  expires_at: string;
  consent_at: string | null;
  started_at: string | null;
  deadline_at: string | null;
  ended_at: string | null;
  end_reason: string | null;
}

export interface InterviewListItem {
  id: string;
  role: string;
  duration_s: number;
  criteria: string[];
  created_at: string;
  sessions: SessionView[];
}

export interface PlanCriterion {
  id: string;
  name: string;
  core_question: string;
  listen_for: string[];
  anchors: string[];
  fallback_probes: string[];
}

export interface Plan {
  role: string;
  duration_s: number;
  jd_facts: string[];
  criteria: PlanCriterion[];
}

export interface InterviewDetail {
  id: string;
  role: string;
  duration_s: number;
  created_at: string;
  plan: Plan;
  prompt_version: string;
  live_model: string;
  sessions: SessionView[];
}

export interface CreateInterviewBody {
  role: string;
  jd: string;
  criteria: string[];
  duration_s: number;
}

export interface Invite {
  session_id: string;
  url: string;
  expires_at: string;
}

export interface Quote {
  event_id: string;
  seq: number;
  text: string;
  start: number;
  end: number;
  before: string;
  after: string;
}

export type CriterionStatus = "assessed" | "unresolved" | "unassessed";

export interface ReportCriterion {
  criterion_id: string;
  name: string;
  status: CriterionStatus;
  score: number | null;
  pass_scores: (number | null)[];
  anchors: string[];
  rationales: string[];
  quotes: Quote[];
  flags: string[];
}

export interface Report {
  prompt_version: string;
  advisory: boolean;
  score: number | null;
  coverage: number;
  partial: boolean;
  criteria: ReportCriterion[];
  flags: { criterion_id: string; code: string }[];
}

export type Evaluation =
  | {
      state: "complete";
      model: string;
      prompt_version: string;
      rubric_version: string;
      transcript_hash: string;
      score: number | null;
      coverage: number | null;
      flags: { criterion_id: string; code: string }[];
      report: Report;
    }
  | { state: "pending" | "failed" | "not_started"; attempts: number; error: string | null };

export interface TranscriptTurn {
  event_id: string;
  seq: number;
  speaker: "candidate" | "agent" | null;
  kind: string;
  text: string;
  created_at: string;
}

export type Decision = "advance" | "reject";

export interface SessionReport {
  id: string;
  status: SessionStatus;
  role: string;
  duration_s: number;
  timing: { started_at: string | null; deadline_at: string | null; ended_at: string | null; end_reason: string | null };
  decision: Decision | null;
  decided_at: string | null;
  transcript: TranscriptTurn[];
  evaluation: Evaluation;
}

export interface CandidateDetails {
  role: string;
  duration_s: number;
  disclosure_version: string;
  disclosure: string[];
  status: SessionStatus;
  deadline_at: string | null;
  ended_at: string | null;
  end_reason: string | null;
}

export interface JoinResponse {
  url: string;
  token: string;
  room: string;
  identity: string;
  session_id: string;
  status: SessionStatus;
  deadline_at: string | null;
}
