import assert from "node:assert/strict";
import { test } from "node:test";
import { interviewerStatus, type StatusInput } from "../lib/interviewer-status.ts";

const base: StatusInput = { speaker: null, agentPresent: false, agentSeen: false, leftButNotCompleted: false, remainingS: 300 };

test("joining is shown only before the interviewer has ever been present", () => {
  assert.equal(interviewerStatus(base), "Waiting for the interviewer to join…");
  for (const seen of [{ agentSeen: true }, { agentSeen: true, leftButNotCompleted: true }]) {
    assert.doesNotMatch(interviewerStatus({ ...base, ...seen }), /to join/);
  }
});

test("after the interviewer leaves it checks the server first, then says it is rejoining", () => {
  assert.match(interviewerStatus({ ...base, agentSeen: true }), /Checking whether the interview has ended/);
  assert.match(interviewerStatus({ ...base, agentSeen: true, leftButNotCompleted: true }), /rejoin/);
});

test("at the deadline a present interviewer is wrapping up, not listening", () => {
  assert.equal(interviewerStatus({ ...base, agentPresent: true, agentSeen: true, remainingS: 0 }), "The interviewer is wrapping up");
  assert.equal(interviewerStatus({ ...base, agentPresent: true, agentSeen: true }), "Listening");
});

test("speaking states win", () => {
  assert.equal(interviewerStatus({ ...base, speaker: "agent", agentPresent: true }), "The interviewer is speaking");
  assert.equal(interviewerStatus({ ...base, speaker: "you", agentSeen: true }), "You are speaking");
});
