"""
services/proctoring/app.py
--------------------------
The proctoring service as a FastAPI application.

Contract (stable; the main application and any remote deployment use only this):
    POST /events              ingest one proctoring event (candidate auth)
    WS   /ws/{teacher_id}     live monitor stream (teacher auth)
    GET  /live/{exam_id}      live monitoring snapshot (examiner auth)
    GET  /health              liveness and bus state

Mounted at PROCTORING_MOUNT_PATH when PROCTORING_MODE=embedded; run as its own
process (services.proctoring.main:app) when PROCTORING_MODE=remote.
"""
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, WebSocket
from sqlalchemy.orm import Session

import auth
import database
import models
from modules.proctoring.schemas import ProctoringEventIngest
from services.proctoring import config
from services.proctoring.bus import get_bus
from services.proctoring.hub import serve_teacher_socket
from services.proctoring.service import ProctoringMonitorService

logger = logging.getLogger("examproctor.proctoring.app")


def create_proctoring_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # The service's own WebSocket route is only useful if this process is
        # subscribed to the bus and the bus is running: without this, a teacher
        # connected straight to /ws/{teacher_id} received nothing at all.
        from services.proctoring.hub import get_hub

        get_hub()
        await get_bus().start()
        logger.info("[PROCTORING_APP] bus started: %s", get_bus().health())
        try:
            yield
        finally:
            await get_bus().close()

    app = FastAPI(
        title="ExamProctor Proctoring Service",
        description="Proctoring event ingest, live monitoring and proctoring-owned state.",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.get("/health")
    def health():
        bus = get_bus()
        return {
            "status": "ok",
            "service": "proctoring",
            "mode": config.proctoring_mode(),
            "bus": bus.health(),
        }

    @app.post("/events")
    async def ingest_event(
        event_in: ProctoringEventIngest,
        db: Session = Depends(database.get_db),
        current_user: models.User = Depends(auth.require_student_api),
    ):
        return await ProctoringMonitorService.ingest_event(db, current_user, event_in)

    @app.get("/live/{exam_id}")
    def live_status(
        exam_id: int,
        page: int = 1,
        page_size: int = 100,
        db: Session = Depends(database.get_db),
        current_user: models.User = Depends(auth.require_examiner_api),
    ):
        return ProctoringMonitorService.live_status(
            db, exam_id, current_user, page=page, page_size=page_size
        )

    @app.websocket("/ws/{teacher_id}")
    async def teacher_socket(websocket: WebSocket, teacher_id: int):
        await serve_teacher_socket(websocket, teacher_id)

    return app
