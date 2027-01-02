"""
modules/notifications/fanout.py
-------------------------------
Result-release notifications, as a job.

Releasing results used to send every candidate a notification inside the
request: 1,000 candidates took 2.5 s and 10,000 ran past 75 s, because the
per-candidate work grows with the notification tables. The teacher waited on a
button that looked broken.

Now the request flips the release flag, counts the candidates, and writes a
`notification_fanout_jobs` row. The background worker walks the cohort in
chunks, records its cursor after each chunk, and commits, so:

- the release is instant for the teacher,
- a killed worker resumes where it stopped instead of starting over,
- a re-run cannot duplicate a notification: every one carries the
  `result_released:<exam>:<student>` idempotency key that the notification
  service already checks.

A small cohort (SMALL_COHORT_LIMIT or fewer) still goes out synchronously, so a
class release behaves exactly as it did.
"""
import logging
from typing import Any, Dict, Optional

import models
from time_utils import utc_now

logger = logging.getLogger("examproctor.notifications.fanout")

# Above this many candidates the fan-out becomes a job.
SMALL_COHORT_LIMIT = 100

# Candidates per chunk. Each chunk commits, so the cursor is never far behind
# the work that has been done.
CHUNK_SIZE = 100

STALE_RUNNING_MINUTES = 15


def enqueue_result_release(db, exam, teacher, total_candidates: int) -> Optional["models.NotificationFanoutJob"]:
    """Queue a fan-out job for an exam whose results were just released."""
    job = models.NotificationFanoutJob(
        exam_id=exam.id,
        teacher_id=getattr(teacher, "id", None),
        organization_id=getattr(exam, "organization_id", None),
        status="queued",
        total_candidates=total_candidates,
        processed_candidates=0,
        notified=0,
        skipped=0,
        cursor_student_id=0,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def enqueue_announcement(db, announcement, candidate_ids, teacher) -> "models.NotificationFanoutJob":
    """Queue the delivery of one announcement to a cohort."""
    import json

    ids = sorted({int(cid) for cid in candidate_ids})
    job = models.NotificationFanoutJob(
        kind="announcement",
        announcement_id=announcement.id,
        exam_id=None,
        teacher_id=getattr(teacher, "id", None),
        organization_id=getattr(announcement, "organization_id", None),
        status="queued",
        total_candidates=len(ids),
        processed_candidates=0,
        notified=0,
        skipped=0,
        cursor_student_id=0,
        recipient_ids=json.dumps(ids),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def enqueue_lifecycle(db, exam, event_type, candidate_ids, extra_params=None, teacher=None) -> "models.NotificationFanoutJob":
    """Queue one assessment lifecycle notification for a cohort."""
    import json

    ids = sorted({int(cid) for cid in candidate_ids})
    job = models.NotificationFanoutJob(
        kind="lifecycle",
        exam_id=exam.id,
        event_type=event_type,
        payload=json.dumps(extra_params or {}),
        teacher_id=getattr(teacher, "id", None) or getattr(exam, "creator_id", None),
        organization_id=getattr(exam, "organization_id", None),
        status="queued",
        total_candidates=len(ids),
        processed_candidates=0,
        notified=0,
        skipped=0,
        cursor_student_id=0,
        recipient_ids=json.dumps(ids),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def send_small_cohort(db, exam, candidate_ids) -> Dict[str, int]:
    """Send the notifications inline for a cohort small enough to wait for."""
    from modules.notifications.service import NotificationService

    notified = 0
    skipped = 0
    for student_id in candidate_ids:
        result = NotificationService.trigger_evaluation_event(
            db=db, event_type="result_released", exam_id=exam.id, student_id=student_id
        )
        if isinstance(result, dict) and result.get("status") == "skipped":
            skipped += 1
        else:
            notified += 1
    return {"notified": notified, "skipped": skipped}


def claim_next_job(db) -> Optional["models.NotificationFanoutJob"]:
    """Take the oldest queued fan-out, atomically."""
    candidate = (
        db.query(models.NotificationFanoutJob)
        .filter(models.NotificationFanoutJob.status == "queued")
        .order_by(models.NotificationFanoutJob.id)
        .first()
    )
    if candidate is None:
        return None
    claimed = (
        db.query(models.NotificationFanoutJob)
        .filter(models.NotificationFanoutJob.id == candidate.id,
                models.NotificationFanoutJob.status == "queued")
        .update({"status": "running", "updated_at": utc_now()}, synchronize_session=False)
    )
    db.commit()
    if not claimed:
        return None
    db.refresh(candidate)
    return candidate


def requeue_stale_jobs(db, minutes: int = STALE_RUNNING_MINUTES) -> int:
    """A fan-out left running by a killed worker goes back in the queue.

    Safe to repeat: the cursor keeps what was already done and every
    notification carries an idempotency key.
    """
    from datetime import timedelta

    cutoff = utc_now() - timedelta(minutes=minutes)
    stale = (
        db.query(models.NotificationFanoutJob)
        .filter(
            models.NotificationFanoutJob.status == "running",
            models.NotificationFanoutJob.updated_at.isnot(None),
            models.NotificationFanoutJob.updated_at < cutoff,
        )
        .all()
    )
    for job in stale:
        job.status = "queued"
        job.error_message = "The fan-out was interrupted and has been queued again."
    if stale:
        db.commit()
    return len(stale)


def run_job(db, job, max_chunks: Optional[int] = None) -> "models.NotificationFanoutJob":
    """Send the notifications for one released exam, in chunks.

    Returns with the job finished when the cohort is exhausted, or still
    "running" when `max_chunks` stopped it early (the worker calls again).
    """
    from modules.notifications.service import NotificationService

    if (job.kind or "result_release") == "announcement":
        return _run_announcement_job(db, job, max_chunks=max_chunks)
    if job.kind == "lifecycle":
        return _run_lifecycle_job(db, job, max_chunks=max_chunks)
    if job.kind == "assignment_email":
        return _run_assignment_email_job(db, job, max_chunks=max_chunks)

    exam = db.query(models.Exam).filter_by(id=job.exam_id).first()
    if exam is None:
        job.status = "failed"
        job.error_message = "The assessment for this fan-out no longer exists."
        job.finished_at = utc_now()
        db.commit()
        return job

    job.status = "running"
    db.commit()

    chunks = 0
    while True:
        batch = (
            db.query(models.ExamResult.student_id)
            .filter(
                models.ExamResult.exam_id == job.exam_id,
                models.ExamResult.student_id > (job.cursor_student_id or 0),
            )
            .order_by(models.ExamResult.student_id)
            .limit(CHUNK_SIZE)
            .all()
        )
        if not batch:
            break
        student_ids = [row[0] for row in batch]
        try:
            # The whole chunk goes out in one batch: the recipient, preference and
            # idempotency lookups are done for the batch, not per candidate.
            result = NotificationService.send_bulk_evaluation_events(
                db, event_type="result_released", exam_id=job.exam_id, student_ids=student_ids
            )
            job.notified = (job.notified or 0) + int(result.get("notified", 0))
            job.skipped = (job.skipped or 0) + int(result.get("skipped", 0))
        except Exception as exc:  # one chunk must not stop the cohort
            logger.warning("[FANOUT] chunk failed for exam %s: %s", job.exam_id, exc)
            job.skipped = (job.skipped or 0) + len(student_ids)
        job.cursor_student_id = student_ids[-1]
        job.processed_candidates = (job.processed_candidates or 0) + len(student_ids)
        job.updated_at = utc_now()
        chunks += 1
        if max_chunks is not None and chunks >= max_chunks:
            # Hand the job back to the queue with its cursor: "running" means
            # "being worked on right now", and the worker only claims queued
            # jobs, so leaving it running would park the rest of the cohort
            # until the stale-job sweep.
            job.status = "queued"
            db.commit()
            return job
        db.commit()

    job.status = "done"
    job.finished_at = utc_now()
    db.commit()
    return job


def status_payload(job) -> Dict[str, Any]:
    total = job.total_candidates or 0
    processed = job.processed_candidates or 0
    return {
        "job_id": job.id,
        "kind": job.kind or "result_release",
        "event_type": job.event_type,
        "exam_id": job.exam_id,
        "status": job.status,
        "total_candidates": total,
        "processed_candidates": processed,
        "notified": job.notified or 0,
        "skipped": job.skipped or 0,
        "percent": int(round((processed / total) * 100)) if total else 0,
        "error_message": job.error_message,
    }

def _run_announcement_job(db, job, max_chunks=None) -> "models.NotificationFanoutJob":
    """Deliver one announcement in chunks, from its stored recipient list."""
    import json

    from modules.notifications.service import NotificationService

    announcement = db.query(models.Announcement).filter_by(id=job.announcement_id).first()
    if announcement is None:
        job.status = "failed"
        job.error_message = "The announcement for this delivery no longer exists."
        job.finished_at = utc_now()
        db.commit()
        return job

    recipient_ids = sorted(json.loads(job.recipient_ids or "[]"))
    channels = ["in_app", "email"] if announcement.channel == "both" else [announcement.channel]

    job.status = "running"
    db.commit()

    chunks = 0
    while True:
        batch = [cid for cid in recipient_ids if cid > (job.cursor_student_id or 0)][:CHUNK_SIZE]
        if not batch:
            break
        try:
            result = NotificationService.send_bulk_announcement(
                db, announcement, batch, channels, job.organization_id, chunk_size=CHUNK_SIZE
            )
            job.notified = (job.notified or 0) + int(result.get("notified", 0))
            job.skipped = (job.skipped or 0) + int(result.get("skipped", 0))
        except Exception as exc:  # one chunk must not stop the delivery
            logger.warning("[FANOUT] announcement chunk failed for %s: %s", job.announcement_id, exc)
            job.skipped = (job.skipped or 0) + len(batch)
        job.cursor_student_id = batch[-1]
        job.processed_candidates = (job.processed_candidates or 0) + len(batch)
        job.updated_at = utc_now()
        chunks += 1
        if max_chunks is not None and chunks >= max_chunks:
            job.status = "queued"
            db.commit()
            return job
        db.commit()

    job.status = "done"
    job.finished_at = utc_now()
    db.commit()
    announcement.status = "sent"
    db.commit()
    return job


ASSIGNMENT_EMAIL_CHUNK = 50


def enqueue_assignment_email(db, exam, teacher, emails, **params) -> "models.NotificationFanoutJob":
    """Queue the "you have been assigned an exam" emails for a cohort.

    This used to run as a FastAPI BackgroundTask: the response returned, and a
    threadpool thread then opened SMTP connections for the whole cohort. On a
    slow or greylisting mail server that thread was held for minutes, and a few
    of those exhaust the threadpool for every other request. It is a job now, so
    the worker sends it, and a crash resumes from the cursor instead of starting
    the cohort again.
    """
    import json

    clean = sorted({e.strip() for e in (emails or []) if e and e.strip()})
    job = models.NotificationFanoutJob(
        kind="assignment_email",
        exam_id=getattr(exam, "id", None),
        teacher_id=getattr(teacher, "id", None),
        organization_id=getattr(exam, "organization_id", None),
        status="queued",
        total_candidates=len(clean),
        processed_candidates=0,
        notified=0,
        skipped=0,
        cursor_student_id=0,
        recipient_ids=json.dumps([]),
        payload=json.dumps({"emails": clean, **params}, default=str),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def _run_assignment_email_job(db, job, max_chunks=None) -> "models.NotificationFanoutJob":
    """Send the assignment emails, chunk by chunk, resuming from the cursor."""
    import json

    import email_service

    try:
        payload = json.loads(job.payload or "{}")
    except ValueError:
        payload = {}
    emails = payload.get("emails") or []
    if not emails:
        job.status = "done"
        job.finished_at = utc_now()
        db.commit()
        return job

    job.status = "running"
    db.commit()

    chunks = 0
    while True:
        start = int(job.cursor_student_id or 0)
        batch = emails[start:start + ASSIGNMENT_EMAIL_CHUNK]
        if not batch:
            break
        try:
            html_by_email = [
                (
                    address,
                    f"📋 New Exam Assigned: {payload.get('exam_title', 'Exam')}",
                    email_service.build_exam_assigned_html(
                        student_email=address,
                        exam_title=payload.get("exam_title", "Exam"),
                        group_name=payload.get("group_name", "Your group"),
                        teacher_name=payload.get("teacher_name", "Your examiner"),
                        start_time=_parse_dt(payload.get("start_time")),
                        end_time=_parse_dt(payload.get("end_time")),
                        duration_minutes=int(payload.get("duration_minutes") or 60),
                        dashboard_url=payload.get("dashboard_url") or "",
                    ),
                )
                for address in batch
            ]
            sent = email_service.send_emails(html_by_email)
            job.notified = (job.notified or 0) + int(sent)
            job.skipped = (job.skipped or 0) + max(0, len(batch) - int(sent))
        except Exception as exc:  # one chunk must not stop the cohort
            logger.warning("[FANOUT] assignment email chunk failed for exam %s: %s", job.exam_id, exc)
            job.skipped = (job.skipped or 0) + len(batch)
        job.cursor_student_id = start + len(batch)
        job.processed_candidates = (job.processed_candidates or 0) + len(batch)
        job.updated_at = utc_now()
        chunks += 1
        db.commit()
        if max_chunks is not None and chunks >= max_chunks:
            job.status = "queued"
            db.commit()
            return job

    job.status = "done"
    job.finished_at = utc_now()
    db.commit()
    return job


def _parse_dt(value):
    """ISO string back to a datetime; the payload is JSON."""
    from datetime import datetime
    if isinstance(value, datetime):
        return value
    if not value:
        return utc_now()
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return utc_now()


def _run_lifecycle_job(db, job, max_chunks=None) -> "models.NotificationFanoutJob":
    """Deliver one assessment lifecycle notification, in chunks."""
    import json

    from modules.notifications.service import NotificationService

    exam = db.query(models.Exam).filter_by(id=job.exam_id).first()
    if exam is None:
        job.status = "failed"
        job.error_message = "The assessment for this notification no longer exists."
        job.finished_at = utc_now()
        db.commit()
        return job

    try:
        extra_params = json.loads(job.payload or "{}")
    except ValueError:
        extra_params = {}
    recipient_ids = sorted(json.loads(job.recipient_ids or "[]"))
    event_type = job.event_type or "assessment_published"

    job.status = "running"
    db.commit()

    chunks = 0
    while True:
        batch = [cid for cid in recipient_ids if cid > (job.cursor_student_id or 0)][:CHUNK_SIZE]
        if not batch:
            break
        try:
            result = NotificationService.send_bulk_lifecycle_events(
                db,
                event_type=event_type,
                exam_id=job.exam_id,
                candidate_ids=batch,
                extra_params=extra_params,
                chunk_size=CHUNK_SIZE,
            )
            job.notified = (job.notified or 0) + int(result.get("notified", 0))
            job.skipped = (job.skipped or 0) + int(result.get("skipped", 0))
        except Exception as exc:  # one chunk must not stop the cohort
            logger.warning("[FANOUT] lifecycle chunk failed for exam %s: %s", job.exam_id, exc)
            job.skipped = (job.skipped or 0) + len(batch)
        job.cursor_student_id = batch[-1]
        job.processed_candidates = (job.processed_candidates or 0) + len(batch)
        job.updated_at = utc_now()
        chunks += 1
        if max_chunks is not None and chunks >= max_chunks:
            job.status = "queued"
            db.commit()
            return job
        db.commit()

    job.status = "done"
    job.finished_at = utc_now()
    db.commit()
    return job
