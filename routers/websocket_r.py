"""
routers/websocket_r.py
----------------------
Legacy teacher live-monitor route.

The handshake and delivery live in the proctoring service now
(services/proctoring/hub.py), so this route is a thin alias kept for the pages
that already open /ws/teacher/{id}. The service's own contract route is
/ws/{teacher_id} under its mount path.
"""
from fastapi import APIRouter, Depends, WebSocket

import auth
import models
from core.ws_ticket import TICKET_TTL_SECONDS, issue_ticket
from services.proctoring import config as proctoring_config
from services.proctoring.hub import relay_teacher_socket, serve_teacher_socket

router = APIRouter(tags=["WebSocket"])


@router.post("/api/ws-ticket")
def create_ws_ticket(current_user: models.User = Depends(auth.require_auth_api)):
    """A single-use ticket for a WebSocket handshake.

    A browser cannot set an Authorization header on a WebSocket, and putting the
    session token in the query string writes a full bearer token into every log
    between the browser and the server. A ticket is valid for
    TICKET_TTL_SECONDS, works once, and only opens a socket.
    """
    return {"ticket": issue_ticket(current_user), "expires_in": TICKET_TTL_SECONDS}


@router.websocket("/ws/teacher/{teacher_id}")
async def websocket_teacher_endpoint(websocket: WebSocket, teacher_id: int):
    # Remote mode: the monolith holds no proctoring events, so the socket is
    # relayed to the deployed service instead of served from this process.
    if proctoring_config.is_remote():
        await relay_teacher_socket(websocket, teacher_id)
        return
    await serve_teacher_socket(websocket, teacher_id)
