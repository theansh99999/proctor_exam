"""
core/ws_ticket.py
-----------------
A WebSocket handshake cannot send an Authorization header from a browser, so
the only ways to authenticate one are a cookie or something in the URL. Putting
the session token in the URL (the old `?token=`) writes a full-privilege bearer
token into Render's access log, the proxy log and browser history.

A ticket is the narrow version of that: 60 seconds, single use, only valid for
the socket, and it carries no more than the identity the socket needs. The
session token never leaves the cookie.
"""
import time
import uuid

from jose import JWTError, jwt

from core.config import SECRET_KEY, ALGORITHM
import core.cache as cache

TICKET_TTL_SECONDS = int(__import__("os").getenv("WS_TICKET_TTL_SECONDS", "60"))
_PURPOSE = "ws"
_USED_PREFIX = "ws_ticket_used:"


def issue_ticket(user) -> str:
    """Mint a single-use ticket for this user's socket handshake."""
    now = int(time.time())
    payload = {
        "sub": user.email,
        "role": getattr(user, "role", None),
        "ver": getattr(user, "token_version", 0) or 0,
        "purpose": _PURPOSE,
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + TICKET_TTL_SECONDS,
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def _mark_used(jti: str, expires_at: int) -> None:
    client = getattr(cache, "_redis_client", None)
    if client is not None and getattr(cache, "_redis_available", False):
        try:
            client.setex(f"{_USED_PREFIX}{jti}", max(1, expires_at - int(time.time())), "1")
            return
        except Exception:
            pass
    cache.cache_set(f"{_USED_PREFIX}{jti}", True, ttl_seconds=max(1, expires_at - int(time.time())))


def _already_used(jti: str) -> bool:
    client = getattr(cache, "_redis_client", None)
    if client is not None and getattr(cache, "_redis_available", False):
        try:
            return bool(client.exists(f"{_USED_PREFIX}{jti}"))
        except Exception:
            pass
    return cache.cache_get(f"{_USED_PREFIX}{jti}") is not None


def redeem_ticket(ticket: str) -> dict | None:
    """Validate a ticket and burn it. Returns its claims, or None."""
    if not ticket:
        return None
    try:
        claims = jwt.decode(ticket, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return None
    if claims.get("purpose") != _PURPOSE:
        return None
    jti = claims.get("jti")
    if not jti or _already_used(jti):
        return None
    _mark_used(jti, int(claims.get("exp") or 0))
    return claims
