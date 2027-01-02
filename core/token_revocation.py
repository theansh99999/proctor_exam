"""
core/token_revocation.py
------------------------
Two revocation paths for stateless JWTs, because "log out" and "kill every
session this user has" are different questions:

1. **Per-session** (`jti` denylist). Logout records the token's id until its
   own `exp`. The token cannot be used again even though it is still signed and
   still in the browser's history, a proxy log, or an attacker's hands.
2. **Per-user** (`users.token_version`). Every token carries the version it was
   minted with. Raising the column invalidates all of them at once: password
   change, role change, "sign out everywhere". Checked in
   `auth.get_current_user_from_token`.

The denylist lives in Redis when Redis is reachable (shared by every worker and
instance) and in a process-local dict otherwise. The fallback is deliberate: a
single-instance deployment keeps working without Redis, and the API reports
which store is in use so the difference is visible rather than silent.
"""
import time
import threading

import core.cache as cache

_PREFIX = "revoked_jti:"
_REFRESH_USED_PREFIX = "used_refresh:"

# Fallback store: jti -> expiry epoch. Bounded by the token lifetime, and
# pruned on write so it cannot grow without limit.
_local_denylist: dict = {}
_local_lock = threading.Lock()


def _redis():
    """Return the shared Redis client when it is actually usable, else None."""
    client = getattr(cache, "_redis_client", None)
    if client is not None and getattr(cache, "_redis_available", False):
        return client
    return None


def _prune_local(now: float) -> None:
    expired = [k for k, exp in _local_denylist.items() if exp <= now]
    for k in expired:
        _local_denylist.pop(k, None)


def revoke_token(jti: str, expires_at: float) -> bool:
    """Deny a single token from now until its own expiry."""
    if not jti:
        return False
    ttl = max(1, int(expires_at - time.time()))
    client = _redis()
    if client is not None:
        try:
            client.setex(f"{_PREFIX}{jti}", ttl, "1")
            return True
        except Exception:
            pass  # fall through to the local store rather than lose the logout
    with _local_lock:
        now = time.time()
        _prune_local(now)
        _local_denylist[jti] = expires_at
    return True


def is_revoked(jti: str) -> bool:
    """True when this token id has been denied."""
    if not jti:
        return False
    client = _redis()
    if client is not None:
        try:
            return bool(client.exists(f"{_PREFIX}{jti}"))
        except Exception:
            pass
    with _local_lock:
        exp = _local_denylist.get(jti)
        if exp is None:
            return False
        if exp <= time.time():
            _local_denylist.pop(jti, None)
            return False
        return True


def bump_token_version(db, user) -> int:
    """Invalidate every token ever minted for this user.

    The user's next request fails the version check and is sent back to login.
    """
    current = getattr(user, "token_version", 0) or 0
    user.token_version = current + 1
    db.add(user)
    db.commit()
    return user.token_version


def mark_refresh_used(jti: str, expires_at: float) -> bool:
    """Record a refresh token as spent, so replaying it is detectable."""
    if not jti:
        return False
    ttl = max(1, int(expires_at - time.time()))
    client = _redis()
    if client is not None:
        try:
            client.setex(f"{_REFRESH_USED_PREFIX}{jti}", ttl, "1")
            return True
        except Exception:
            pass
    with _local_lock:
        now = time.time()
        _prune_local(now)
        _local_denylist[f"{_REFRESH_USED_PREFIX}{jti}"] = expires_at
    return True


def refresh_was_used(jti: str) -> bool:
    """True when this refresh token has already been exchanged."""
    if not jti:
        return False
    client = _redis()
    if client is not None:
        try:
            return bool(client.exists(f"{_REFRESH_USED_PREFIX}{jti}"))
        except Exception:
            pass
    with _local_lock:
        exp = _local_denylist.get(f"{_REFRESH_USED_PREFIX}{jti}")
        if exp is None:
            return False
        if exp <= time.time():
            _local_denylist.pop(f"{_REFRESH_USED_PREFIX}{jti}", None)
            return False
        return True


def store_name() -> str:
    """Which store is in use: 'redis' when shared, 'memory' when per-process."""
    return "redis" if _redis() is not None else "memory"
