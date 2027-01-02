"""
core/security_headers.py
------------------------
Security Headers Middleware for production hardening:
- Strict-Transport-Security (HSTS)
- X-Content-Type-Options (nosniff)
- X-Frame-Options (SAMEORIGIN)
- Referrer-Policy
- Permissions-Policy
- Content-Security-Policy (CSP)
"""
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp
from fastapi import Request, Response
import os

from core.config import IS_PRODUCTION


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp):
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)

        # 1. Prevent MIME-sniffing
        response.headers["X-Content-Type-Options"] = "nosniff"

        # 2. Clickjacking protection (permit framing only by same origin for examiner/camera feeds if needed)
        response.headers["X-Frame-Options"] = "SAMEORIGIN"

        # 3. Referrer Policy
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        # 4. Permissions Policy: Restrict features to self (camera & microphone needed for proctoring)
        response.headers["Permissions-Policy"] = (
            "camera=(self), microphone=(self), geolocation=(), payment=()"
        )

        # 5. HSTS (HTTP Strict Transport Security) - enabled in production
        if IS_PRODUCTION:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"

        # 6. Content Security Policy.
        #
        # What changed and why:
        # - cdnjs.cloudflare.com is gone: Bootstrap and Chart.js are vendored
        #   under static/vendor, so nothing loaded from it.
        # - cdn.jsdelivr.net stays: the proctoring page dynamically imports
        #   MediaPipe tasks-vision and TensorFlow.js/coco-ssd from it at run time.
        # - 'unsafe-inline' on script-src stays for now: every page inlines its
        #   script blocks, so removing it needs a nonce pass over the templates.
        #   It is listed as a remaining weakness rather than silently dropped.
        # - 'unsafe-eval' is opt-in (CSP_ALLOW_UNSAFE_EVAL, default on) because
        #   the TensorFlow.js build used for phone detection evaluates code.
        #   Set it to false once that path is replaced or bundled locally.
        allow_eval = (os.getenv("CSP_ALLOW_UNSAFE_EVAL", "true") or "").strip().lower() in ("1", "true", "yes", "on")
        script_src = "script-src 'self' 'unsafe-inline'"
        if allow_eval:
            script_src += " 'unsafe-eval'"
        script_src += " https://cdn.jsdelivr.net"

        csp_directives = [
            "default-src 'self'",
            script_src,
            # Google Fonts is still loaded by base.html for the Inter face; it
            # moves out when the font is self-hosted.
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com",
            "font-src 'self' data: https://fonts.gstatic.com",
            "img-src 'self' data: blob: https:",
            "connect-src 'self' ws: wss: https:",
            "media-src 'self' blob: mediastream: data:",
            "frame-ancestors 'self'"
        ]
        response.headers["Content-Security-Policy"] = "; ".join(csp_directives)

        return response
