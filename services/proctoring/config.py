"""
services/proctoring/config.py
-----------------------------
Runtime configuration for the proctoring service.

Two settings decide how everything else behaves:

1. PROCTORING_MODE
   embedded (default) - the service runs in the main application process,
   mounted as a sub-application at PROCTORING_MOUNT_PATH. Nothing is deployed
   separately.
   remote - the main application stops mounting the service and talks to
   PROCTORING_BASE_URL over HTTP instead.

2. PROCTORING_BUS_BACKEND
   auto (default) - Redis pub/sub when REDIS_URL is configured and reachable,
   the in-process bus otherwise.
   memory - always in-process.
   redis - Redis pub/sub only; falls back to the in-process bus when Redis
   cannot be reached.

Values are read on each call rather than at import so a test or a caller can
switch mode without reloading modules.
"""
import os

EMBEDDED = "embedded"
REMOTE = "remote"

BUS_AUTO = "auto"
BUS_MEMORY = "memory"
BUS_REDIS = "redis"

DEFAULT_MOUNT_PATH = "/proctoring"
DEFAULT_BASE_URL = "http://127.0.0.1:10000/proctoring"
DEFAULT_EVENTS_CHANNEL = "proctoring:events"
DEFAULT_REQUEST_TIMEOUT = 5.0


def proctoring_mode() -> str:
    """Return 'embedded' or 'remote'."""
    mode = (os.getenv("PROCTORING_MODE") or EMBEDDED).strip().lower()
    return REMOTE if mode == REMOTE else EMBEDDED


def is_embedded() -> bool:
    return proctoring_mode() == EMBEDDED


def is_remote() -> bool:
    return proctoring_mode() == REMOTE


def base_url() -> str:
    """Base URL of a remote proctoring service (no trailing slash)."""
    return (os.getenv("PROCTORING_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")


def mount_path() -> str:
    """Path the embedded service is mounted on (no trailing slash)."""
    path = (os.getenv("PROCTORING_MOUNT_PATH") or DEFAULT_MOUNT_PATH).strip()
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/") or DEFAULT_MOUNT_PATH


def events_channel() -> str:
    return (os.getenv("PROCTORING_EVENTS_CHANNEL") or DEFAULT_EVENTS_CHANNEL).strip()


def request_timeout() -> float:
    raw = os.getenv("PROCTORING_REQUEST_TIMEOUT")
    try:
        return float(raw) if raw else DEFAULT_REQUEST_TIMEOUT
    except (TypeError, ValueError):
        return DEFAULT_REQUEST_TIMEOUT


def bus_backend() -> str:
    """Resolve PROCTORING_BUS_BACKEND into 'memory' or 'redis'."""
    configured = (os.getenv("PROCTORING_BUS_BACKEND") or BUS_AUTO).strip().lower()
    if configured == BUS_MEMORY:
        return BUS_MEMORY
    if configured == BUS_REDIS:
        return BUS_REDIS
    # auto: use Redis only when it is actually configured, and never during
    # tests, which must not depend on a live broker.
    if os.getenv("TESTING", ""):
        return BUS_MEMORY
    redis_url = (os.getenv("REDIS_URL") or "").strip()
    cache_enabled = (os.getenv("CACHE_ENABLED", "true") or "true").strip().lower()
    if redis_url and cache_enabled not in ("false", "0", "no"):
        return BUS_REDIS
    return BUS_MEMORY
