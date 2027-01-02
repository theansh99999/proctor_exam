"""
services/proctoring/hub.py
--------------------------
The teacher live-monitor connection hub.

The hub owns two things:

1. Delivery. Every live event is published on the bus (see bus.py) and the hub
   is the subscriber that hands it to the WebSocket registry in this process.
   That is what makes the live view correct with more than one instance: each
   instance delivers to its own sockets, and Redis carries the message between
   them.

2. The teacher WebSocket handshake. Both the legacy /ws/teacher/{id} route and
   the service's own /ws/{id} route use serve_teacher_socket(), so there is one
   implementation of the token, role, ownership and maintenance checks.
"""
import asyncio
import logging
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import WebSocket, WebSocketDisconnect, status

import auth
import database
from services.proctoring import config
from services.proctoring.bus import get_bus

logger = logging.getLogger("examproctor.proctoring.hub")

LIVE_EVENT_KIND = "live_event"


class ConnectionHub:
    """Forwards bus messages to the teacher sockets held by this process."""

    def __init__(self) -> None:
        self._subscribed = False

    def attach(self) -> "ConnectionHub":
        if not self._subscribed:
            get_bus().subscribe(self._on_message)
            self._subscribed = True
        return self

    async def _on_message(self, message: Dict[str, Any]) -> None:
        if message.get("kind") != LIVE_EVENT_KIND:
            return
        teacher_id = message.get("teacher_id")
        payload = message.get("payload") or {}
        if teacher_id is None or not payload:
            return
        try:
            from ws_manager import manager  # local socket registry
        except Exception as exc:  # pragma: no cover - import guard
            logger.warning("[PROCTORING_HUB] Connection manager unavailable: %s", exc)
            return
        await manager.send_personal_message(payload, int(teacher_id))


_hub: Optional[ConnectionHub] = None


def get_hub() -> ConnectionHub:
    global _hub
    if _hub is None:
        _hub = ConnectionHub().attach()
    return _hub


async def publish_live_event(payload: Dict[str, Any], teacher_id: int) -> None:
    """Publish one live event for a teacher, to this process and every other one."""
    get_hub()
    await get_bus().publish(
        {"kind": LIVE_EVENT_KIND, "teacher_id": int(teacher_id), "payload": payload}
    )


def reset_hub() -> None:
    """Drop the singleton (tests)."""
    global _hub
    _hub = None


def _ws_claims(websocket: WebSocket):
    """Resolve who is opening this socket.

    Order: the session cookie (nothing secret in the URL), then a single-use
    ticket (`?ticket=`, 60s, burned on first use), then the legacy `?token=`
    which is refused in production because it writes a full bearer token into
    every log between the browser and the server.
    """
    cookie_token = websocket.cookies.get("access_token", "")
    if cookie_token.startswith("Bearer "):
        cookie_token = cookie_token[7:]
    if cookie_token:
        claims = auth.decode_token_claims(cookie_token)
        if claims:
            return claims

    ticket = websocket.query_params.get("ticket", "")
    if ticket:
        from core.ws_ticket import redeem_ticket
        claims = redeem_ticket(ticket)
        if claims:
            return claims

    query_token = websocket.query_params.get("token", "")
    if query_token:
        import os
        allowed = (os.getenv("WS_ALLOW_QUERY_TOKEN") or "").strip().lower() in ("1", "true", "yes", "on")
        if allowed:
            if query_token.startswith("Bearer "):
                query_token = query_token[7:]
            return auth.decode_token_claims(query_token)

    header_token = websocket.headers.get("authorization", "")
    if header_token.startswith("Bearer "):
        return auth.decode_token_claims(header_token[7:])
    return None


async def serve_teacher_socket(websocket: WebSocket, teacher_id: int) -> None:
    """
    Authenticate and serve one teacher live-monitor socket.

    Order matters: token, then role and ownership, then maintenance mode, and
    only then accept the connection.
    """
    claims = _ws_claims(websocket)
    if not claims:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    db_fn = getattr(websocket.app, "dependency_overrides", {}).get(database.get_db, database.get_db)
    db_gen = db_fn()
    db = next(db_gen) if hasattr(db_gen, "__next__") else db_gen
    try:
        user = auth.get_user_from_claims(claims, db)
    except Exception:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        if hasattr(db, "close"):
            db.close()
        return

    try:
        if not auth.is_examiner_or_admin(user) or (user.id != teacher_id and not auth.is_super_admin(user)):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        from core.maintenance import is_maintenance_mode

        if is_maintenance_mode(db) and not auth.is_super_admin(user):
            await websocket.close(code=1013, reason="Platform maintenance in progress")
            return
    finally:
        if hasattr(db, "close"):
            db.close()

    from ws_manager import manager

    await manager.connect(websocket, teacher_id)
    # Tell the page it is subscribed. Until this frame the socket exists but is
    # not registered, so an event published in that window is lost; a client can
    # now wait for it, and any page that switches on message type must ignore it.
    try:
        await websocket.send_json({"type": "subscribed", "teacher_id": int(teacher_id)})
    except Exception:  # pragma: no cover - the browser may already be gone
        pass
    try:
        while True:
            await websocket.receive_text()  # keep-alive; events are pushed
    except WebSocketDisconnect:
        manager.disconnect(websocket, teacher_id)


def service_ws_url(teacher_id: int, user=None, token: str | None = None) -> str:
    """The service's own live-monitor socket URL, built from PROCTORING_BASE_URL.

    It carries a single-use ticket rather than the session token: the URL is
    written to the service's access log, and a bearer token there is a full
    session for anyone who reads the log. `token` is kept only so an older
    caller does not crash; it is converted into a ticket when a user is given.
    """
    base = config.base_url()
    scheme = "wss" if base.lower().startswith("https") else "ws"
    host_path = base.split("://", 1)[-1].rstrip("/")
    if user is not None:
        from core.ws_ticket import issue_ticket
        return f"{scheme}://{host_path}/ws/{int(teacher_id)}?ticket={quote(issue_ticket(user), safe='')}"
    if token:
        import os
        if (os.getenv("WS_ALLOW_QUERY_TOKEN") or "").strip().lower() in ("1", "true", "yes", "on"):
            return f"{scheme}://{host_path}/ws/{int(teacher_id)}?token={quote(token, safe='')}"
    raise ValueError("service_ws_url needs a user (to mint a ticket) or WS_ALLOW_QUERY_TOKEN=true")


async def relay_teacher_socket(websocket: WebSocket, teacher_id: int) -> None:
    """
    Remote mode: hand the browser's live-monitor socket to the deployed service.

    In remote mode the monolith no longer handles proctoring events, so its own
    bus stays silent and a teacher socket opened here would receive nothing for
    the whole exam. Instead the monolith keeps the URL the pages already use
    (/ws/teacher/{id}) and pipes it to the service's /ws/{teacher_id}, which
    authenticates the teacher with the same token and does the delivery.
    """
    claims = _ws_claims(websocket)
    if not claims:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    # Resolve the user so the service hop can carry a fresh single-use ticket.
    db_fn = getattr(websocket.app, "dependency_overrides", {}).get(database.get_db, database.get_db)
    db_gen = db_fn()
    db = next(db_gen) if hasattr(db_gen, "__next__") else db_gen
    try:
        user = auth.get_user_from_claims(claims, db)
    except Exception:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    finally:
        if hasattr(db, "close"):
            db.close()
    try:
        import websockets
    except ImportError:  # pragma: no cover - websockets ships with uvicorn[standard]
        logger.warning("[PROCTORING_HUB] websockets client unavailable; cannot relay to the service.")
        await websocket.close(code=1011, reason="Live monitor relay unavailable")
        return

    url = service_ws_url(teacher_id, user=user)
    try:
        upstream = await websockets.connect(url, open_timeout=5)
    except Exception as exc:
        logger.warning("[PROCTORING_HUB] Proctoring service socket refused (%s).", type(exc).__name__)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()

    async def pump_upstream_to_browser() -> None:
        async for message in upstream:
            await websocket.send_text(message if isinstance(message, str) else message.decode())

    async def pump_browser_to_upstream() -> None:
        while True:
            await websocket.receive_text()  # keep-alive only; events are pushed

    pumps = [asyncio.create_task(pump_upstream_to_browser()), asyncio.create_task(pump_browser_to_upstream())]
    try:
        done, pending = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            if task.exception() and not isinstance(task.exception(), WebSocketDisconnect):
                logger.info("[PROCTORING_HUB] Teacher relay ended: %s", task.exception())
    finally:
        for task in pumps:
            task.cancel()
        try:
            await upstream.close()
        except Exception:
            pass
