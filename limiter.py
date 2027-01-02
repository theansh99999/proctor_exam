"""
limiter.py
----------
Shared rate limiter for every router.

Two things were wrong for a deployed product:

1. The key was always request.client.host. Behind a proxy (Render, a load
   balancer, nginx) that is the proxy's address, so every user shared one
   budget and a class of 30 candidates would exhaust it in seconds. The key now
   uses the first address in X-Forwarded-For when RATE_LIMIT_TRUST_FORWARDED is
   on, and the socket address otherwise. Only turn it on when a proxy you
   control sits in front of the app; a client can otherwise spoof the header.

2. The limit was hardcoded at 200/minute with no way to raise it. It is now
   RATE_LIMIT_DEFAULT, and RATE_LIMIT_ENABLED turns the limiter off (tests and
   load tests do this).
"""
import os

from slowapi import Limiter
from slowapi.util import get_remote_address


def _truthy(value: str, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


IS_TESTING = bool(os.getenv("TESTING", ""))
IS_PRODUCTION = (os.getenv("ENVIRONMENT", "development") or "").strip().lower() == "production"

ENABLED = _truthy(os.getenv("RATE_LIMIT_ENABLED"), not IS_TESTING)
DEFAULT_LIMIT = (os.getenv("RATE_LIMIT_DEFAULT") or "200/minute").strip()
TRUST_FORWARDED = _truthy(os.getenv("RATE_LIMIT_TRUST_FORWARDED"), IS_PRODUCTION)


def client_key(request) -> str:
    """Identify the caller: the first forwarded address behind a trusted proxy."""
    if TRUST_FORWARDED:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
    return get_remote_address(request)


# Where the buckets live. In memory they are per process, so four workers mean
# four times the limit; production should point this at Redis. core/runtime_checks
# refuses to start a multi-instance production deploy without it.
STORAGE_URI = (os.getenv("RATE_LIMIT_STORAGE_URI")
               or (os.getenv("REDIS_URL") if IS_PRODUCTION else "")
               or "").strip()

def user_key(request) -> str:
    """Identify the caller by user when there is one, else by client.

    Exam writes are per candidate, not per address: a class behind one campus
    NAT must not share a budget, and one script must not get 200/minute.
    """
    try:
        token = request.cookies.get("access_token") or request.headers.get("authorization") or ""
        if token.startswith("Bearer "):
            token = token[7:]
        if token:
            from auth import decode_token_claims
            claims = decode_token_claims(token)
            if claims and claims.get("sub"):
                return f"user:{claims['sub']}"
    except Exception:
        pass
    return client_key(request)


limiter = Limiter(
    key_func=client_key,
    default_limits=[DEFAULT_LIMIT],
    enabled=ENABLED,
    storage_uri=STORAGE_URI or "memory://",
)
