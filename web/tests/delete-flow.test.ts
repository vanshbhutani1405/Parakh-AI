import assert from "node:assert/strict";
import { test } from "node:test";
import { deleteThenRefresh } from "../lib/delete-flow.ts";

test("a successful delete reloads the list afterwards", async () => {
  const log: string[] = [];
  const r = await deleteThenRefresh({
    remove: async () => void log.push("remove"),
    reload: async () => void log.push("reload"),
    describe: String,
  });
  assert.equal(r.kind, "deleted");
  assert.deepEqual(log, ["remove", "reload"]);
});

test("a failed delete does not reload and returns the server's message", async () => {
  const log: string[] = [];
  const r = await deleteThenRefresh({
    remove: async () => {
      throw new Error("This interview has an active session.");
    },
    reload: async () => void log.push("reload"),
    describe: (e) => (e as Error).message,
  });
  assert.deepEqual(r, { kind: "failed", message: "This interview has an active session." });
  assert.deepEqual(log, []);
});

test("a reload failure after a successful delete is still a success", async () => {
  const r = await deleteThenRefresh({
    remove: async () => {},
    reload: async () => {
      throw new Error("network");
    },
    describe: String,
  });
  assert.equal(r.kind, "deleted");
});
