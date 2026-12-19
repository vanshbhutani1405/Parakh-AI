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
    analyst_model: str = ""
    """Empty means the Analyst uses `live_model`."""
    eval_model: str = "openai/gpt-oss-120b"
    groq_api_key: str = Field(default="", repr=False)
    """Empty disables the Evaluator loop; evaluate jobs wait in the queue."""
    analyst_rpm: int = Field(default=20, ge=1)
    analyst_tpm: int = Field(default=20_000, ge=1)

    @classmethod
    def from_env(cls) -> "Settings":
        missing = [name for name in REQUIRED if not os.environ.get(name)]
        if missing:
            raise RuntimeError(f"missing environment variables: {', '.join(missing)}")
        values = {name.lower(): os.environ[name].strip() for name in REQUIRED}
        values["analyst_model"] = os.environ.get("ANALYST_MODEL", "").strip()
        values["groq_api_key"] = os.environ.get("GROQ_API_KEY", "").strip()
        if os.environ.get("EVAL_MODEL", "").strip():
            values["eval_model"] = os.environ["EVAL_MODEL"].strip()
        for name in ("ANALYST_RPM", "ANALYST_TPM"):
            raw = os.environ.get(name, "").strip()
            if raw:
                if not raw.isdigit() or int(raw) < 1:
                    raise RuntimeError(f"{name} must be a positive integer")
                values[name.lower()] = int(raw)
        return cls(**values)
