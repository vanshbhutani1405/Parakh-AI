"""Offline checks of the shared TLS context and the voice write timing logs. No network, no provider.

Run:  python -m unittest tests.test_voice_tls -v
"""

import asyncio
import ssl
import unittest
import unittest.mock

import websockets
from livekit.plugins.gnani import tts as gnani_tts

from agent import voice


class SharedTlsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._saved = (voice._tls_context, websockets.connect)

    def tearDown(self) -> None:
        voice._tls_context, websockets.connect = self._saved

    def reset(self) -> list:
        """Fresh state with a recording `connect` standing in for websockets'."""
        calls: list = []
        voice._tls_context = None
        websockets.connect = lambda *a, **kw: calls.append(kw) or object()
        return calls

    async def test_context_is_built_once_off_the_event_loop_and_reused(self) -> None:
        calls = self.reset()
        loop = asyncio.get_running_loop()
        seen: list[bool] = []
        real_create = ssl.create_default_context

        def create():
            try:
                asyncio.get_running_loop()
                seen.append(True)  # would mean we are on a running loop
            except RuntimeError:
                seen.append(False)
            return real_create()

        with unittest.mock.patch.object(voice.ssl, "create_default_context", side_effect=create) as made:
            first = await loop.run_in_executor(None, voice.prepare_tls)  # as prewarm does, in a worker thread
            second = await loop.run_in_executor(None, voice.prepare_tls)
        self.assertIs(first, second)
        self.assertEqual((made.call_count, seen), (1, [False]))
        self.assertTrue(getattr(websockets.connect, "_parakh_tls_shim", False))

    async def test_every_timbre_request_connects_with_the_shared_context_and_nothing_else_changes(self) -> None:
        calls = self.reset()
        context = voice.prepare_tls()
        recorded: list[object] = []

        async def fake_run(self, emitter) -> None:  # stands in for the plugin's _run, which calls websockets.connect
            websockets.connect("wss://example.invalid/api/v1/tts", additional_headers={"x": "y"})
            recorded.append(voice._tls_for_request.get())

        stream = object.__new__(voice._TimedWebSocketStream)
        stream._input_text = "Hello there."
        with unittest.mock.patch.object(gnani_tts.WebSocketChunkedStream, "_run", fake_run):
            await voice._TimedWebSocketStream._run(stream, None)
            await voice._TimedWebSocketStream._run(stream, None)
        self.assertEqual([c.get("ssl") for c in calls], [context, context])  # reused, not rebuilt
        self.assertEqual(calls[0]["additional_headers"], {"x": "y"})  # other arguments pass through
        self.assertIsNone(voice._tls_for_request.get())  # reset after the request

    async def test_shim_leaves_other_connections_and_explicit_ssl_alone(self) -> None:
        calls = self.reset()
        voice.prepare_tls()
        websockets.connect("wss://other.invalid/stt")  # not a Timbre request: no context injected
        other = ssl.create_default_context()
        token = voice._tls_for_request.set(voice._tls_context)
        try:
            websockets.connect("wss://x.invalid", ssl=other)
        finally:
            voice._tls_for_request.reset(token)
        self.assertNotIn("ssl", calls[0])
        self.assertIs(calls[1]["ssl"], other)

    async def test_installing_twice_does_not_stack_shims(self) -> None:
        self.reset()
        voice.prepare_tls()
        first = websockets.connect
        voice.prepare_tls()
        self.assertIs(websockets.connect, first)
