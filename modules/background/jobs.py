"""
modules/background/jobs.py
--------------------------
What the queue is doing, in one place.

Before this, the only way to answer "is a job stuck" was a psql session: no page,
no metric, nothing in the log until a cycle happened to print a summary. On the
hosted deployment there is no shell at all, so a job that never moved was
invisible.

`job_counts` feeds the Prometheus gauges, `recent_jobs` feeds the admin view.
Both read the two job tables the worker drains: bulk imports and fan-outs
(result release, announcements, assignment email).
"""
from __future__ import annotations

from sqlalchemy import func

import models

JOB_MODELS = (
    ("bulk_import", models.BulkImportJob),
    ("fanout", models.NotificationFanoutJob),
)


def job_counts(db) -> dict:
    """{(kind, status): count} for every job table."""
    counts = {}
    for kind, model in JOB_MODELS:
        rows = db.query(model.status, func.count(model.id)).group_by(model.status).all()
        for status_value, count in rows:
            counts[(kind, status_value or "unknown")] = int(count)
    return counts


def recent_jobs(db, limit: int = 25) -> list:
    """The newest jobs across both tables, newest first."""
    items = []
    for kind, model in JOB_MODELS:
        query = db.query(model).order_by(model.id.desc()).limit(limit)
        for job in query:
            items.append(_describe(kind, job))
    items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return items[:limit]


def _describe(kind: str, job) -> dict:
    if kind == "bulk_import":
        return {
            "kind": kind,
            "id": job.id,
            "status": job.status,
            "group_id": job.group_id,
            "total": job.total_rows,
            "processed": job.processed_rows,
            "imported": getattr(job, "imported", None),
            "failed": getattr(job, "failed", None),
            "error": (job.error_message or "")[:500] or None,
            "created_at": job.created_at.isoformat() if getattr(job, "created_at", None) else None,
            "finished_at": job.finished_at.isoformat() if getattr(job, "finished_at", None) else None,
        }
    return {
        "kind": kind,
        "id": job.id,
        "status": job.status,
        "job_kind": getattr(job, "kind", None),
        "exam_id": job.exam_id,
        "total": job.total_candidates,
        "processed": job.processed_candidates,
        "notified": job.notified,
        "skipped": job.skipped,
        "error": (getattr(job, "error_message", None) or "")[:500] or None,
        "created_at": job.created_at.isoformat() if getattr(job, "created_at", None) else None,
        "finished_at": job.finished_at.isoformat() if getattr(job, "finished_at", None) else None,
    }
