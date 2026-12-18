# Parakh AI

AI voice technical screen. The locked specification is [FINAL_ARCHITECTURE.md](FINAL_ARCHITECTURE.md).

## Setup

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.lock
Copy-Item .env.example .env
```

Fill in the secrets in `.env`. Never commit it.

## Engineering notes

### Gnani TTS streaming limitation (livekit-plugins-gnani 1.9.6)

Found by reading the installed source in `livekit/plugins/gnani/tts.py`. This has not yet been tested against the live API.

- `TTS.stream()` returns `SynthesizeStream`. It buffers all pushed text until the first flush, sends that text as one WebSocket request, and then stops reading input. Any text pushed after the first flush is never synthesized. AgentSession uses `stream()` by default when the TTS reports `streaming=True`, which this plugin does.
- `TTS.synthesize(text)` with `synthesize_method="websocket"` returns `WebSocketChunkedStream`. It opens one WebSocket per call and sends one complete request, which matches Timbre's one-request-per-connection model.
- **Phase 1 must investigate sentence-level synthesis using the installed SDK** (one sentence per `synthesize()` call) and confirm that no LLM text is dropped. No workaround has been implemented.

### Interrupted synthesis cancellation (source reading, unverified live)

- The plugin sends no cancel message to Gnani. Interruption relies on the LiveKit base classes: `ChunkedStream.aclose()` and `SynthesizeStream.aclose()` call `aio.cancel_and_wait()` on the running task.
- Cancellation raises `CancelledError` inside the `async for msg in ws` loop. The plugin's `except Exception` handlers do not catch it, so it propagates and the `async with websockets.connect(...)` block closes the socket. This matches the spec's "cancel by closing the socket on barge-in".
- The close handshake uses `close_timeout=10`, so a slow server close may hold the connection for up to 10 seconds. That counts against Gnani's 20-connection account limit.
- Phase 1 must confirm with a live barge-in that playout stops promptly, that late audio chunks are discarded, and that the socket is released.

### Voice not verified

`GNANI_VOICE=Pranav` is the plugin's default voice for `timbre-v2.5`. **Whether it is enabled on this account as an English voice is unverified.** Confirm it with a live synthesis call in Phase 1.
