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
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class CSRFMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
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
        return await call_next(request)
