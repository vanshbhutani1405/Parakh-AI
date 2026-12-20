"""InterviewRun integration (Director + store, fake voice and interviewer) and event reconstruction.

Uses the same per-test database as tests/test_store.py: temporary SQLite by default, or a
throwaway schema in TEST_DATABASE_URL. No LiveKit, model or speech provider is involved.

Run:  python -m unittest tests.test_recovery -v
"""

import asyncio
import random
import unittest
from collections.abc import Awaitable
from unittest import mock

from sqlalchemy import update

from agent import director as d
from agent import recovery
from agent.director import EndReason, Phase
from agent.recovery import (
    CUT_OFF_TEXT,
    InconsistentHistory,
    REMINDER_TEXT,
    InterviewRun,
    ReplyStatus,
    SessionState,
    rebuild,
    restore,
    restore_or_rebuild,
)
from core import store
from core.db import sessions
from tests import test_store as ts

T0 = ts.T0


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


class FakeVoice:
    """Records what would be spoken. Outcomes default to fully delivered."""

    def __init__(self) -> None:
        self.said: list[str] = []
        self.outcomes: list[ReplyStatus] = []
        self.cancelled = 0
        self.closed = False

    def speak(self, text: str) -> Awaitable[tuple[ReplyStatus, str]]:
        self.said.append(text)
        status = self.outcomes.pop(0) if self.outcomes else ReplyStatus.DELIVERED

        async def outcome() -> tuple[ReplyStatus, str]:
            return status, text if status is ReplyStatus.DELIVERED else text[:12]

        return outcome()

    def cancel(self) -> None:
        self.cancelled += 1

    def close(self) -> None:
        self.closed = True


class ScriptedInterviewer:
    def __init__(self, *replies: str | Exception) -> None:
        self.replies = list(replies)
        self.calls = 0

    async def __call__(self, instructions: str, rendered: str) -> str:
        self.calls += 1
        reply = self.replies.pop(0) if self.replies else "advance: Thanks."
        if isinstance(reply, Exception):
            raise reply
        return reply


class RunCase(ts.StoreCase):
    async def open(self, owner: str = "agent-a", interviewer: ScriptedInterviewer | None = None,
                   voice: FakeVoice | None = None) -> InterviewRun:
        self.clock = getattr(self, "clock", Clock())
        run = await InterviewRun.open(
            self.db, self.sid, owner, voice or FakeVoice(), interviewer or ScriptedInterviewer(), self.clock
        )
        await run.settled()
        return run

    async def answer(self, run: InterviewRun, turn_id: str, text: str = "an answer", after_s: float = 10.0) -> None:
        self.clock.now += after_s
        await run.on_answer(turn_id, text)
        await run.settled()

    async def history(self) -> list[store.EventRecord]:
        return await store.list_events(self.db, self.sid)

    async def assert_rebuild_matches(self) -> SessionState:
        record = await store.get_session(self.db, self.sid)
        rebuilt = rebuild(self.plan, await self.history())
        self.assertEqual(rebuilt, restore(record))
        return rebuilt


class InterviewRunTest(RunCase):
    async def test_fresh_session_starts_clock_and_speaks_greeting(self) -> None:
        run = await self.open()
        record = await store.get_session(self.db, self.sid)
        self.assertEqual((record.status, record.owner, record.deadline_at), ("active", "agent-a", ts.to_datetime(T0 + 600)))
        self.assertEqual(run.voice.said, [d.GREETING_TEXT])
        self.assertEqual([e.kind for e in await self.history()], ["ownership", "session_started", "reply_planned", "playout"])
        self.assertIsNone(run.state.pending_reply)
        await self.assert_rebuild_matches()

    async def test_turns_progress_through_director_and_persist(self) -> None:
        interviewer = ScriptedInterviewer(
            "advance: Great, let us begin.", "probe: Thanks. How did you measure that?", "advance: Thanks."
        )
        run = await self.open(interviewer=interviewer)
        await self.answer(run, "t1", "yes ready")
        await self.answer(run, "t2", "lists are mutable")
        await self.answer(run, "t3", "I measured it")
        self.assertEqual(run.voice.said[1], "Tell me about python.")
        self.assertEqual(run.voice.said[2], "Thanks. How did you measure that?")
        self.assertEqual(run.voice.said[3], "Thanks. Tell me about caching.")
        s = restore(await store.get_session(self.db, self.sid)).director
        self.assertEqual(s.delivered_question_ids, ("python:core", "caching:core"))
        self.assertEqual(s.probe_counts, {"python": 1})
        kinds = [e.kind for e in await self.history()]
        self.assertEqual(kinds.count("answer"), 3)
        self.assertEqual(kinds.count("reply_planned"), 4)
        self.assertEqual(kinds.count("playout"), 4)
        await self.assert_rebuild_matches()

    async def test_duplicate_answer_gets_no_second_reply(self) -> None:
        run = await self.open()
        await self.answer(run, "t1")
        before = (len(run.voice.said), run.state, len(await self.history()))
        await self.answer(run, "t1")
        self.assertEqual((len(run.voice.said), run.state, len(await self.history())), before)
        self.assertEqual(run.interviewer.calls, 1)

    async def test_interrupted_reply_records_planned_and_spoken_separately(self) -> None:
        voice = FakeVoice()
        run = await self.open(voice=voice)
        voice.outcomes.append(ReplyStatus.INTERRUPTED)
        await self.answer(run, "t1")
        events = await self.history()
        planned = [e for e in events if e.kind == "reply_planned"][-1]
        played = [e for e in events if e.kind == "playout"][-1]
        self.assertEqual(planned.text, "Tell me about python.")
        self.assertEqual((played.text, played.payload["status"]), ("Tell me abou", "interrupted"))
        self.assertEqual(run.state.pending_reply.status, ReplyStatus.INTERRUPTED)
        await self.assert_rebuild_matches()

    async def test_interviewer_failure_uses_fallback_and_replays(self) -> None:
        run = await self.open(interviewer=ScriptedInterviewer("advance: Ok.", TimeoutError(), "not a valid prefix"))
        await self.answer(run, "t1")
        await self.answer(run, "t2")
        await self.answer(run, "t3")
        self.assertEqual(run.voice.said[2], "Tell me about caching.")
        self.assertEqual(run.voice.said[3], "Tell me about testing.")
        await self.assert_rebuild_matches()

    async def test_stop_request_ends_before_next_output(self) -> None:
        run = await self.open()
        await self.answer(run, "t1")
        async with self.db.begin() as conn:
            await conn.execute(update(sessions).where(sessions.c.id == self.sid).values(stop_requested=True))
        said = len(run.voice.said)
        await self.answer(run, "t2")
        record = await store.get_session(self.db, self.sid)
        self.assertEqual((record.status, record.end_reason), ("completed", "stopped"))
        self.assertEqual(len(run.voice.said), said)
        self.assertTrue(run.voice.closed and run.stopped)
        await self.assert_rebuild_matches()


class TimingLogTest(RunCase):
    async def test_writes_and_the_reply_path_session_read_log_durations_only(self) -> None:
        run = await self.open()
        with self.assertLogs("parakh.recovery", "INFO") as logs:
            await self.answer(run, "t1", "SECRET_ANSWER_TEXT")
        text = "\n".join(logs.output)
        self.assertRegex(text, r"db_write kind=answer write_ms=\d+")
        self.assertRegex(text, r"db_write kind=reply_planned write_ms=\d+")
        self.assertRegex(text, r"db_get_session get_session_ms=\d+")
        self.assertNotIn("SECRET_ANSWER_TEXT", text)
        self.assertNotIn(str(self.sid), text)


class OwnershipLossTest(RunCase):
    async def test_superseded_agent_stops_output(self) -> None:
        old = await self.open("agent-a")
        new = await self.open("agent-b")
        said = len(old.voice.said)
        await self.answer(old, "t1")
        self.assertTrue(old.stopped and old.voice.closed)
        self.assertEqual(len(old.voice.said), said)
        await self.answer(new, "t1")
        self.assertEqual(new.voice.said[-1], "Tell me about python.")
        self.assertEqual((await store.get_session(self.db, self.sid)).owner, "agent-b")


class TerminationTest(RunCase):
    async def test_deadline_ends_session_during_silence(self) -> None:
        run = await self.open()
        await self.answer(run, "t1")
        self.clock.now = T0 + 600
        await asyncio.wait_for(run.run_clock(), 5)
        record = await store.get_session(self.db, self.sid)
        self.assertEqual((record.status, record.end_reason), ("completed", "deadline"))
        self.assertGreaterEqual(run.voice.cancelled, 1)
        self.assertEqual(record.deadline_at, ts.to_datetime(T0 + 600))
        await self.answer(run, "late")
        self.assertNotIn("late", [e.turn_id for e in await self.history()])
        await self.assert_rebuild_matches()

    async def test_clock_polls_persisted_stop_request_during_silence(self) -> None:
        run = await self.open()
        await store.request_stop(self.db, self.sid)
        await asyncio.wait_for(run.run_clock(), 10)
        record = await store.get_session(self.db, self.sid)
        self.assertEqual((record.status, record.end_reason), ("completed", "stopped"))
        self.assertGreaterEqual(run.voice.cancelled, 1)

    async def test_closing_reserve_then_completion(self) -> None:
        run = await self.open()
        for i in range(4):
            await self.answer(run, f"t{i}")
        self.assertEqual(run.voice.said[-1], f"Thanks. {d.CANDIDATE_QA_TEXT}")
        run.interviewer.replies.append("close: Thank you.")
        await self.answer(run, "t5")
        record = await store.get_session(self.db, self.sid)
        self.assertEqual(run.voice.said[-1], d.CLOSING_TEXT)
        self.assertEqual((record.status, record.end_reason), ("completed", "completed"))
        rebuilt = await self.assert_rebuild_matches()
        self.assertEqual(rebuilt.director.end_reason, EndReason.COMPLETED)


class RestartTest(RunCase):
    async def test_answer_committed_without_reply_is_replied_once(self) -> None:
        run = await self.open("agent-a")
        await store.append_event(self.db, self.sid, "agent-a", run.version, ts.answer_event("t1", "hi"), run.state)
        replacement = await self.open("agent-b")
        self.assertEqual(replacement.voice.said, ["Tell me about python."])
        third = await self.open("agent-c")
        self.assertEqual(third.voice.said, [f"{CUT_OFF_TEXT} Could you please repeat your last answer?"])
        plans = [e for e in await self.history() if e.kind == "reply_planned" and e.payload["trigger"] == "turn"]
        self.assertEqual(len(plans), 1)
        await self.assert_rebuild_matches()

    async def test_interrupted_question_is_repeated_without_progressing(self) -> None:
        voice = FakeVoice()
        run = await self.open("agent-a", voice=voice)
        voice.outcomes.append(ReplyStatus.INTERRUPTED)
        await self.answer(run, "t1")
        before = run.state.director
        replacement = await self.open("agent-b")
        self.assertEqual(replacement.voice.said, [f"{CUT_OFF_TEXT} Tell me about python."])
        after = restore(await store.get_session(self.db, self.sid)).director
        self.assertEqual((after.delivered_question_ids, after.probe_counts, after.criterion_index),
                         (before.delivered_question_ids, before.probe_counts, before.criterion_index))
        self.assertEqual(after.deadline_at, T0 + 600)
        await self.assert_rebuild_matches()

    async def test_corrupt_snapshot_is_rebuilt_from_events(self) -> None:
        run = await self.open()
        await self.answer(run, "t1")
        expected = run.state
        async with self.db.begin() as conn:
            await conn.execute(update(sessions).where(sessions.c.id == self.sid).values(snapshot={"broken": True}))
        record = await store.get_session(self.db, self.sid)
        self.assertEqual(restore_or_rebuild(record, self.plan, await self.history()), expected)


class RebuildTest(RunCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clock = Clock()
        run = await self.open(interviewer=ScriptedInterviewer("advance: Ok.", "probe: Thanks. Why?", "advance: Ok."))
        await self.answer(run, "t1")
        await self.answer(run, "t2")
        await self.answer(run, "t3")
        self.events = await self.history()
        self.expected = run.state

    def test_order_and_exact_duplicates_do_not_matter(self) -> None:
        shuffled = self.events + self.events[2:5]
        random.Random(7).shuffle(shuffled)
        self.assertEqual(rebuild(self.plan, shuffled), self.expected)
        self.assertEqual(self.expected.director.probe_counts, {"python": 1})
        self.assertEqual(self.expected.director.deadline_at, T0 + 600)

    def test_conflicting_duplicate_is_rejected(self) -> None:
        bad = self.events[3].model_copy(update={"text": "something else"})
        with self.assertRaises(InconsistentHistory):
            rebuild(self.plan, [*self.events, bad])

    def test_gap_is_rejected(self) -> None:
        with self.assertRaises(InconsistentHistory):
            rebuild(self.plan, self.events[:4] + self.events[5:])

    def test_missing_start_is_rejected(self) -> None:
        renumbered = [e.model_copy(update={"seq": i}) for i, e in enumerate((e for e in self.events if e.kind != "session_started"), 1)]
        with self.assertRaises(InconsistentHistory):
            rebuild(self.plan, renumbered)

    def test_tampered_decision_is_rejected(self) -> None:
        events = list(self.events)
        i = next(i for i, e in enumerate(events) if e.kind == "reply_planned" and e.payload["action"] == "probe")
        events[i] = events[i].model_copy(update={"payload": {**events[i].payload, "action": "advance"}})
        with self.assertRaises(InconsistentHistory):
            rebuild(self.plan, events)

    def test_deadline_that_does_not_follow_from_plan_is_rejected(self) -> None:
        events = list(self.events)
        events[1] = events[1].model_copy(update={"payload": {**events[1].payload, "deadline_at": ts.to_datetime(T0 + 900).isoformat()}})
        with self.assertRaises(InconsistentHistory):
            rebuild(self.plan, events)

    def test_playout_for_unknown_reply_is_rejected(self) -> None:
        events = list(self.events)
        i = next(i for i, e in enumerate(events) if e.kind == "playout")
        events[i] = events[i].model_copy(update={"payload": {**events[i].payload, "reply_id": "nope"}})
        with self.assertRaises(InconsistentHistory):
            rebuild(self.plan, events)

    def test_reply_to_unknown_answer_is_rejected(self) -> None:
        events = list(self.events)
        i = next(i for i, e in enumerate(events) if e.kind == "reply_planned" and e.payload["trigger"] == "turn")
        events[i] = events[i].model_copy(update={"payload": {**events[i].payload, "turn_seq": 99}})
        with self.assertRaises(InconsistentHistory):
            rebuild(self.plan, events)

    def test_event_after_end_is_rejected(self) -> None:
        ended = self.events[-1].model_copy(update={
            "seq": len(self.events) + 1, "event_key": "session_ended", "kind": "session_ended",
            "payload": {"end_reason": "withdrawn", "ended_at": ts.to_datetime(T0 + 100).isoformat()},
        })
        state = rebuild(self.plan, [*self.events, ended])
        self.assertEqual(state.director.phase, Phase.ENDED)
        late = ended.model_copy(update={"seq": ended.seq + 1, "event_key": "answer:late", "kind": "answer"})
        with self.assertRaises(InconsistentHistory):
            rebuild(self.plan, [*self.events, ended, late])


class GatedVoice(FakeVoice):
    """A voice whose next playouts stay open until their gate is set."""

    def __init__(self) -> None:
        super().__init__()
        self.gates: list[asyncio.Event | None] = []

    def speak(self, text: str) -> Awaitable[tuple[ReplyStatus, str]]:
        self.said.append(text)
        gate = self.gates.pop(0) if self.gates else None
        status = self.outcomes.pop(0) if self.outcomes else ReplyStatus.DELIVERED

        async def outcome() -> tuple[ReplyStatus, str]:
            if gate is not None:
                await gate.wait()
            return status, text if status is ReplyStatus.DELIVERED else text[:12]

        return outcome()


QUESTION = "Tell me about python."


class ReminderTest(RunCase):
    async def question_run(self, *replies: str | Exception, voice: FakeVoice | None = None) -> InterviewRun:
        """Greeting answered; the first core question has been delivered."""
        run = await self.open(interviewer=ScriptedInterviewer(*replies), voice=voice)
        await self.answer(run, "t1", "yes")
        self.assertEqual(run.voice.said[-1], QUESTION)
        return run

    async def wait(self, run: InterviewRun, seconds: float) -> None:
        self.clock.now += seconds
        await run._maybe_remind()
        await run.settled()

    async def reminders(self) -> list[store.EventRecord]:
        return [e for e in await self.history() if e.kind == "reply_planned" and e.payload["trigger"] == "reminder"]

    async def test_reminder_comes_after_five_seconds_of_silence_and_changes_no_interview_state(self) -> None:
        run = await self.question_run()
        before, answers = run.state.director, len(run.turns)
        await self.wait(run, 4.9)
        self.assertEqual(len(run.voice.said), 2)
        await self.wait(run, 0.2)
        self.assertEqual(run.voice.said[-1], REMINDER_TEXT)
        self.assertEqual(run.state.director, before)
        self.assertIsNone(run.state.pending_reply)
        self.assertEqual(len(run.turns), answers + 1)  # the interviewer line only, no candidate turn
        history = await self.history()
        self.assertEqual([e.kind for e in history[-2:]], ["reply_planned", "playout"])
        plan = history[-2].payload
        self.assertEqual((plan["trigger"], plan["action"], plan["question_id"]), ("reminder", None, None))
        self.assertEqual([e.kind for e in history].count("answer"), 1)
        await self.assert_rebuild_matches()

    async def test_second_reminder_repeats_the_question_once_and_then_stops(self) -> None:
        run = await self.question_run()
        before = run.state.director
        await self.wait(run, 5.1)
        await self.wait(run, 5.1)
        self.assertEqual(run.voice.said[-2:], [REMINDER_TEXT, QUESTION])
        self.assertEqual((await self.reminders())[-1].payload["question_id"], "python:core")
        spoken = len(run.voice.said)
        for _ in range(5):
            await self.wait(run, 60)
        self.assertEqual(len(run.voice.said), spoken)
        self.assertEqual(len(await self.reminders()), 2)
        self.assertEqual(run.state.director, before)
        await self.assert_rebuild_matches()

    async def test_greeting_gets_the_same_two_stage_reminder(self) -> None:
        run = await self.open()
        await self.wait(run, 5.1)
        await self.wait(run, 5.1)
        self.assertEqual(run.voice.said[1:], [REMINDER_TEXT, "Are you ready to begin?"])
        self.assertEqual(run.state.director.phase, Phase.GREETING)

    async def test_speech_cancels_the_timer_and_silence_after_it_restarts_the_count(self) -> None:
        run = await self.question_run()
        await self.wait(run, 4.0)
        run.on_user_state("speaking")
        await self.wait(run, 30)
        self.assertEqual(len(run.voice.said), 2)
        run.on_user_state("listening")
        await self.wait(run, 7.9)  # 3 s grace for the transcript, then 5 s of silence
        self.assertEqual(len(run.voice.said), 2)
        await self.wait(run, 0.2)
        self.assertEqual(run.voice.said[-1], REMINDER_TEXT)

    async def test_post_speech_grace_makes_the_reminder_about_eight_seconds_after_speech_ends(self) -> None:
        # Without candidate speech the reminder stays at five seconds (see the first reminder test above).
        run = await self.question_run()
        run.on_user_state("speaking")
        run.on_user_state("listening")
        await self.wait(run, 5.1)  # five seconds after speech is no longer enough
        self.assertEqual(len(run.voice.said), 2)
        await self.wait(run, 2.9)  # now about eight seconds after speech ended
        self.assertEqual(run.voice.said[-1], REMINDER_TEXT)

    async def test_transcript_committed_during_the_grace_period_prevents_the_reminder(self) -> None:
        run = await self.question_run()
        run.on_user_state("speaking")
        run.on_user_state("listening")
        await self.wait(run, 2.0)  # still inside the grace period
        await self.answer(run, "t2", "a slow answer", after_s=1.0)  # the final transcript commits
        self.assertEqual(run.voice.said[-1], "Thanks. Tell me about caching.")
        await self.wait(run, 4.0)
        self.assertNotIn(REMINDER_TEXT, run.voice.said)
        await self.wait(run, 1.2)  # the next question's own five seconds
        self.assertEqual(run.voice.said[-1], REMINDER_TEXT)

    async def test_no_timer_while_the_interviewer_is_speaking(self) -> None:
        voice, gate = GatedVoice(), asyncio.Event()
        voice.gates = [None, gate]
        run = await self.open(interviewer=ScriptedInterviewer(), voice=voice)
        self.clock.now += 10
        await run.on_answer("t1", "yes")  # the question starts playing and stays open
        self.clock.now += 60
        await run._maybe_remind()
        self.assertEqual(voice.said, [d.GREETING_TEXT, QUESTION])
        gate.set()
        await run.settled()
        await self.wait(run, 4.9)  # counted from the end of the question, not from before it
        self.assertEqual(len(voice.said), 2)
        await self.wait(run, 0.2)
        self.assertEqual(voice.said[-1], REMINDER_TEXT)

    async def test_committed_answer_clears_the_timer_and_the_next_question_starts_fresh(self) -> None:
        run = await self.question_run("advance: Thanks.")
        await self.wait(run, 5.1)
        self.assertEqual(run.voice.said[-1], REMINDER_TEXT)
        await self.answer(run, "t2", "an answer")  # reply: the next core question
        self.assertEqual(run.voice.said[-1], "Thanks. Tell me about caching.")
        spoken = len(run.voice.said)
        await self.wait(run, 3)
        self.assertEqual(len(run.voice.said), spoken)
        await self.wait(run, 2.1)
        self.assertEqual(run.voice.said[-1], REMINDER_TEXT)

    async def yes_after_reminder(self, model_reply: str | Exception) -> None:
        run = await self.question_run("advance: Ok.", model_reply)
        await self.wait(run, 5.1)
        self.assertEqual(run.voice.said[-1], REMINDER_TEXT)
        await self.answer(run, "t2", "yes please repeat")
        s = run.state.director
        self.assertEqual(run.voice.said[-1], QUESTION)
        self.assertEqual((s.criterion_index, s.delivered_question_ids, s.probe_counts), (0, ("python:core",), {}))
        await self.assert_rebuild_matches()

    async def test_yes_after_a_reminder_repeats_the_question_when_the_model_times_out(self) -> None:
        await self.yes_after_reminder(TimeoutError())

    async def test_yes_after_a_reminder_repeats_the_question_when_the_model_reply_is_unusable(self) -> None:
        await self.yes_after_reminder("hmm let me think")

    async def test_no_reminder_this_close_to_the_closing_reserve(self) -> None:
        run = await self.question_run()
        self.clock.now = T0 + 600 - 35
        await run._maybe_remind()
        await run.settled()
        self.assertEqual(len(run.voice.said), 2)

    async def test_interrupted_reminder_cannot_loop(self) -> None:
        voice = FakeVoice()
        run = await self.question_run(voice=voice)
        voice.outcomes.append(ReplyStatus.INTERRUPTED)
        await self.wait(run, 5.1)
        self.assertEqual(run.voice.said[-1], REMINDER_TEXT)
        self.assertIsNotNone(run.state.pending_reply)
        run.on_user_state("speaking")
        run.on_user_state("listening")
        await self.wait(run, 8.1)  # 3 s grace + 5 s of silence
        self.assertEqual(run.voice.said[-1], QUESTION)
        spoken = len(run.voice.said)
        for _ in range(4):
            run.on_user_state("speaking")
            run.on_user_state("listening")
            await self.wait(run, 30)
        self.assertEqual(len(run.voice.said), spoken)
        self.assertEqual(len(await self.reminders()), 2)

    async def test_reminder_with_uncertain_delivery_is_confirmed_after_a_restart_without_progressing(self) -> None:
        voice = FakeVoice()
        run = await self.question_run(voice=voice)
        before = run.state.director
        voice.outcomes.append(ReplyStatus.UNKNOWN)
        await self.wait(run, 5.1)
        replacement = await self.open("agent-b")
        self.assertEqual(replacement.voice.said, [f"{CUT_OFF_TEXT} {QUESTION}"])
        after = restore(await store.get_session(self.db, self.sid)).director
        self.assertEqual((after.criterion_index, after.delivered_question_ids, after.probe_counts, after.last_committed_turn),
                         (before.criterion_index, before.delivered_question_ids, before.probe_counts, before.last_committed_turn))
        await self.assert_rebuild_matches()

    async def test_run_clock_drives_the_reminder(self) -> None:
        run = await self.question_run()
        self.clock.now += 6
        with mock.patch.object(recovery, "CLOCK_INTERVAL_S", 0.01):
            task = asyncio.create_task(run.run_clock())
            for _ in range(200):
                await asyncio.sleep(0.01)
                if run.voice.said[-1] == REMINDER_TEXT:
                    break
            self.assertEqual(run.voice.said[-1], REMINDER_TEXT)
            # Set only the flag: request_stop now completes the session itself, which would race the clock's own finish.
            async with self.db.begin() as conn:
                await conn.execute(update(sessions).where(sessions.c.id == self.sid).values(stop_requested=True))
            await asyncio.wait_for(task, 5)
        self.assertEqual((await store.get_session(self.db, self.sid)).end_reason, "stopped")

    def test_last_question_is_the_final_sentence_only_when_it_asks(self) -> None:
        self.assertEqual(recovery.last_question("Thanks. How did you measure that?"), "How did you measure that?")
        self.assertIsNone(recovery.last_question("Thanks. That makes sense."))
        self.assertIsNone(recovery.last_question(""))


if __name__ == "__main__":
    unittest.main()
