"""
services/proctoring/store.py
----------------------------
Persistence for the tables the proctoring service owns.

Two rules shape this module:

1. Nothing is deleted. Sessions and events are only created or updated.
2. The service never writes a core table. During the transition the core ingest
   pipeline is still the writer for cheat_flags/exam_sessions; this module reads
   those rows to mirror them into the proctoring tables. When the cutover
   happens, only the readers in this file change.

Every function takes the SQLAlchemy session explicitly so the service can run
inside the monolith (shared session) or as its own process (its own session).
"""
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

import models
from time_utils import to_utc, to_utc_iso, utc_now
from services.proctoring.models import ProctoringEvent, ProctoringSession

logger = logging.getLogger("examproctor.proctoring.store")


def _iso(value) -> Optional[str]:
    return to_utc_iso(value) if value else None


# ── Sessions ──────────────────────────────────────────────────────────────────
def get_session_row(
    db: Session, exam_id: int, student_id: int, attempt_number: int = 1
) -> Optional[ProctoringSession]:
    return (
        db.query(ProctoringSession)
        .filter_by(exam_id=exam_id, student_id=student_id, attempt_number=attempt_number or 1)
        .first()
    )


def upsert_session(
    db: Session,
    *,
    exam_id: int,
    student_id: int,
    attempt_number: int = 1,
    commit: bool = True,
    **fields: Any,
) -> ProctoringSession:
    """Create or update the service's snapshot row for one candidate attempt."""
    now = utc_now()
    row = get_session_row(db, exam_id, student_id, attempt_number)
    if row is None:
        row = ProctoringSession(
            exam_id=exam_id,
            student_id=student_id,
            attempt_number=attempt_number or 1,
            created_at=now,
            updated_at=now,
            event_count=0,
            valid_event_count=0,
        )
        db.add(row)
    for key, value in fields.items():
        if value is not None and hasattr(row, key):
            setattr(row, key, value)
    row.updated_at = now
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def apply_core_session(db: Session, core_session: Any, commit: bool = False) -> ProctoringSession:
    """Mirror a core exam_sessions row into the service's snapshot table."""
    return upsert_session(
        db,
        exam_id=core_session.exam_id,
        student_id=core_session.student_id,
        attempt_number=core_session.attempt_number or 1,
        exam_session_id=core_session.id,
        status=core_session.status,
        started_at=core_session.started_at,
        overall_deadline=core_session.overall_deadline,
        submitted_at=getattr(core_session, "submitted_at", None),
        current_question_index=core_session.current_question_index,
        integrity_score=core_session.integrity_score,
        risk_level=core_session.risk_level,
        proctoring_status=core_session.proctoring_status,
        commit=commit,
    )


def sync_sessions_from_core(db: Session, exam_id: int) -> List[ProctoringSession]:
    """
    Refresh the service's snapshots for one assessment from the core candidate
    engine.

    This is the one place the service reads core tables. It exists so the live
    view is complete (a candidate with no violations must still appear) before
    the candidate engine starts publishing its own session events. It only
    reads; the rows it produces belong to the service.
    """
    # Only the candidates whose snapshot is missing or out of date are read.
    # Syncing every row on every poll cost 1.5 s at 10,000 candidates; after the
    # first sync this query usually returns nothing at all.
    core = models.ExamSession
    snap = ProctoringSession
    stale = (
        db.query(core)
        .outerjoin(
            snap,
            (snap.exam_id == core.exam_id)
            & (snap.student_id == core.student_id)
            & (snap.attempt_number == func.coalesce(core.attempt_number, 1)),
        )
        .filter(
            core.exam_id == exam_id,
            # A null on the core row never overwrites the snapshot (that is what
            # the upsert does), so a null is not a difference. Comparing the raw
            # columns instead marked every row stale for ever, because the
            # snapshot's defaults (question index 1, status "normal") differ from
            # a core null.
            or_(
                snap.id.is_(None),
                and_(core.id.is_not(None), snap.exam_session_id.is_distinct_from(core.id)),
                and_(core.status.is_not(None), snap.status.is_distinct_from(core.status)),
                and_(
                    core.submitted_at.is_not(None),
                    snap.submitted_at.is_distinct_from(core.submitted_at),
                ),
                and_(core.started_at.is_not(None), snap.started_at.is_distinct_from(core.started_at)),
                and_(
                    core.overall_deadline.is_not(None),
                    snap.overall_deadline.is_distinct_from(core.overall_deadline),
                ),
                and_(
                    core.current_question_index.is_not(None),
                    snap.current_question_index.is_distinct_from(core.current_question_index),
                ),
                and_(core.integrity_score.is_not(None), snap.integrity_score.is_distinct_from(core.integrity_score)),
                and_(core.risk_level.is_not(None), snap.risk_level.is_distinct_from(core.risk_level)),
                and_(
                    core.proctoring_status.is_not(None),
                    snap.proctoring_status.is_distinct_from(core.proctoring_status),
                ),
            ),
        )
        .all()
    )

    if not stale:
        return []

    core_sessions = stale

    # One read of the existing snapshots instead of a SELECT per candidate, and
    # one commit instead of a flush per row: at 10,000 candidates the per-row
    # version made the live-status call take 13 seconds.
    stale_keys = {(row.student_id, row.attempt_number or 1) for row in core_sessions}
    existing = {
        (row.student_id, row.attempt_number or 1): row
        for row in db.query(ProctoringSession)
        .filter(ProctoringSession.exam_id == exam_id)
        .all()
        if (row.student_id, row.attempt_number or 1) in stale_keys
    }

    now = utc_now()
    rows: List[ProctoringSession] = []
    for core_session in core_sessions:
        attempt = core_session.attempt_number or 1
        key = (core_session.student_id, attempt)
        row = existing.get(key)
        if row is None:
            row = ProctoringSession(
                exam_id=exam_id,
                student_id=core_session.student_id,
                attempt_number=attempt,
                created_at=now,
                updated_at=now,
                event_count=0,
                valid_event_count=0,
            )
            db.add(row)
            existing[key] = row
        for name, value in (
            ("exam_session_id", core_session.id),
            ("status", core_session.status),
            ("started_at", core_session.started_at),
            ("overall_deadline", core_session.overall_deadline),
            ("submitted_at", getattr(core_session, "submitted_at", None)),
            ("current_question_index", core_session.current_question_index),
            ("integrity_score", core_session.integrity_score),
            ("risk_level", core_session.risk_level),
            ("proctoring_status", core_session.proctoring_status),
        ):
            if value is not None and hasattr(row, name):
                setattr(row, name, value)
        row.updated_at = now
        rows.append(row)
    db.commit()
    return rows


# ── Events ────────────────────────────────────────────────────────────────────
def get_event_by_legacy_flag(db: Session, legacy_flag_id: int) -> Optional[ProctoringEvent]:
    return db.query(ProctoringEvent).filter_by(legacy_flag_id=legacy_flag_id).first()


def record_event(
    db: Session,
    *,
    exam_id: int,
    student_id: int,
    event_type: str,
    severity: str = "medium",
    description: Optional[str] = None,
    event_metadata: Optional[str] = None,
    validation_status: str = "valid",
    occurred_at=None,
    exam_session_id: Optional[int] = None,
    proctoring_session_id: Optional[int] = None,
    legacy_flag_id: Optional[int] = None,
    source: str = "api",
    commit: bool = True,
) -> ProctoringEvent:
    """Append one event. Idempotent when a legacy_flag_id is supplied."""
    if legacy_flag_id is not None:
        existing = get_event_by_legacy_flag(db, legacy_flag_id)
        if existing is not None:
            return existing

    now = utc_now()
    row = ProctoringEvent(
        exam_id=exam_id,
        student_id=student_id,
        exam_session_id=exam_session_id,
        proctoring_session_id=proctoring_session_id,
        event_type=event_type,
        severity=severity or "medium",
        description=description,
        event_metadata=event_metadata,
        validation_status=validation_status or "valid",
        is_resolved=False,
        review_decision="unreviewed",
        occurred_at=to_utc(occurred_at) or now,
        recorded_at=now,
        legacy_flag_id=legacy_flag_id,
        source=source,
    )
    db.add(row)

    if proctoring_session_id is not None:
        session_row = db.query(ProctoringSession).filter_by(id=proctoring_session_id).first()
        if session_row is not None:
            session_row.event_count = (session_row.event_count or 0) + 1
            if (validation_status or "valid") == "valid":
                session_row.valid_event_count = (session_row.valid_event_count or 0) + 1
            session_row.last_event_at = row.occurred_at
            session_row.updated_at = now

    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def mirror_ingest_result(db: Session, candidate: Any, event_in: Any, result: Dict[str, Any]) -> Optional[ProctoringEvent]:
    """
    Mirror one ingest result into the service's tables.

    The core pipeline already decided and stored the flag; this only copies the
    outcome across so the service owns a complete event log. Failures are the
    caller's to log: an outage here must never fail the candidate's request.
    """
    flag_id = (result or {}).get("flag_id")
    if not flag_id:
        return None

    flag = db.query(models.CheatFlag).filter_by(id=flag_id).first()
    if flag is None:
        return None

    session_row = None
    if flag.exam_session_id:
        core_session = db.query(models.ExamSession).filter_by(id=flag.exam_session_id).first()
        if core_session is not None:
            session_row = apply_core_session(db, core_session, commit=False)
    if session_row is None:
        core_session = (
            db.query(models.ExamSession)
            .filter_by(exam_id=flag.exam_id, student_id=flag.student_id)
            .order_by(models.ExamSession.attempt_number.desc())
            .first()
        )
        if core_session is not None:
            session_row = apply_core_session(db, core_session, commit=False)

    return record_event(
        db,
        exam_id=flag.exam_id,
        student_id=flag.student_id,
        exam_session_id=flag.exam_session_id,
        proctoring_session_id=session_row.id if session_row else None,
        event_type=flag.event_type or "tab_switch",
        severity=flag.severity or "medium",
        description=flag.description,
        event_metadata=flag.event_metadata,
        validation_status=flag.validation_status or "valid",
        occurred_at=flag.timestamp,
        legacy_flag_id=flag.id,
        source="ingest",
    )


# ── Read models ───────────────────────────────────────────────────────────────
def _session_payload(row: ProctoringSession, student=None) -> Dict[str, Any]:
    now = utc_now()
    deadline = to_utc(row.overall_deadline)
    remaining = max(0, int((deadline - now).total_seconds())) if deadline else None
    return {
        "proctoring_session_id": row.id,
        # session_id keeps the key the monolith's live payload has always used,
        # so an examiner UI or API client reads the same shape in both modes.
        "session_id": row.exam_session_id,
        "student_name": getattr(student, "name", None) or "Unknown",
        "student_email": getattr(student, "email", "") or "",
        "exam_session_id": row.exam_session_id,
        "exam_id": row.exam_id,
        "student_id": row.student_id,
        "attempt_number": row.attempt_number,
        "status": row.status,
        "started_at": _iso(row.started_at),
        "remaining_seconds": remaining,
        "current_question_index": row.current_question_index,
        "integrity_score": row.integrity_score if row.integrity_score is not None else 100.0,
        "risk_level": row.risk_level or "low",
        "proctoring_status": row.proctoring_status or "normal",
        "event_count": row.event_count or 0,
        "valid_event_count": row.valid_event_count or 0,
        "last_event_at": _iso(row.last_event_at),
    }


def _event_payload(row: ProctoringEvent) -> Dict[str, Any]:
    return {
        "id": row.id,
        "legacy_flag_id": row.legacy_flag_id,
        "exam_id": row.exam_id,
        "student_id": row.student_id,
        "exam_session_id": row.exam_session_id,
        "event_type": row.event_type,
        "severity": row.severity,
        "description": row.description,
        "event_metadata": row.event_metadata,
        "validation_status": row.validation_status,
        "review_decision": row.review_decision or "unreviewed",
        "occurred_at": _iso(row.occurred_at),
    }


def live_snapshot(
    db: Session,
    exam_id: int,
    event_limit: int = 100,
    page: int = 1,
    page_size: int = 100,
) -> Dict[str, Any]:
    """The live monitoring payload: one page of sessions plus the newest events.

    Paginated because the payload is the whole cohort otherwise: at 10,000
    candidates this answered with a 4 MB document that no monitor can draw.
    """
    try:
        page_size = int(page_size or 100)
    except (TypeError, ValueError):
        page_size = 100
    page_size = max(1, min(page_size, 500))

    total_sessions = (
        db.query(ProctoringSession).filter(ProctoringSession.exam_id == exam_id).count()
    )
    total_pages = max(1, (total_sessions + page_size - 1) // page_size)
    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    page = max(1, min(page, total_pages))

    sessions = (
        db.query(ProctoringSession)
        .filter(ProctoringSession.exam_id == exam_id)
        .order_by(ProctoringSession.started_at.desc(), ProctoringSession.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    events = (
        db.query(ProctoringEvent)
        .filter(ProctoringEvent.exam_id == exam_id)
        .order_by(ProctoringEvent.occurred_at.desc())
        .limit(event_limit)
        .all()
    )
    total_violations = (
        db.query(ProctoringEvent)
        .filter(ProctoringEvent.exam_id == exam_id, ProctoringEvent.validation_status == "valid")
        .count()
    )
    students = {}
    student_ids = [row.student_id for row in sessions if row.student_id is not None]
    if student_ids:
        students = {
            user.id: user
            for user in db.query(models.User).filter(models.User.id.in_(student_ids)).all()
        }
    return {
        "exam_id": exam_id,
        "source": "proctoring_service",
        "active_candidates": [_session_payload(row, students.get(row.student_id)) for row in sessions],
        "recent_events": [_event_payload(row) for row in events],
        "total_candidates": total_sessions,
        "total_violations": total_violations,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "has_more": page < total_pages,
    }
