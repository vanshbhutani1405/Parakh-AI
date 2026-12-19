"""Recruiter bearer authentication and invite secrets."""

import hashlib
import hmac
import secrets

from fastapi import Header, HTTPException, Request

from core import store
from core.store import SessionRecord

MAX_SECRET_CHARS = 200


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value or len(value) > MAX_SECRET_CHARS:
        return None
    return value


def _unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="unauthorized", headers={"WWW-Authenticate": "Bearer"})


def new_invite_secret() -> str:
    """256 random bits, URL safe. Only its hash is stored."""
    return secrets.token_urlsafe(32)


def invite_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def require_recruiter(request: Request, authorization: str | None = Header(default=None)) -> None:
    presented = _bearer(authorization)
    expected = request.app.state.settings.recruiter_token
    if presented is None or not hmac.compare_digest(presented.encode(), expected.encode()):
        raise _unauthorized()


async def invite_session(request: Request, authorization: str | None = Header(default=None)) -> SessionRecord:
    """The session an invite bearer secret belongs to. Unknown secrets all look the same."""
    secret = _bearer(authorization)
    if secret is None:
        raise _unauthorized()
    try:
        return await store.get_session_by_invite(request.app.state.db, invite_hash(secret))
    except store.NotFound:
        raise _unauthorized() from None
