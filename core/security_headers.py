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

        # 6. Content Security Policy lives in core/csp.py: it needs a fresh
        # nonce per response, and a BaseHTTPMiddleware cannot hand a
        # contextvar to the endpoint that renders the page.

        return response
