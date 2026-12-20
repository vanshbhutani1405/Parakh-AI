"""Voice agent entrypoint.

A dispatch whose metadata is a session ID runs that persisted interview: the agent takes
ownership, starts or restores the Director, and persists every turn (agent/recovery.py).
A dispatch without metadata runs the Phase 1 fixture interview, unchanged.

Run locally:  python -m agent.worker dev
"""

import asyncio
import logging
import time
import uuid

from dotenv import load_dotenv
from livekit.agents import AgentServer, AgentSession, JobContext, JobProcess, cli, llm
from livekit.agents.llm import ChatMessage, StopResponse
from livekit.agents.voice import SpeechHandle, events, room_io
from livekit.plugins import silero

from agent.recovery import InterviewRun, ReplyStatus
from agent.voice import TimedAgent, build_session, prepare_tls, require_env
from core import store
from core.db import make_engine
from core.prompts import INTERVIEWER_INSTRUCTIONS

load_dotenv()
logger = logging.getLogger("parakh.worker")

FIXTURE_OPENING = (
    "Welcome to Parakh. I am an AI interviewer, and this is a short practice technical screen. "
    "Let's start with Python. What is the difference between a list and a tuple?"
)

FIXTURE_INSTRUCTIONS = """You are the interviewer in a short spoken technical screen for a Python developer.
Your words are converted to speech, so reply in plain spoken English only: no markdown, lists, emoji or symbols, and write numbers as words.
The questions, in order:
1. What is the difference between a list and a tuple?
2. How does a Python dictionary find a key, and what makes an object usable as a key?
3. When would you use a generator instead of building a full list?
The first question has already been asked.
After each answer, give one short neutral acknowledgement of what the candidate actually said, then either ask one natural follow-up about a vague point or move on to the next question.
Ask at most one follow-up per question, and at most one question per reply. Keep each reply under three sentences.
Never give the answers, hints, scores or hiring promises.
If the candidate asks you to repeat, repeat the current question.
After the third question is answered, thank the candidate and say the recruiting team will follow up."""

FIXTURE_KEYTERMS = [
    "Python",
    "list",
    "tuple",
    "mutable",
    "immutable",
    "dictionary",
    "hash table",
    "hashable",
    "generator",
    "yield",
    "iterator",
    "lazy evaluation",
]


def prewarm(proc: JobProcess) -> None:
    proc.userdata["vad"] = silero.VAD.load()
    prepare_tls()  # certificate loading is slow; do it here, never on the event loop


env = require_env()
server = AgentServer(setup_fnc=prewarm)


def _log_session_events(session: AgentSession) -> None:
    def user_state(ev: events.UserStateChangedEvent) -> None:
        logger.info("user_state %s->%s at=%.3f", ev.old_state, ev.new_state, time.monotonic())

    def agent_state(ev: events.AgentStateChangedEvent) -> None:
        logger.info("agent_state %s->%s at=%.3f", ev.old_state, ev.new_state, time.monotonic())

    def transcribed(ev: events.UserInputTranscribedEvent) -> None:
        logger.info(
            "stt_segment final=%s words=%d at=%.3f",
            ev.is_final,
            len(ev.transcript.split()),
            time.monotonic(),
        )

    def item_added(ev: events.ConversationItemAddedEvent) -> None:
        item = ev.item
        if not isinstance(item, ChatMessage):
            return
        report = {k: round(v * 1000) for k, v in item.metrics.items() if isinstance(v, float) and not k.endswith("_at")}
        logger.info(
            "turn role=%s interrupted=%s chars=%d metrics_ms=%s",
            item.role,
            item.interrupted,
            len(item.text_content or ""),
            report,
        )

    def false_interruption(ev: events.AgentFalseInterruptionEvent) -> None:
        logger.info("false_interruption resumed=%s at=%.3f", ev.resumed, time.monotonic())

    def error(ev: events.ErrorEvent) -> None:
        logger.error("session_error source=%s error=%r", type(ev.source).__name__, ev.error)

    session.on("user_state_changed", user_state)
    session.on("agent_state_changed", agent_state)
    session.on("user_input_transcribed", transcribed)
    session.on("conversation_item_added", item_added)
    session.on("agent_false_interruption", false_interruption)
    session.on("error", error)


MAX_KEYTERMS = 200


class InterviewAgent(TimedAgent):
    """Hands each finished candidate turn to the InterviewRun. The SDK's automatic reply is
    suppressed, so the Director-validated reply is the only reply path."""

    def __init__(self) -> None:
        super().__init__(instructions=INTERVIEWER_INSTRUCTIONS)
        self.run: InterviewRun | None = None

    async def on_user_turn_completed(self, turn_ctx: llm.ChatContext, new_message: ChatMessage) -> None:
        text = (new_message.text_content or "").strip()
        if self.run is not None and text:
            await self.run.on_answer(new_message.id, text)
        raise StopResponse()


class LiveVoice:
    """The InterviewRun's view of LiveKit: speak, cancel, close."""

    def __init__(self, ctx: JobContext, session: AgentSession) -> None:
        self.ctx = ctx
        self.session = session

    def speak(self, text: str) -> asyncio.Future:
        handle = self.session.say(text, allow_interruptions=True)
        return asyncio.ensure_future(self._outcome(handle, text))

    @staticmethod
    async def _outcome(handle: SpeechHandle, text: str) -> tuple[ReplyStatus, str]:
        await handle
        spoken = " ".join(
            item.text_content or ""
            for item in handle.chat_items
            if isinstance(item, ChatMessage) and item.role == "assistant"
        ).strip()
        if handle.exception() is not None:
            return ReplyStatus.UNKNOWN, spoken
        if handle.interrupted:
            return ReplyStatus.INTERRUPTED, spoken
        return ReplyStatus.DELIVERED, spoken or text

    def cancel(self) -> None:
        try:
            self.session.interrupt(force=True)
        except RuntimeError:
            pass

    def close(self) -> None:
        self.session.shutdown(drain=False)
        self.ctx.shutdown("interview ended")


def _interviewer(live_llm: llm.LLM):
    async def ask(instructions: str, rendered: str) -> str:
        chat_ctx = llm.ChatContext.empty()
        chat_ctx.add_message(role="system", content=instructions)
        chat_ctx.add_message(role="user", content=rendered)
        parts: list[str] = []
        async with live_llm.chat(chat_ctx=chat_ctx) as stream:
            async for chunk in stream:
                if chunk.delta is not None and chunk.delta.content:
                    parts.append(chunk.delta.content)
        return "".join(parts)

    return ask


def _session_id(metadata: str) -> uuid.UUID | None:
    """Dispatch metadata carries the session ID only."""
    return uuid.UUID(metadata.strip()) if metadata and metadata.strip() else None


@server.rtc_session(agent_name=env["AGENT_NAME"])
async def entrypoint(ctx: JobContext) -> None:
    session_id = _session_id(ctx.job.metadata)
    if session_id is None:
        await _run_fixture(ctx)
    else:
        await _run_interview(ctx, session_id)


async def _run_interview(ctx: JobContext, session_id: uuid.UUID) -> None:
    db = make_engine()
    ctx.add_shutdown_callback(db.dispose)
    interview = await store.get_interview(db, (await store.get_session(db, session_id)).interview_id)
    keyterms = list(dict.fromkeys(t for c in interview.plan.criteria for t in (c.name, *c.listen_for)))
    await ctx.connect()
    participant = await ctx.wait_for_participant()
    logger.info("candidate_joined kind=%s session=%s", participant.kind, session_id)

    session = build_session(env, ctx.proc.userdata["vad"], keyterms[:MAX_KEYTERMS])
    _log_session_events(session)
    agent = InterviewAgent()
    await session.start(
        agent=agent,
        room=ctx.room,
        room_options=room_io.RoomOptions(participant_identity=participant.identity),
        record=False,
    )
    run = await InterviewRun.open(
        db, session_id, owner=ctx.job.id, voice=LiveVoice(ctx, session), interviewer=_interviewer(session.llm)
    )
    agent.run = run
    session.on("user_state_changed", lambda ev: run.on_user_state(ev.new_state))
    clock = asyncio.create_task(run.run_clock())

    async def stop_clock() -> None:
        clock.cancel()

    ctx.add_shutdown_callback(stop_clock)


async def _run_fixture(ctx: JobContext) -> None:
    await ctx.connect()
    participant = await ctx.wait_for_participant()
    logger.info("candidate_joined kind=%s", participant.kind)

    session = build_session(env, ctx.proc.userdata["vad"], FIXTURE_KEYTERMS)
    _log_session_events(session)
    await session.start(
        agent=TimedAgent(instructions=FIXTURE_INSTRUCTIONS),
        room=ctx.room,
        room_options=room_io.RoomOptions(participant_identity=participant.identity),
        record=False,
    )
    session.say(FIXTURE_OPENING)


if __name__ == "__main__":
    cli.run_app(server)
