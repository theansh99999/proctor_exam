"""
services/proctoring/service.py
------------------------------
The proctoring service's public surface, used by the embedded client and by the
service's own HTTP endpoints.

It wraps the existing ingest pipeline rather than reimplementing it: scoring,
debouncing, policy filtering and auto-submit already work and are covered by
tests, and the service's job for now is to own the boundary around them. After
each ingest the outcome is mirrored into the proctoring-owned tables, and the
live event goes out on the bus instead of straight to a local socket dict.
"""
import logging
from typing import Any, Dict, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

import models
from modules.proctoring.schemas import ProctoringEventIngest
from modules.proctoring.service import ProctoringService as CoreProctoringService
from services.proctoring import store

logger = logging.getLogger("examproctor.proctoring.service")


def _policy_payload(policy: Optional[models.ProctoringPolicy]) -> Optional[Dict[str, Any]]:
    if policy is None:
        return None
    return {
        "webcam_required": policy.webcam_required,
        "microphone_required": policy.microphone_required,
        "face_detection": policy.face_detection,
        "multiple_face_detection": policy.multiple_face_detection,
        "tab_switch_detection": policy.tab_switch_detection,
        "fullscreen_required": policy.fullscreen_required,
        "copy_paste_restricted": policy.copy_paste_restricted,
        "browser_focus_monitoring": policy.browser_focus_monitoring,
        "warning_threshold": policy.warning_threshold,
        "violation_threshold": policy.violation_threshold,
        "auto_submit_threshold": policy.auto_submit_threshold,
    }


class ProctoringMonitorService:
    """Service entry points. Both are safe to call from the monolith."""

    # Policy helpers the assessment pages still call directly. Delegated rather
    # than reimplemented so there is one policy implementation.
    get_or_create_policy = staticmethod(CoreProctoringService.get_or_create_policy)
    update_policy = staticmethod(CoreProctoringService.update_policy)
    is_feature_enabled = staticmethod(CoreProctoringService.is_feature_enabled)
    calculate_integrity_score = staticmethod(CoreProctoringService.calculate_integrity_score)
    review_event = staticmethod(CoreProctoringService.review_event)

    @staticmethod
    async def ingest_event(db: Session, candidate: models.User, event_in: ProctoringEventIngest) -> Dict[str, Any]:
        """
        Ingest one proctoring event.

        The core pipeline stays the writer for cheat_flags and exam_sessions;
        the service mirrors the outcome into its own tables and publishes the
        live alert. A mirroring failure is logged and never fails the
        candidate's request.
        """
        result = await CoreProctoringService.ingest_event(db, candidate, event_in)
        try:
            store.mirror_ingest_result(db, candidate, event_in, result)
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            logger.warning("[PROCTORING_SERVICE] Could not mirror event into proctoring tables: %s", exc)
        return result

    @staticmethod
    def live_status(
        db: Session,
        exam_id: int,
        viewer: models.User,
        page: int = 1,
        page_size: int = 100,
    ) -> Dict[str, Any]:
        """Live monitoring payload built from the service's own tables."""
        exam = db.query(models.Exam).filter_by(id=exam_id).first()
        if not exam:
            raise HTTPException(status_code=404, detail="Assessment not found")

        if getattr(viewer, "role", None) != "super_admin":
            if viewer.organization_id and exam.organization_id and viewer.organization_id != exam.organization_id:
                raise HTTPException(
                    status_code=403,
                    detail="Not authorized to view assessment outside your organization",
                )

        store.sync_sessions_from_core(db, exam_id)
        snapshot = store.live_snapshot(db, exam_id, page=page, page_size=page_size)
        # get_or_create, not a bare query: the monolith's live payload always
        # carried a policy (it created the category default on first read), and
        # an examiner UI reads those keys. Returning None here made the same
        # endpoint answer differently in embedded and remote mode.
        policy = ProctoringMonitorService.get_or_create_policy(db, exam)
        snapshot["title"] = exam.title
        snapshot["policy"] = _policy_payload(policy)
        return snapshot
