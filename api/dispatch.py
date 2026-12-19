"""LiveKit side of join: idempotent room and named dispatch, and the candidate's room token."""

import asyncio
import uuid
from datetime import timedelta

from livekit import api

from core.settings import Settings

TOKEN_TTL = timedelta(minutes=15)
ROOM_EMPTY_TIMEOUT_S = 300
"""A refreshing candidate has this long to come back before the room closes."""


class LiveKitGateway:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = asyncio.Lock()
        """One process serves the API, so one lock keeps two joins from dispatching twice."""

    async def ensure_dispatch(self, room: str, session_id: uuid.UUID) -> None:
        """Create the room if needed and dispatch the named agent only if the room has none."""
        s = self.settings
        async with self._lock:
            async with api.LiveKitAPI(s.livekit_url, s.livekit_api_key, s.livekit_api_secret) as lk:
                await lk.room.create_room(api.CreateRoomRequest(name=room, empty_timeout=ROOM_EMPTY_TIMEOUT_S))
                existing = await lk.agent_dispatch.list_dispatch(room_name=room)
                if not any(d.agent_name == s.agent_name for d in existing):
                    await lk.agent_dispatch.create_dispatch(
                        api.CreateAgentDispatchRequest(agent_name=s.agent_name, room=room, metadata=str(session_id))
                    )

    def token(self, room: str, identity: str) -> str:
        """Short-lived token for one room that can publish only a microphone."""
        s = self.settings
        return (
            api.AccessToken(s.livekit_api_key, s.livekit_api_secret)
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
