"""
core/observability.py
---------------------
Observability, structured logging, and health monitoring:
- Request ID correlation (X-Request-ID)
- Request latency timing (X-Process-Time)
- Structured access logging
- /health and /health/ready endpoints for liveness & readiness probes
"""
import time
import uuid
import logging
from typing import Callable
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp
from fastapi import Request, Response, APIRouter, status
from fastapi.responses import JSONResponse

from database import check_database_health, engine
from core import metrics
from core.cache import check_redis_health
from time_utils import utc_now, to_utc_iso

logger = logging.getLogger("examproctor.access")


class ObservabilityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp):
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # 1. Request ID correlation
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id

        # 2. Timing (and metrics: one series per route template, not per URL)
        start_time = time.perf_counter()
        metrics.inc_in_flight(1)
        try:
            response: Response = await call_next(request)
        finally:
            metrics.inc_in_flight(-1)
        elapsed = time.perf_counter() - start_time
        process_time_ms = round(elapsed * 1000, 2)
        try:
            metrics.observe_request(request.method, metrics._route_label(request), response.status_code, elapsed)
        except Exception:
            pass

        # 3. Add headers
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time"] = f"{process_time_ms}ms"

        # 4. Filter static file noise from main access log
        if not request.url.path.startswith("/static/"):
            client_ip = request.client.host if request.client else "unknown"
            logger.info(
                "[%s] %s %s - %d (%s ms) client=%s",
                request_id[:8],
                request.method,
                request.url.path,
                response.status_code,
                process_time_ms,
                client_ip
            )

        return response


# ── Health Check Router ───────────────────────────────────────────────────────
health_router = APIRouter(tags=["System Health & Observability"])


@health_router.get("/metrics", include_in_schema=False)
def metrics_endpoint():
    """Prometheus text exposition. Per process; scrape every instance.

    The job gauges are read from the database at scrape time rather than kept
    in memory: the queue is shared state, and a gauge that only the worker
    updates reads zero on a process that is not the worker.
    """
    from fastapi.responses import PlainTextResponse
    body = metrics.render_prometheus()
    body += _job_metrics()
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4")


def _job_metrics() -> str:
    """examproctor_jobs{kind,status} and the worker's own state."""
    lines = [
        "# HELP examproctor_jobs Jobs in the queue by kind and status.",
        "# TYPE examproctor_jobs gauge",
    ]
    try:
        from database import SessionLocal, get_db
        from modules.background.jobs import job_counts
        from modules.background import inprocess

        # A test (or a host that swaps the session) installs an override; use
        # it, so the gauge reflects the database the app is actually using.
        factory = SessionLocal
        try:
            import main as main_module
            factory = main_module.app.dependency_overrides.get(get_db) or SessionLocal
        except Exception:
            pass
        db = factory()
        if not hasattr(db, "query"):
            # A FastAPI-style generator dependency (the test override).
            db = next(db)
        try:
            counts = job_counts(db)
        finally:
            try:
                db.close()
            except Exception:
                pass
        for (kind, status_value), count in sorted(counts.items()):
            lines.append(f'examproctor_jobs{{kind="{kind}",status="{status_value}"}} {count}')
        worker = inprocess.status()
        lines.append("# HELP examproctor_worker_running 1 when this process runs the background worker.")
        lines.append("# TYPE examproctor_worker_running gauge")
        lines.append(f"examproctor_worker_running {1 if worker.get('running') else 0}")
    except Exception as exc:  # metrics must never fail the scrape
        lines.append(f"# job metrics unavailable: {type(exc).__name__}")
    return "\n".join(lines) + "\n"


@health_router.get("/health", status_code=status.HTTP_200_OK)
def liveness_probe():
    """
    Liveness probe: verifies that the FastAPI application process is alive and responsive.
    Kubernetes / Docker Compose health checks use this endpoint.
    """
    return {
        "status": "ok",
        "service": "ExamProctor",
        "timestamp": to_utc_iso(utc_now())
    }


@health_router.get("/health/ready")
def readiness_probe():
    """
    Readiness probe: validates critical dependencies (database and cache connectivity).
    Returns HTTP 200 if dependencies are operational; HTTP 503 if database is disconnected.
    Never exposes internal credentials, connection strings or IP addresses.
    """
    db_health = check_database_health()
    redis_health = check_redis_health()

    is_ready = (db_health.get("status") == "healthy")
    http_status = status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE

    return JSONResponse(
        content={
            "status": "ready" if is_ready else "not_ready",
            "timestamp": to_utc_iso(utc_now()),
            "checks": {
                "database": db_health.get("status"),
                "cache": redis_health.get("status"),
                "cache_mode": redis_health.get("mode")
            }
        },
        status_code=http_status
    )


# ── Logging, slow queries, error reporting ────────────────────────────────────
SLOW_QUERY_MS = float(__import__("os").getenv("SLOW_QUERY_MS", "200"))


def configure_logging(level: str | None = None) -> None:
    """One log configuration for the whole app, instead of uvicorn's defaults.

    Every line carries the logger name and a stable format, so `grep` and a log
    drain both work, and 17 `print()` calls stop being the only error trail.
    """
    import os
    level = level or os.getenv("LOG_LEVEL", "INFO")
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s"
    ))
    root = logging.getLogger()
    if not root.handlers:
        root.addHandler(handler)
    root.setLevel(level.upper())
    logging.getLogger("examproctor").setLevel(level.upper())


def install_slow_query_hook(threshold_ms: float | None = None) -> None:
    """Log any statement slower than the threshold, and count it.

    Without this, "the page got slower" is unanswerable without a profiler.
    """
    from sqlalchemy import event

    threshold = SLOW_QUERY_MS if threshold_ms is None else threshold_ms
    slow_logger = logging.getLogger("examproctor.slowquery")

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        context._query_start_time = time.perf_counter()

    def after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        started = getattr(context, "_query_start_time", None)
        if started is None:
            return
        duration_ms = (time.perf_counter() - started) * 1000
        if duration_ms >= threshold:
            metrics.record_slow_query(statement, duration_ms)
            slow_logger.warning("slow query %.1fms: %s", duration_ms, " ".join(statement.split())[:300])

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    event.listen(engine, "after_cursor_execute", after_cursor_execute)


def init_error_reporting() -> bool:
    """Initialise Sentry when a DSN is configured.

    `sentry-sdk` was pinned in requirements.txt and never initialised, so every
    exception on the deployed host was invisible. Returns whether it is active.
    """
    import os
    dsn = (os.getenv("SENTRY_DSN") or "").strip()
    if not dsn:
        logging.getLogger("examproctor.sentry").info("[SENTRY] No SENTRY_DSN set; error reporting is off.")
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration

        sentry_sdk.init(
            dsn=dsn,
            environment=os.getenv("ENVIRONMENT", "development"),
            traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1")),
            send_default_pii=False,
            integrations=[FastApiIntegration(), SqlalchemyIntegration()],
        )
        logging.getLogger("examproctor.sentry").info("[SENTRY] Error reporting enabled.")
        return True
    except Exception as exc:  # pragma: no cover - depends on the SDK
        logging.getLogger("examproctor.sentry").warning("[SENTRY] Could not initialise: %s", exc)
        return False
