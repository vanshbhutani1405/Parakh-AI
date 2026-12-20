import type {
  CandidateDetails,
  CreateInterviewBody,
  Decision,
  InterviewDetail,
  InterviewListItem,
  Invite,
  JoinResponse,
  Plan,
  SessionReport,
} from "./types";

export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/+$/, "");

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

interface Options {
  method?: string;
  token: string;
  body?: unknown;
  signal?: AbortSignal;
}

async function request<T>(path: string, { method = "GET", token, body, signal }: Options): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}/v1${path}`, {
      method,
      headers: {
        Authorization: `Bearer ${token}`,
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      cache: "no-store",
      signal,
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError(0, "Cannot reach the Parakh API. Check your connection and that the API is running.");
  }
  if (!res.ok) {
    let detail = "";
    try {
      const j = await res.json();
      detail =
        typeof j.detail === "string"
          ? j.detail
          : Array.isArray(j.detail)
            ? j.detail.map((d: { msg?: string }) => d.msg).filter(Boolean).join("; ")
            : "";
    } catch {
      /* body was not JSON */
    }
    throw new ApiError(res.status, detail || res.statusText || "Request failed");
  }
  return (await res.json()) as T;
}

export function errorMessage(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : "Something went wrong.";
}

// Recruiter API: every call carries the recruiter bearer token the user typed in.
export const recruiter = {
  listInterviews: (token: string, signal?: AbortSignal) =>
    request<InterviewListItem[]>("/interviews", { token, signal }),
  getInterview: (token: string, id: string, signal?: AbortSignal) =>
    request<InterviewDetail>(`/interviews/${id}`, { token, signal }),
  createInterview: (token: string, body: CreateInterviewBody) =>
    request<{ id: string; plan: Plan }>("/interviews", { method: "POST", token, body }),
  deleteInterview: (token: string, id: string) =>
    request<{ deleted: boolean; sessions: number }>(`/interviews/${id}`, { method: "DELETE", token }),
  createInvite: (token: string, id: string) =>
    request<Invite>(`/interviews/${id}/invites`, { method: "POST", token }),
  getSession: (token: string, id: string, signal?: AbortSignal) =>
    request<SessionReport>(`/sessions/${id}`, { token, signal }),
  saveDecision: (token: string, id: string, decision: Decision) =>
    request<{ decision: Decision; decided_at: string }>(`/sessions/${id}/decision`, {
      method: "PUT",
      token,
      body: { decision },
    }),
};

// Candidate API: the bearer token is the invite secret from the URL fragment.
export const candidate = {
  details: (secret: string, signal?: AbortSignal) => request<CandidateDetails>("/candidate", { token: secret, signal }),
  join: (secret: string, policyVersion: string) =>
    request<JoinResponse>("/candidate/join", {
      method: "POST",
      token: secret,
      body: { consent: true, policy_version: policyVersion },
    }),
  end: (secret: string) =>
    request<{ status: string; stop_requested: boolean }>("/candidate/end", { method: "POST", token: secret }),
};
