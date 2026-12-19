"""API settings read once from the environment. Secrets are excluded from repr and never logged."""

import os

from pydantic import BaseModel, ConfigDict, Field

REQUIRED = (
    "DATABASE_URL",
    "LIVEKIT_URL",
    "LIVEKIT_API_KEY",
    "LIVEKIT_API_SECRET",
    "LIVE_MODEL",
    "AGENT_NAME",
    "WEB_ORIGIN",
    "RECRUITER_TOKEN",
    "CONSENT_VERSION",
)


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    database_url: str = Field(repr=False)
    livekit_url: str
    livekit_api_key: str = Field(repr=False)
    livekit_api_secret: str = Field(repr=False)
    live_model: str
    agent_name: str
    web_origin: str
    recruiter_token: str = Field(repr=False)
    consent_version: str

    @classmethod
    def from_env(cls) -> "Settings":
        missing = [name for name in REQUIRED if not os.environ.get(name)]
        if missing:
            raise RuntimeError(f"missing environment variables: {', '.join(missing)}")
        return cls(**{name.lower(): os.environ[name].strip() for name in REQUIRED})
