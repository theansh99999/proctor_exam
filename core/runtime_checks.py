"""
core/runtime_checks.py
----------------------
The audit's point about the deployment was not that one process is wrong. It
was that the app *claims* to be horizontally scaled while several pieces of
state only exist inside one process, and every one of them degrades silently:

| state                    | where                      | what happens with 2 instances |
|--------------------------|----------------------------|-------------------------------|
| rate limit buckets       | limiter.py                 | limits multiply by instance count |
| maintenance flag cache   | core/maintenance.py        | the other worker serves for the TTL |
| teacher WebSocket registry| ws_manager.py             | a teacher sees only their own instance's candidates |
| proctoring bus           | services/proctoring/bus.py | falls back to in-process delivery, silently |
| uploaded files           | UPLOAD_DIR                 | a file uploaded on A 404s on B |
| background worker        | modules/background/worker.py| two workers double-run jobs |

`validate_runtime()` runs at startup and makes the choice explicit: in
production, either the shared dependency is present, or the deployment declares
itself single-instance with `SINGLE_INSTANCE=true`. Nothing here changes
behaviour in development or tests.
"""
import logging
import os

logger = logging.getLogger("examproctor.runtime")


def _truthy(value, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


class RuntimeConfigurationError(RuntimeError):
    """The deployment would silently lose a guarantee. Refuse to start."""


def collect_runtime_facts() -> dict:
    """What the process actually resolved to, for logs and for the gate."""
    from core.config import ENVIRONMENT, IS_PRODUCTION, REDIS_URL, CACHE_ENABLED
    import limiter
    from services.proctoring import config as proctoring_config

    redis_reachable = False
    try:
        import redis as _redis
        if REDIS_URL:
            client = _redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5, socket_timeout=0.5)
            client.ping()
            redis_reachable = True
    except Exception:
        redis_reachable = False

    try:
        bus_backend = proctoring_config.bus_backend()
    except Exception:
        bus_backend = "unknown"

    return {
        "environment": ENVIRONMENT,
        "is_production": IS_PRODUCTION,
        "workers": int(os.getenv("WEB_CONCURRENCY", "1") or 1),
        "redis_reachable": redis_reachable,
        "cache_enabled": CACHE_ENABLED,
        "rate_limit_storage": limiter.STORAGE_URI or "memory://",
        "rate_limit_shared": bool(limiter.STORAGE_URI) and not str(limiter.STORAGE_URI).startswith("memory"),
        "proctoring_bus": bus_backend,
        "bus_shared": bus_backend == "redis" and redis_reachable,
        "single_instance": _truthy(os.getenv("SINGLE_INSTANCE"), True),
        "upload_dir": os.getenv("UPLOAD_DIR", "app_uploads"),
    }


def validate_runtime() -> dict:
    """Fail fast when production would lose a guarantee it claims to have.

    Returns the facts so the caller can log them. Raises
    RuntimeConfigurationError with every problem it found, not just the first:
    an operator fixing a deploy should see the whole list.
    """
    facts = collect_runtime_facts()
    if not facts["is_production"]:
        return facts

    problems = []
    single = facts["single_instance"]

    if not single:
        if not facts["rate_limit_shared"]:
            problems.append(
                "Rate limiting is per-process (RATE_LIMIT_STORAGE_URI is not a shared store). "
                "With more than one instance the login limit multiplies by the instance count. "
                "Set RATE_LIMIT_STORAGE_URI=redis://... or SINGLE_INSTANCE=true."
            )
        if not facts["bus_shared"]:
            problems.append(
                "The proctoring bus resolved to in-process delivery, so live monitoring would show "
                "only the candidates on the instance a teacher is connected to. Set "
                "PROCTORING_BUS_BACKEND=redis with a reachable REDIS_URL, or SINGLE_INSTANCE=true."
            )
        if facts["workers"] > 1:
            problems.append(
                f"WEB_CONCURRENCY={facts['workers']}: the teacher WebSocket registry and the "
                "maintenance-mode cache are per-process. Run one worker per instance "
                "(WEB_CONCURRENCY=1) or set SINGLE_INSTANCE=true."
            )

    if not facts["redis_reachable"] and facts["cache_enabled"]:
        logger.warning(
            "[RUNTIME] Redis is not reachable: the cache, the token denylist and the proctoring "
            "bus are all process-local. Acceptable on one instance, not on several."
        )

    if problems:
        for problem in problems:
            logger.critical("[RUNTIME] %s", problem)
        raise RuntimeConfigurationError(" ".join(problems))

    return facts
