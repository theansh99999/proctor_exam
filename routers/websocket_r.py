"""
routers/websocket_r.py
----------------------
Legacy teacher live-monitor route.

The handshake and delivery live in the proctoring service now
(services/proctoring/hub.py), so this route is a thin alias kept for the pages
that already open /ws/teacher/{id}. The service's own contract route is
/ws/{teacher_id} under its mount path.
"""
from fastapi import APIRouter, WebSocket

from services.proctoring import config as proctoring_config
from services.proctoring.hub import relay_teacher_socket, serve_teacher_socket

router = APIRouter(tags=["WebSocket"])


@router.websocket("/ws/teacher/{teacher_id}")
async def websocket_teacher_endpoint(websocket: WebSocket, teacher_id: int):
    # Remote mode: the monolith holds no proctoring events, so the socket is
    # relayed to the deployed service instead of served from this process.
    if proctoring_config.is_remote():
        await relay_teacher_socket(websocket, teacher_id)
        return
    await serve_teacher_socket(websocket, teacher_id)
