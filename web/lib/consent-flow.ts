// The order of events after a candidate agrees. No imports on purpose, so a plain Node test can run it.
//
//   1. join: the API persists consent, then creates the room, dispatches the agent and issues a token
//   2. only after that succeeds: ask the browser for microphone permission
//   3. only if both worked: the caller connects to LiveKit
//
// Retrying repeats the same steps. The join call is idempotent on the server (consent keeps its original
// time, an existing dispatch is reused), so a retry never duplicates anything.

export type StartResult<J> =
  | { kind: "ready"; join: J }
  | { kind: "mic_denied" } // consent is saved; nothing is connected
  | { kind: "join_failed"; error: unknown }; // no consent saved by this attempt, no microphone asked

export async function startAfterConsent<J>(steps: {
  join: () => Promise<J>;
  requestMicrophone: () => Promise<void>;
}): Promise<StartResult<J>> {
  let join: J;
  try {
    join = await steps.join();
  } catch (error) {
    return { kind: "join_failed", error };
  }
  try {
    await steps.requestMicrophone();
  } catch {
    return { kind: "mic_denied" };
  }
  return { kind: "ready", join };
}
