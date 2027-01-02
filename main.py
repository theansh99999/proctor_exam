"""
main.py
-------
FastAPI Application Entrypoint for ExamProctor:
- Modular monolith router aggregation
- Production security headers & CORS middleware
- Observability and request correlation middleware
- Rate limiting middleware (SlowAPI)
- Health check endpoints (/health and /health/ready)
- Static asset serving
"""
import os
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from limiter import limiter
import models
import services.proctoring.models  # noqa: F401  registers the proctoring-owned tables
from database import engine
from core.config import (
    ENVIRONMENT,
    IS_PRODUCTION,
    ALLOWED_ORIGINS,
    get_sanitized_config
)
from core.security_headers import SecurityHeadersMiddleware
from core.observability import ObservabilityMiddleware, health_router
from core.templates import templates

logger = logging.getLogger("examproctor.app")

# Schema is NOT applied here. Import time is the wrong place: every worker
# imports this module at once, and a failure there used to be logged and
# ignored. The schema is brought up to date once per deploy inside the lifespan
# below (advisory-locked, one transaction per step, fail-hard).


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Schema first, before anything is served. ensure_schema() runs the
    # additive steps under a PostgreSQL advisory lock, so four workers cannot
    # apply the same step at once, and raises on failure: a process that cannot
    # bring the schema up to date must not answer requests on a half-migrated
    # database. Set MIGRATIONS_ON_STARTUP=false when the host runs
    # `python -m migrations.run_migrations upgrade` as a release command.
    if not os.getenv("TESTING", ""):
        from migrations import run_migrations
        try:
            run_migrations.ensure_schema(engine)
        except Exception:
            logger.critical("[STARTUP_FATAL] Schema migrations failed - refusing to start.",
                            exc_info=True)
            raise

    # 2. Runtime configuration: refuse a production deploy that would silently
    # lose a guarantee it claims (shared rate limits, shared proctoring bus,
    # single writer per process). See core/runtime_checks.py.
    from core.runtime_checks import validate_runtime
    runtime_facts = validate_runtime()
    logger.info("[STARTUP] Runtime: %s", runtime_facts)

    # 3. Startup diagnostics
    cfg = get_sanitized_config()
    logger.info("[STARTUP] ExamProctor starting in '%s' environment.", cfg["environment"])
    logger.info("[STARTUP] Active DB: %s, Redis: %s", cfg["database_url"], cfg["redis_url"])
    # Live proctoring events travel on the bus; starting it here subscribes this
    # instance so a remote proctoring service can reach its teacher sockets.
    try:
        from services.proctoring.bus import get_bus
        from services.proctoring.hub import get_hub
        get_hub()
        await get_bus().start()
        logger.info("[STARTUP] Proctoring bus: %s", get_bus().health())
    except Exception as exc:
        logger.warning("[STARTUP_WARN] Could not start the proctoring bus: %s", exc)

    # The worker drains the job queue (assignment email, result fan-outs, bulk
    # imports, reminders). On a host with no worker process it never ran, so
    # WORKER_IN_PROCESS=true starts the same loop here, guarded by the shared
    # advisory lock so it cannot double-run with a standalone worker.
    try:
        from modules.background.inprocess import start_in_process_worker
        start_in_process_worker()
    except Exception as exc:
        logger.warning("[STARTUP_WARN] Could not start the in-process worker: %s", exc)
    yield
    # Graceful shutdown
    try:
        from modules.background.inprocess import stop_in_process_worker
        stop_in_process_worker()
    except Exception:
        pass
    try:
        from services.proctoring.bus import get_bus
        await get_bus().close()
    except Exception:
        pass
    logger.info("[SHUTDOWN] ExamProctor shutting down gracefully.")


def _truthy_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _allowed_hosts() -> list:
    """Hosts TrustedHostMiddleware will answer for.

    ALLOWED_HOSTS used to be parsed, printed by the config dump and then never
    enforced, so Host-header poisoning was live (password-reset links and
    absolute redirects are built from the request URL). A "*" entry disables the
    middleware; in production the deployed host and *.onrender.com are allowed by
    default so the check is on without extra configuration.
    """
    configured = [h.strip() for h in (os.getenv("ALLOWED_HOSTS") or "").split(",") if h.strip()]
    if configured and configured != ["*"]:
        return configured
    if _IS_DEPLOYED:
        hosts = ["*.onrender.com", "localhost", "127.0.0.1", "testserver"]
        base = (os.getenv("APP_BASE_URL") or "").strip()
        if base:
            from urllib.parse import urlparse
            host = urlparse(base).hostname
            if host and host not in hosts:
                hosts.append(host)
        return hosts
    return ["*"]


# The API schema is public by default in FastAPI. On a deployed host it is off:
# the whole surface (including every internal route) was readable at /docs and
# /openapi.json. ALLOW_DOCS=true re-enables it deliberately.
#
# "Deployed" is not the same as ENVIRONMENT=production: the live Render service
# runs with only DATABASE_URL and SECRET_KEY set, so ENVIRONMENT defaults to
# development there. Render marks its own services with RENDER=true, which is a
# reliable signal that this is not a laptop.
_IS_DEPLOYED = IS_PRODUCTION or _truthy_env("RENDER") or bool(os.getenv("RENDER_SERVICE_ID"))
_DOCS_ENABLED = (not _IS_DEPLOYED) or _truthy_env("ALLOW_DOCS")

app = FastAPI(
    title="ExamProctor Platform",
    description="Enterprise Multi-Purpose Assessment, Proctoring and Examination Monolith",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)

# ── Observability wiring (logging, error reporting, slow queries) ─────────────
from core.observability import configure_logging, init_error_reporting, install_slow_query_hook

configure_logging()
init_error_reporting()
install_slow_query_hook()

# ── Middlewares (Order of execution: LIFO for responses) ──────────────────────
# 0. Trusted hosts: reject a forged Host header before anything else looks at it
from starlette.middleware.trustedhost import TrustedHostMiddleware

_hosts = _allowed_hosts()
if _hosts != ["*"]:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_hosts)

# 1. Rate Limiting
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# 2. Security Headers (HSTS, CSP, X-Frame-Options, Nosniff)
app.add_middleware(SecurityHeadersMiddleware)

# 3. Observability & Timing (X-Request-ID, X-Process-Time, Access logging)
app.add_middleware(ObservabilityMiddleware)

# 4. CORS Whitelisting
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID", "X-Process-Time"]
)

# 5. Platform Maintenance Mode (Guards candidates & examiners during maintenance)
from core.maintenance import MaintenanceMiddleware
app.add_middleware(MaintenanceMiddleware)

# 6. CSRF for cookie-authenticated API writes (pages send the token automatically)
from core.csrf_middleware import CSRFMiddleware
app.add_middleware(CSRFMiddleware)

# 7. Deprecation headers on the unversioned /api/... handlers, pointing at
#    /api/v1. Header-only: the old paths keep their bodies and status codes.
from core.api_contract import LegacyAPIDeprecationMiddleware
app.add_middleware(LegacyAPIDeprecationMiddleware)

# 8. CSP nonce: a fresh nonce per response, so inline <script> blocks are
#    allowed by nonce instead of by 'unsafe-inline'.
from core.csp import CSPNonceMiddleware
app.add_middleware(CSPNonceMiddleware)

# ── Health & Observability Router ─────────────────────────────────────────────
app.include_router(health_router)

# ── Static Files & Templates ──────────────────────────────────────────────────
app.mount("/static", StaticFiles(directory="static"), name="static")

# ── Routers ───────────────────────────────────────────────────────────────────
from routers import auth_r, teacher_r, student_r, websocket_r, admin_r
from modules.organizations import organization_router
from modules.users import user_router
from modules.assessments import assessment_router
from modules.integrations import integration_router
from modules.questions import question_bank_router
from modules.proctoring.router import router as proctoring_router
from modules.evaluation import evaluation_router
from modules.analytics import analytics_router
from modules.notifications import notification_router
from modules.admin import admin_router

app.include_router(auth_r.router)
app.include_router(teacher_r.router)
app.include_router(student_r.router)
app.include_router(websocket_r.router)
app.include_router(admin_r.router)

# Mount API v1 Modular Monolith Endpoints
app.include_router(organization_router, prefix="/api/v1/organizations")
app.include_router(user_router, prefix="/api/v1/users")
app.include_router(assessment_router, prefix="/api/v1/assessments")
app.include_router(question_bank_router, prefix="/api/v1/question-bank")
app.include_router(integration_router, prefix="/api/v1/integrations")
app.include_router(notification_router, prefix="/api/v1/notifications")
app.include_router(proctoring_router)
app.include_router(evaluation_router)
app.include_router(analytics_router, prefix="/api/v1/analytics")
app.include_router(admin_router, prefix="/api/v1/admin")


# ── One published contract ────────────────────────────────────────────────────
# The schema used to list three parallel surfaces at once: versioned JSON, the
# unversioned /api/... handlers inside the page routers, and every HTML route.
# A client reading it could not tell which one to build against. The published
# schema is now /api/v1 only; the legacy paths keep serving and answer with
# Deprecation + Link headers instead of appearing in the contract.
_original_openapi = app.openapi


def _versioned_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = _original_openapi()
    paths = schema.get("paths") or {}
    schema["paths"] = {p: v for p, v in paths.items() if p.startswith("/api/v1/")}
    app.openapi_schema = schema
    return schema


app.openapi = _versioned_openapi


# ── Proctoring Service ────────────────────────────────────────────────────────
# Embedded (default): the service runs in this process, mounted at /proctoring.
# Remote: the service is deployed on its own and reached over HTTP instead.
from services.proctoring import config as proctoring_config

if proctoring_config.is_embedded():
    from services.proctoring.app import create_proctoring_app

    proctoring_app = create_proctoring_app()
    # Share this app's dependency overrides so a test or a host that swaps the
    # database session swaps it for the mounted service too.
    proctoring_app.dependency_overrides = app.dependency_overrides
    app.mount(proctoring_config.mount_path(), proctoring_app)
    logger.info("[STARTUP] Proctoring service embedded at %s", proctoring_config.mount_path())
else:
    logger.info("[STARTUP] Proctoring service remote at %s", proctoring_config.base_url())


# ── Error handling ────────────────────────────────────────────────────────────
# Pages get a branded page; API calls keep the JSON shape clients already parse.
# Redirects raised by the auth dependencies are passed straight through.

from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.exception_handlers import http_exception_handler as default_http_exception_handler


def _wants_json(request: Request) -> bool:
    path = request.url.path
    if "/api/" in path or path.startswith("/api"):
        return True
    accept = request.headers.get("accept", "")
    return "application/json" in accept and "text/html" not in accept


@app.exception_handler(StarletteHTTPException)
async def branded_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if _wants_json(request) or 300 <= exc.status_code < 400:
        return await default_http_exception_handler(request, exc)

    template = {403: "errors/403.html", 404: "errors/404.html"}.get(exc.status_code, "errors/error.html")
    if template == "errors/error.html":
        return await default_http_exception_handler(request, exc)
    return templates.TemplateResponse(
        request=request,
        name=template,
        context={"user": None, "detail": exc.detail, "status_code": exc.status_code},
        status_code=exc.status_code,
    )


from fastapi.exceptions import RequestValidationError


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """A bad value in a URL or form shows a page, not pydantic's internals.

    API clients keep the JSON body FastAPI produces. A browser that reached a
    page route with a malformed id used to get
    {"detail":[{"type":"int_parsing","loc":["path","exam_id"], ...}]} - internals
    a user cannot act on, in a document type their browser renders as text.
    """
    if _wants_json(request):
        return JSONResponse(status_code=422, content={"detail": exc.errors()})
    logger.info("[%s] Validation error on %s %s: %s",
                (getattr(request.state, "request_id", None) or "no-request-id")[:8],
                request.method, request.url.path, exc.errors()[:1])
    return templates.TemplateResponse(
        request=request,
        name="errors/404.html",
        context={"user": None, "detail": "That address is not valid. Check the link and try again.",
                 "status_code": 400},
        status_code=400,
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", None)
    logger.exception("[%s] Unhandled error on %s %s: %s",
                     (request_id or "no-request-id")[:8], request.method, request.url.path, exc)
    if _wants_json(request):
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})
    return templates.TemplateResponse(
        request=request,
        name="errors/500.html",
        context={"user": None, "request_id": request_id},
        status_code=500,
    )


@app.get("/")
def home(request: Request):
    return RedirectResponse(url="/login")


@app.get("/run-tests")
def run_tests_endpoint():
    from fastapi.responses import HTMLResponse

    # The suite runs synchronously and can take minutes: never expose it in
    # production, where a single request would tie up a worker and leak results.
    if IS_PRODUCTION:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    try:
        from testing.test_runner import run_all_tests_and_get_report
    except ModuleNotFoundError:
        return HTMLResponse(content="<h1>Test suite not available in this deployment</h1>", status_code=503)
    html_content = run_all_tests_and_get_report()
    return HTMLResponse(content=html_content, status_code=200)


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", "10000"))
    uvicorn.run(app, host="0.0.0.0", port=port)
