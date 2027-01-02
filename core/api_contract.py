"""One HTTP contract for JSON clients, one for browsers.

The JSON API grew out of the HTML pages, so the same dependency used to answer
a browser and a script the same way: an unauthenticated JSON caller got a 303
with a Location header and an empty body - a redirect where an error belongs.
A client cannot tell that apart from success, and following the redirect lands
it on an HTML login page it cannot parse.

This module holds the two rules that keep the contracts apart:

* ``is_api_request`` decides whether the caller wants JSON (an ``/api/`` path,
  or an ``Accept: application/json`` that does not prefer HTML). Browsers
  navigating to a page keep the 303 to /login.
* ``is_legacy_api_path`` marks the unversioned ``/api/...`` handlers that grew
  inside the page routers. They keep working for one release and answer with
  ``Deprecation``/``Link`` headers pointing at ``/api/v1/...``, so a consumer
  has one documented surface to move to.
"""

from __future__ import annotations

from fastapi import Request

VERSIONED_PREFIX = "/api/v1/"
LEGACY_PREFIX = "/api/"


def is_api_request(request: Request) -> bool:
    """True when the caller expects JSON rather than a rendered page."""
    path = request.url.path or ""
    if LEGACY_PREFIX in path or path.startswith("/api"):
        return True
    accept = (request.headers.get("accept") or "").lower()
    if "application/json" in accept and "text/html" not in accept:
        return True
    return (request.headers.get("x-requested-with") or "").lower() == "xmlhttprequest"


def is_legacy_api_path(path: str) -> bool:
    """True for the unversioned ``/api/...`` handlers, not for ``/api/v1/...``."""
    if not path:
        return False
    if path.startswith(VERSIONED_PREFIX):
        return False
    return path.startswith(LEGACY_PREFIX) or "/api/" in path


def successor_link(path: str) -> str:
    """The /api/v1 equivalent of a legacy path, for the Link header."""
    marker = path.find(LEGACY_PREFIX)
    if marker == -1:
        return VERSIONED_PREFIX.rstrip("/")
    tail = path[marker + len(LEGACY_PREFIX):]
    return VERSIONED_PREFIX + tail


class LegacyAPIDeprecationMiddleware:
    """Advertise the versioned replacement on every legacy ``/api/`` answer.

    Header-only, so it cannot change a body or a status code: the front end
    keeps working while a consumer (the ServiceNow integration, a mobile
    client) has one path to move to and a way to notice it should.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""
        if not is_legacy_api_path(path):
            await self.app(scope, receive, send)
            return

        link = successor_link(path)

        async def send_with_headers(message):
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append((b"deprecation", b"true"))
                headers.append((b"link", f'<{link}>; rel="successor-version"'.encode("latin-1")))
                headers.append((
                    b"warning",
                    b'299 - "Unversioned API path: use /api/v1"',
                ))
                message = dict(message, headers=headers)
            await send(message)

        await self.app(scope, receive, send_with_headers)
