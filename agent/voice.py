"""Voice pipeline: Gnani Prisma STT, LiveKit Inference LLM, Gnani Timbre TTS, stage timing.

Timing logs carry durations, counts and states only. They never carry transcript or reply text.
"""

import asyncio
import contextvars
import logging
import os
import ssl
import threading
import time
from collections.abc import AsyncIterable

from livekit import rtc
from livekit.agents import (
    DEFAULT_API_CONNECT_OPTIONS,
    Agent,
    AgentSession,
    APIConnectOptions,
    ModelSettings,
    inference,
    llm,
    metrics,
    tts,
)
from livekit.plugins import gnani, silero
from livekit.plugins.gnani import tts as gnani_tts

logger = logging.getLogger("parakh.voice")

REQUIRED_ENV = (
    "LIVEKIT_URL",
    "LIVEKIT_API_KEY",
    "LIVEKIT_API_SECRET",
    "LIVE_MODEL",
    "AGENT_NAME",
    "GNANI_API_KEY",
    "GNANI_STT_MODEL",
    "GNANI_TTS_MODEL",
    "GNANI_VOICE",
)

STT_LANGUAGE = "en-IN"
STT_MIN_SILENCE_MS = 700
STT_VAD_THRESHOLD = 0.6
"""Gnani server-side VAD threshold. The spec tunes it between 0.5 and 0.7."""
ENDPOINTING_MIN_DELAY_S = 1.0
"""Silence before a turn commits (SDK default 0.5). A thinking pause shorter than this stays one
answer instead of becoming a second turn that interrupts the reply. Every reply starts this much
later than the minimum, so keep it as low as candidates' pauses allow."""


def require_env() -> dict[str, str]:
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise RuntimeError(f"missing environment variables: {', '.join(missing)}")
    return {name: os.environ[name] for name in REQUIRED_ENV}


def _ms(start: float, end: float) -> int:
    return round((end - start) * 1000)


def _nonspace(text: str) -> int:
    return sum(1 for c in text if not c.isspace())


_reply_stats: contextvars.ContextVar[dict[str, int] | None] = contextvars.ContextVar(
    "parakh_reply_stats", default=None
)
"""Per-reply counters, inherited by the per-sentence synthesis tasks."""


_tls_context: ssl.SSLContext | None = None
_tls_lock = threading.Lock()
_tls_for_request: contextvars.ContextVar[ssl.SSLContext | None] = contextvars.ContextVar(
    "parakh_tls_for_request", default=None
)
"""Set only while a Timbre request runs, so the connect shim below touches nothing else."""


def prepare_tls() -> ssl.SSLContext:
    """Build the process-wide TLS context once and install the connect shim.

    Loading the system certificate store takes hundreds of milliseconds on Windows. asyncio does it
    synchronously on the event loop for every `wss://` connection that does not bring a context, which
    stalls audio and VAD. Call this from `prewarm()`, which runs off the event loop. Safe to repeat.
    """
    global _tls_context
    with _tls_lock:
        if _tls_context is None:
            _tls_context = ssl.create_default_context()
        _install_connect_shim()
        return _tls_context


def _install_connect_shim() -> None:
    """Make `websockets.connect` default to the shared context, only inside a Timbre request.

    The Gnani plugin calls `websockets.connect(url, ...)` with no `ssl` argument and offers no hook, so
    this is the smallest way to pass one without copying its connection code. An explicit `ssl=`
    is never overridden, and outside a Timbre request the call is unchanged.
    """
    import websockets

    real = websockets.connect
    if getattr(real, "_parakh_tls_shim", False):
        return

    def connect(*args, **kwargs):
        context = _tls_for_request.get()
        if context is not None and "ssl" not in kwargs:
            kwargs["ssl"] = context
        return real(*args, **kwargs)

    connect._parakh_tls_shim = True  # type: ignore[attr-defined]
    websockets.connect = connect


class _TimedWebSocketStream(gnani_tts.WebSocketChunkedStream):
    """One Timbre WebSocket request per sentence, logged with socket lifetime."""

    active = 0

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        cls = _TimedWebSocketStream
        cls.active += 1
        opened = time.monotonic()
        outcome = "error"
        logger.info("tts_socket_open active=%d chars=%d", cls.active, _nonspace(self._input_text))
        token = _tls_for_request.set(_tls_context)
        try:
            await super()._run(output_emitter)
            outcome = "complete"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            _tls_for_request.reset(token)
            cls.active -= 1
            stats = _reply_stats.get()
            if stats is not None and outcome == "complete":
                stats["sentences"] += 1
                stats["synth_chars"] += _nonspace(self._input_text)
            logger.info(
                "tts_socket_closed outcome=%s open_ms=%d closed_at=%.3f active=%d",
                outcome,
                _ms(opened, time.monotonic()),
                time.monotonic(),
                cls.active,
            )


class SentenceTimbreTTS(gnani.TTS):
    """Gnani TTS whose synthesize() uses the timed WebSocket stream."""

    def synthesize(
        self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS
    ) -> tts.ChunkedStream:
        return _TimedWebSocketStream(tts=self, input_text=text, conn_options=conn_options)


def build_session(env: dict[str, str], vad: silero.VAD, keyterms: list[str]) -> AgentSession:
    stt = gnani.STT(
        model=env["GNANI_STT_MODEL"],
        language=STT_LANGUAGE,
        use_streaming=True,
        min_silence_ms=STT_MIN_SILENCE_MS,
        vad_threshold=STT_VAD_THRESHOLD,
        keyterms=keyterms,
    )
    timbre = SentenceTimbreTTS(
        model=env["GNANI_TTS_MODEL"],
        voice=env["GNANI_VOICE"],
        language=STT_LANGUAGE,
        synthesize_method="websocket",
    )
    # StreamAdapter splits the reply into sentences and awaits one synthesize() per
    # sentence, in order, so at most one Timbre socket is open per reply. The plugin's
    # own stream() would synthesize only the text before the first flush.
    sentence_tts = tts.StreamAdapter(tts=timbre)
    sentence_tts.on("metrics_collected", _log_tts_metrics)

    live_llm = inference.LLM(model=env["LIVE_MODEL"])
    live_llm.on("metrics_collected", _log_llm_metrics)

    return AgentSession(
        stt=stt,
        llm=live_llm,
        tts=sentence_tts,
        vad=vad,
        turn_handling={
            "turn_detection": inference.TurnDetector(),
            "endpointing": {"min_delay": ENDPOINTING_MIN_DELAY_S},
            "preemptive_generation": {"enabled": False},
        },
    )


def _log_tts_metrics(m: metrics.TTSMetrics) -> None:
    logger.info(
        "tts_sentence ttfb_ms=%d duration_ms=%d audio_ms=%d chars=%d cancelled=%s",
        round(m.ttfb * 1000),
        round(m.duration * 1000),
        round(m.audio_duration * 1000),
        m.characters_count,
        m.cancelled,
    )


def _log_llm_metrics(m: metrics.LLMMetrics) -> None:
    logger.info(
        "llm_request ttft_ms=%d duration_ms=%d completion_tokens=%d cancelled=%s",
        round(m.ttft * 1000),
        round(m.duration * 1000),
        m.completion_tokens,
        m.cancelled,
    )


class TimedAgent(Agent):
    """Agent whose LLM and TTS nodes log stage timestamps around the SDK defaults."""

    async def llm_node(
        self,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> AsyncIterable[llm.ChatChunk | str]:
        started = time.monotonic()
        first: float | None = None
        chars = 0
        completed = False
        logger.info("llm_start at=%.3f", started)
        try:
            async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
                text = chunk if isinstance(chunk, str) else getattr(getattr(chunk, "delta", None), "content", None)
                if text:
                    if first is None:
                        first = time.monotonic()
                        logger.info("llm_first_token ms=%d", _ms(started, first))
                    chars += _nonspace(text)
                yield chunk
            completed = True
        finally:
            logger.info(
                "llm_end completed=%s total_ms=%d chars=%d",
                completed,
                _ms(started, time.monotonic()),
                chars,
            )

    async def tts_node(
        self, text: AsyncIterable[str], model_settings: ModelSettings
    ) -> AsyncIterable[rtc.AudioFrame]:
        stats = {"input_chars": 0, "synth_chars": 0, "sentences": 0}
        _reply_stats.set(stats)
        started = time.monotonic()
        first: float | None = None
        completed = False

        async def counted() -> AsyncIterable[str]:
            async for piece in text:
                stats["input_chars"] += _nonspace(piece)
                yield piece

        frames = Agent.default.tts_node(self, counted(), model_settings)
        logger.info("tts_start at=%.3f", started)
        try:
            async for frame in frames:
                if first is None:
                    first = time.monotonic()
                    logger.info("tts_first_audio ms=%d", _ms(started, first))
                yield frame
            completed = True
        finally:
            stopping = time.monotonic()
            await frames.aclose()
            logger.info(
                "tts_end completed=%s total_ms=%d cleanup_ms=%d stopped_at=%.3f "
                "sentences=%d input_chars=%d synth_chars=%d",
                completed,
                _ms(started, stopping),
                _ms(stopping, time.monotonic()),
                stopping,
                stats["sentences"],
                stats["input_chars"],
                stats["synth_chars"],
            )
