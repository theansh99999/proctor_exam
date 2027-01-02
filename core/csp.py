"""
core/csp.py
-----------
A per-request nonce for the Content-Security-Policy.

Every page in this app inlines its script blocks, so the CSP could only run
with `script-src 'unsafe-inline'` - which is the same as no script policy at
all: any injected `<script>` runs. This middleware mints a fresh nonce for each
response, hands it to the templates, and puts it in the header, so only the
scripts the page itself emitted are allowed.

Two deliberate limits, both recorded as remaining work:

* `script-src-attr 'unsafe-inline'` is still allowed. Inline `onclick="..."`
  attributes are on 72 elements across the templates; a nonce cannot cover an
  attribute, so blocking them means moving each one to an event listener. Until
  that sweep happens, an injected *attribute* still runs. An injected
  `<script>` element does not.
* The MediaPipe vision bundle is still imported from cdn.jsdelivr.net at run
  time (the phone-detection model path), so that origin stays in script-src.

A pure-ASGI middleware is used rather than BaseHTTPMiddleware so the nonce set
here is visible to the template render in the same task: a contextvar set
inside a BaseHTTPMiddleware dispatch does not reach the endpoint.
"""
from __future__ import annotations

import os
import secrets
from contextvars import ContextVar

_nonce: ContextVar[str] = ContextVar("csp_nonce", default="")

# The proctoring page imports the MediaPipe vision bundle from this origin at
# run time. It comes out when that bundle is served from /static/vendor.
MEDIAPIPE_ORIGIN = "https://cdn.jsdelivr.net"


def csp_nonce() -> str:
    """The nonce for the request being rendered (empty outside a request)."""
    return _nonce.get()


def _allow_unsafe_eval() -> bool:
    value = os.getenv("CSP_ALLOW_UNSAFE_EVAL", "true")
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def build_csp(nonce: str) -> str:
    script_src = f"script-src 'self' 'nonce-{nonce}' {MEDIAPIPE_ORIGIN}"
    if _allow_unsafe_eval():
        # TensorFlow.js evaluates code in its CPU backend. The flag stays until
        # the bundled build is proven to run without it.
        script_src += " 'unsafe-eval'"

    directives = [
        "default-src 'self'",
        script_src,
        "script-src-attr 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' data: https://fonts.gstatic.com",
        "img-src 'self' data: blob: https:",
        "connect-src 'self' ws: wss: https:",
        "media-src 'self' blob: mediastream: data:",
        "frame-ancestors 'self'",
    ]
    return "; ".join(directives)


class CSPNonceMiddleware:
    """Mint a nonce per response and publish it in the CSP header."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        nonce = secrets.token_urlsafe(18)
        header_value = build_csp(nonce).encode("latin-1")
        token = _nonce.set(nonce)
        scope.setdefault("state", {})["csp_nonce"] = nonce

        async def send_with_csp(message):
            if message.get("type") == "http.response.start":
                headers = [
                    (name, value) for name, value in (message.get("headers") or [])
                    if name.lower() != b"content-security-policy"
                ]
                headers.append((b"content-security-policy", header_value))
                message = dict(message, headers=headers)
            await send(message)

        try:
            await self.app(scope, receive, send_with_csp)
        finally:
            _nonce.reset(token)
