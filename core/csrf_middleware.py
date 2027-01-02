"""
core/csrf_middleware.py
-----------------------
Require a CSRF token on state-changing API calls that authenticate by cookie.

The browser pages and the JSON endpoints share one session cookie, so a
cookie-authenticated POST is as forgeable as a form post unless it carries a
token. The pages send one automatically (base.html wraps `fetch`), and bearer
clients are unaffected: a request with an `Authorization` header does not depend
on a cookie, so a cross-site page cannot ride it.

Scope: unsafe methods on `/api...` paths only. The HTML form routes keep their
existing per-route `csrf_protect` check, which also covers login and register.
"""
import secrets

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_SEED_COOKIE = "csrf_seed"
CSRF_SEED_MAX_AGE = 3600


class CSRFMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # Every visitor gets an unguessable CSRF seed before they see a form.
        # The seed is what the login/register token is bound to; without it the
        # only available identity was IP + User-Agent, which every user behind a
        # shared proxy has in common.
        existing_seed = request.cookies.get(CSRF_SEED_COOKIE)
        seed = existing_seed or secrets.token_hex(16)
        request.state.csrf_seed = seed

        if (
            request.method in UNSAFE_METHODS
            and "/api" in request.url.path
            and request.cookies.get("access_token")
            and not request.headers.get("authorization")
        ):
            from csrf import verify_csrf_token
            if not verify_csrf_token(request):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "CSRF token missing or invalid. Reload the page and try again."},
                )

        response = await call_next(request)

        if existing_seed is None and request.method in SAFE_METHODS:
            from core.config import COOKIE_SECURE, COOKIE_SAMESITE
            response.set_cookie(
                CSRF_SEED_COOKIE,
                seed,
                max_age=CSRF_SEED_MAX_AGE,
                httponly=True,
                secure=COOKIE_SECURE,
                samesite=COOKIE_SAMESITE,
            )
        return response
