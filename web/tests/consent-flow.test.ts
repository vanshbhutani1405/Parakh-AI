// Run:  npm test   (Node's built-in test runner; no extra dependencies)
import assert from "node:assert/strict";
import { test } from "node:test";
import { startAfterConsent } from "../lib/consent-flow.ts";

function harness(opts: { joinFails?: boolean; micDenied?: boolean | (() => boolean) } = {}) {
  const log: string[] = [];
  let consentPersisted = false;
  const steps = {
    join: async () => {
      log.push("join");
      if (opts.joinFails) throw new Error("409");
      consentPersisted = true; // the API commits consent before it returns
      return { token: "t" };
    },
    requestMicrophone: async () => {
      log.push(consentPersisted ? "mic:after-consent" : "mic:BEFORE-CONSENT");
      const denied = typeof opts.micDenied === "function" ? opts.micDenied() : opts.micDenied;
      if (denied) throw new DOMException("denied", "NotAllowedError");
    },
  };
  return { log, steps };
}

test("consent is persisted by join before the microphone is requested", async () => {
  const { log, steps } = harness();
  const r = await startAfterConsent(steps);
  assert.deepEqual(log, ["join", "mic:after-consent"]);
  assert.equal(r.kind, "ready");
});

test("a failed join never reaches the microphone", async () => {
  const { log, steps } = harness({ joinFails: true });
  const r = await startAfterConsent(steps);
  assert.deepEqual(log, ["join"]);
  assert.equal(r.kind, "join_failed");
});

test("microphone denial returns mic_denied, so the caller does not connect", async () => {
  const { log, steps } = harness({ micDenied: true });
  const r = await startAfterConsent(steps);
  assert.deepEqual(log, ["join", "mic:after-consent"]);
  assert.equal(r.kind, "mic_denied");
  assert.equal("join" in r, false); // no credentials are handed back to connect with
});

test("retry after denial repeats join (idempotent) then asks again, and can succeed", async () => {
  let denied = true;
  const { log, steps } = harness({ micDenied: () => denied });
  assert.equal((await startAfterConsent(steps)).kind, "mic_denied");
  denied = false;
  const retry = await startAfterConsent(steps);
  assert.equal(retry.kind, "ready");
  assert.deepEqual(log, ["join", "mic:after-consent", "join", "mic:after-consent"]);
});
