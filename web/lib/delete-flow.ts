// What the dashboard does when a recruiter confirms a permanent deletion. No imports on purpose, so a plain
// Node test can run it.
//
//   1. ask the API to delete (it refuses while a session is active, and rolls back on any failure)
//   2. only after it succeeds: reload the list, so the interview disappears
//   3. on failure: keep the list as it is and return the message to show

export type DeleteResult = { kind: "deleted" } | { kind: "failed"; message: string };

export async function deleteThenRefresh(steps: {
  remove: () => Promise<unknown>;
  reload: () => Promise<void>;
  describe: (error: unknown) => string;
}): Promise<DeleteResult> {
  try {
    await steps.remove();
  } catch (error) {
    return { kind: "failed", message: steps.describe(error) };
  }
  try {
    await steps.reload();
  } catch {
    /* it is deleted either way; the next load shows the true list */
  }
  return { kind: "deleted" };
}
