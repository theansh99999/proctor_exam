"""
services/proctoring/client.py
-----------------------------
How the main application reaches the proctoring service.

PROCTORING_MODE=embedded (default) - EmbeddedProctoringClient calls the service
in-process with the request's own database session. No HTTP hop, no new failure
mode, identical behaviour to before the split.

PROCTORING_MODE=remote - RemoteProctoringClient forwards the same calls to
PROCTORING_BASE_URL over HTTP, passing the caller's own bearer token so the
service authenticates the real user with the shared JWT secret.

Switching modes is a configuration change, not a code change.
"""
import logging
from typing import Any, Dict, Optional

import httpx
from fastapi import HTTPException

from modules.proctoring.schemas import ProctoringEventIngest
from services.proctoring import config
from services.proctoring.service import ProctoringMonitorService

logger = logging.getLogger("examproctor.proctoring.client")


class ProctoringClient:
    mode = "abstract"

    async def ingest_event(
        self,
        *,
        payload: Dict[str, Any],
        db=None,
        candidate=None,
        token: Optional[str] = None,
    ) -> Dict[str, Any]:
        raise NotImplementedError

    def live_status(
        self,
        *,
        exam_id: int,
        db=None,
        viewer=None,
        token: Optional[str] = None,
        page: int = 1,
        page_size: int = 100,
    ) -> Dict[str, Any]:
        raise NotImplementedError

    async def live_status_async(
        self,
        *,
        exam_id: int,
        db=None,
        viewer=None,
        token: Optional[str] = None,
        page: int = 1,
        page_size: int = 100,
    ) -> Dict[str, Any]:
        """Async twin of live_status, for routes that are already async."""
        return self.live_status(
            exam_id=exam_id, db=db, viewer=viewer, token=token, page=page, page_size=page_size
        )


class EmbeddedProctoringClient(ProctoringClient):
    mode = config.EMBEDDED

    async def ingest_event(self, *, payload, db=None, candidate=None, token=None):
        event_in = payload if isinstance(payload, ProctoringEventIngest) else ProctoringEventIngest(**payload)
        return await ProctoringMonitorService.ingest_event(db, candidate, event_in)

    def live_status(self, *, exam_id, db=None, viewer=None, token=None, page=1, page_size=100):
        return ProctoringMonitorService.live_status(db, exam_id, viewer, page=page, page_size=page_size)


class RemoteProctoringClient(ProctoringClient):
    mode = config.REMOTE

    def __init__(self, base_url: Optional[str] = None, timeout: Optional[float] = None) -> None:
        self.base_url = (base_url or config.base_url()).rstrip("/")
        self.timeout = timeout or config.request_timeout()

    def _headers(self, token: Optional[str]) -> Dict[str, str]:
        return {"Authorization": f"Bearer {token}"} if token else {}

    async def _request(self, method: str, path: str, token: Optional[str], json_body=None):
        url = f"{self.base_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.request(method, url, headers=self._headers(token), json=json_body)
        except Exception as exc:
            logger.warning("[PROCTORING_CLIENT] %s %s failed: %s", method, url, exc)
            raise HTTPException(status_code=503, detail="Proctoring service is unavailable right now.")
        if response.status_code >= 500:
            raise HTTPException(status_code=502, detail="Proctoring service returned an error.")
        if response.status_code >= 400:
            detail = "Proctoring request was rejected."
            try:
                detail = response.json().get("detail", detail)
            except Exception:
                pass
            raise HTTPException(status_code=response.status_code, detail=detail)
        return response.json()

    async def ingest_event(self, *, payload, db=None, candidate=None, token=None):
        body = payload.model_dump() if isinstance(payload, ProctoringEventIngest) else dict(payload)
        return await self._request("POST", "/events", token, json_body=body)

    async def live_status_async(self, *, exam_id, db=None, viewer=None, token=None, page=1, page_size=100):
        return await self._request(
            "GET", f"/live/{exam_id}?page={page}&page_size={page_size}", token
        )

    def live_status(self, *, exam_id, db=None, viewer=None, token=None):
        # Sync callers in the monolith expect a plain dict; run the request on a
        # private event loop when there is no running one. asyncio.run creates
        # and closes that loop, so this also works from a worker thread where
        # get_event_loop() raises "There is no current event loop".
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._request("GET", f"/live/{exam_id}", token))
        raise RuntimeError(
            "live_status() cannot run inside a running event loop; await live_status_async() instead."
        )


_client: Optional[ProctoringClient] = None


def get_proctoring_client() -> ProctoringClient:
    global _client
    if _client is None:
        _client = RemoteProctoringClient() if config.is_remote() else EmbeddedProctoringClient()
    return _client


def reset_proctoring_client() -> None:
    global _client
    _client = None
