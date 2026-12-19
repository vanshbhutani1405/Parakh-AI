"""Local-only Phase 1 voice harness: serves index.html and mints a room-scoped token.

Run:  python -m tests.harness.server   then open http://127.0.0.1:8787
LIVEKIT_API_SECRET stays in this process. The browser receives only a short-lived JWT
that can join one room and publish a microphone.
"""

import os
import secrets
from datetime import timedelta
from pathlib import Path

from aiohttp import web
from dotenv import load_dotenv
from livekit import api

load_dotenv()

HOST = "127.0.0.1"
PORT = 8787
TOKEN_TTL = timedelta(minutes=10)
INDEX = Path(__file__).with_name("index.html")


async def create_test_session() -> dict[str, str]:
    """Create a fresh room, dispatch the named agent once, return a candidate token."""
    room = f"parakh-p1-{secrets.token_hex(4)}"
    identity = f"candidate-{secrets.token_hex(4)}"
    agent_name = os.environ["AGENT_NAME"]

    async with api.LiveKitAPI() as lk:
        await lk.room.create_room(api.CreateRoomRequest(name=room, empty_timeout=120))
        # create_room adds an unnamed default dispatch, so match on the agent name.
        existing = await lk.agent_dispatch.list_dispatch(room_name=room)
        if not any(d.agent_name == agent_name for d in existing):
            await lk.agent_dispatch.create_dispatch(
                api.CreateAgentDispatchRequest(agent_name=agent_name, room=room)
            )

    token = (
        api.AccessToken()
        .with_identity(identity)
        .with_ttl(TOKEN_TTL)
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
                can_publish_sources=["microphone"],
            )
        )
        .to_jwt()
    )
    return {"url": os.environ["LIVEKIT_URL"], "token": token, "room": room}


async def index(_: web.Request) -> web.FileResponse:
    return web.FileResponse(INDEX)


async def session(_: web.Request) -> web.Response:
    return web.json_response(await create_test_session())


def main() -> None:
    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_post("/session", session)
    web.run_app(app, host=HOST, port=PORT)


if __name__ == "__main__":
    main()
