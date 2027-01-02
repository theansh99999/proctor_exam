"""
modules/proctoring/router.py
----------------------------
FastAPI endpoints for:
1. Assessment Proctoring Policies (CRUD)
2. Real-time Proctoring Event Ingestion (Debounced & Scored)
3. Examiner Live-Status Monitoring
4. Examiner Violation Review Workflow
"""
import json
from typing import List
from limiter import limiter, user_key
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

import database, models, auth
from modules.proctoring.schemas import (
    ProctoringPolicyResponse,
    ProctoringPolicyUpdate,
    ProctoringEventIngest,
    ProctoringEventReview,
    ProctoringEventResponse,
    SessionIntegritySummary
)
from modules.proctoring.service import ProctoringService
from core.rbac import verify_org_access

router = APIRouter(tags=["Proctoring & Exam Integrity"])

def to_policy_response(p: models.ProctoringPolicy) -> ProctoringPolicyResponse:
    rw = None
    if p.risk_weights:
        try:
            rw = json.loads(p.risk_weights) if isinstance(p.risk_weights, str) else p.risk_weights
        except Exception:
            rw = None
    return ProctoringPolicyResponse(
        id=p.id,
        exam_id=p.exam_id,
        webcam_required=p.webcam_required,
        microphone_required=p.microphone_required,
        face_detection=p.face_detection,
        multiple_face_detection=p.multiple_face_detection,
        tab_switch_detection=p.tab_switch_detection,
        fullscreen_required=p.fullscreen_required,
        copy_paste_restricted=p.copy_paste_restricted,
        browser_focus_monitoring=p.browser_focus_monitoring,
        warning_threshold=p.warning_threshold,
        violation_threshold=p.violation_threshold,
        auto_submit_threshold=p.auto_submit_threshold or 0,
        look_away_threshold_seconds=p.look_away_threshold_seconds if p.look_away_threshold_seconds else 5,
        phone_detection=bool(p.phone_detection) if p.phone_detection is not None else True,
        risk_weights=rw,
        created_at=p.created_at,
        updated_at=p.updated_at
    )

# ── 1. Policy Management ───────────────────────────────────────────────────────
@router.get("/api/v1/assessments/{exam_id}/proctoring-policy", response_model=ProctoringPolicyResponse)
def get_assessment_proctoring_policy(
    exam_id: int,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_auth_api)
):
    """Retrieves proctoring policy for assessment."""
    exam = db.query(models.Exam).filter_by(id=exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Assessment not found")
    if not verify_org_access(current_user, exam.organization_id):
        raise HTTPException(status_code=403, detail="Not authorized to view this assessment")
    p = ProctoringService.get_or_create_policy(db, exam)
    return to_policy_response(p)

@router.put("/api/v1/assessments/{exam_id}/proctoring-policy", response_model=ProctoringPolicyResponse)
def update_assessment_proctoring_policy(
    exam_id: int,
    policy_in: ProctoringPolicyUpdate,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_examiner_api)
):
    """Updates proctoring policy for assessment (Examiners / Admins only)."""
    exam = db.query(models.Exam).filter_by(id=exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Assessment not found")
    p = ProctoringService.update_policy(db, exam, policy_in, current_user)
    return to_policy_response(p)

# ── 2. Event Ingestion ─────────────────────────────────────────────────────────
@router.post("/api/v1/proctoring/events")
@limiter.limit("2/second", key_func=user_key)
async def ingest_proctoring_event(
    event_in: ProctoringEventIngest,
    request: Request,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_student_api)
):
    """Ingests a proctoring violation from the candidate browser during exam.

    Goes through the proctoring service client so the endpoint works in both
    modes: embedded runs the service in this process, remote forwards to the
    deployed service. Calling the service directly here meant that in remote
    mode events were still handled by the monolith, so the deployed service
    never saw them and a teacher connected straight to its /ws route received
    nothing.
    """
    from services.proctoring.client import get_proctoring_client

    auth_header = request.headers.get("authorization", "")
    token = auth_header[7:] if auth_header.lower().startswith("bearer ") else auth_header
    return await get_proctoring_client().ingest_event(
        payload=event_in.model_dump(),
        db=db,
        candidate=current_user,
        token=token or None,
    )

# ── 3. Live Monitoring ─────────────────────────────────────────────────────────
@router.get("/api/v1/proctoring/assessments/{exam_id}/live-status")
async def get_live_monitoring_status(
    exam_id: int,
    request: Request,
    page: int = 1,
    page_size: int = 100,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_examiner_api)
):
    """Returns active candidate sessions, violation counts and risk levels.

    Same mode switch as ingest: embedded answers from this process, remote asks
    the deployed proctoring service, which owns live proctoring state.
    """
    from services.proctoring.client import get_proctoring_client

    auth_header = request.headers.get("authorization", "")
    token = auth_header[7:] if auth_header.lower().startswith("bearer ") else auth_header
    return await get_proctoring_client().live_status_async(
        exam_id=exam_id,
        db=db,
        viewer=current_user,
        token=token or None,
        page=page,
        page_size=page_size,
    )

# ── 4. Session Event History & Timeline ───────────────────────────────────────
@router.get("/api/v1/proctoring/sessions/{session_id}/events", response_model=List[ProctoringEventResponse])
def get_session_proctoring_events(
    session_id: int,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_examiner_api)
):
    """Retrieves all proctoring events for a specific candidate exam session."""
    sess = db.query(models.ExamSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Exam session not found")
    exam = db.query(models.Exam).filter_by(id=sess.exam_id).first()
    if exam is None or not verify_org_access(current_user, exam.organization_id):
        raise HTTPException(status_code=403, detail="Not authorized to view this session")

    flags = db.query(models.CheatFlag).filter_by(
        exam_id=sess.exam_id,
        student_id=sess.student_id
    ).order_by(models.CheatFlag.timestamp.asc()).all()

    cand = db.query(models.User).filter_by(id=sess.student_id).first()
    results = []
    for f in flags:
        resp = ProctoringEventResponse(
            id=f.id,
            exam_id=f.exam_id,
            student_id=f.student_id,
            student_name=cand.name if cand else "Candidate",
            exam_session_id=f.exam_session_id,
            timestamp=f.timestamp,
            event_type=f.event_type or "tab_switch",
            description=f.description,
            severity=f.severity or "medium",
            event_metadata=f.event_metadata,
            validation_status=f.validation_status or "valid",
            is_resolved=f.is_resolved or False,
            review_decision=f.review_decision or "unreviewed",
            reviewer_notes=f.reviewer_notes,
            reviewed_by=f.reviewed_by,
            reviewed_at=f.reviewed_at
        )
        results.append(resp)
    return results

# ── 5. Examiner Review Action ─────────────────────────────────────────────────
@router.put("/api/v1/proctoring/events/{event_id}/review")
def review_proctoring_event(
    event_id: int,
    review_in: ProctoringEventReview,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_examiner_api)
):
    """Examiner marks event as legitimate, suspicious or inconclusive with notes."""
    flag = ProctoringService.review_event(db, event_id, review_in, current_user)
    return {
        "status": "reviewed",
        "flag_id": flag.id,
        "review_decision": flag.review_decision,
        "reviewer_notes": flag.reviewer_notes,
        "reviewed_by": flag.reviewed_by
    }
