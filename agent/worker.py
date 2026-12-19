"""Phase 1 voice agent entrypoint: a fixed fixture interview over LiveKit.

Run locally:  python -m agent.worker dev
"""

import logging
import time

from dotenv import load_dotenv
from livekit.agents import AgentServer, AgentSession, JobContext, JobProcess, cli
from livekit.agents.llm import ChatMessage
from livekit.agents.voice import events, room_io
from livekit.plugins import silero

from agent.voice import TimedAgent, build_session, require_env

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


@server.rtc_session(agent_name=env["AGENT_NAME"])
async def entrypoint(ctx: JobContext) -> None:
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
