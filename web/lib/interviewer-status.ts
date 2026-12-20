// What the candidate sees under the waveform once the room is connected. No imports on purpose, so a plain
// Node test can run it.
//
// "Waiting for the interviewer to join" is only true before the agent has ever been in the room. After it
// has been seen, its absence means it left: usually because the interview just ended, otherwise because it is
// reconnecting. We check the server rather than guess, and say so.

export interface StatusInput {
  speaker: "agent" | "you" | null;
  agentPresent: boolean;
  /** The interviewer has been in the room at some point in this visit. */
  agentSeen: boolean;
  /** The server was asked after the interviewer left and the interview was not completed. */
  leftButNotCompleted: boolean;
  /** Seconds to the deadline, null until the interview clock has started. */
  remainingS: number | null;
}

export function interviewerStatus(s: StatusInput): string {
  if (s.speaker === "agent") return "The interviewer is speaking";
  if (s.speaker === "you") return "You are speaking";
  if (s.agentPresent) return s.remainingS !== null && s.remainingS <= 0 ? "The interviewer is wrapping up" : "Listening";
  if (s.agentSeen) {
    return s.leftButNotCompleted
      ? "The interviewer disconnected. Waiting for them to rejoin…"
      : "The interviewer has left. Checking whether the interview has ended…";
  }
  return "Waiting for the interviewer to join…";
}
