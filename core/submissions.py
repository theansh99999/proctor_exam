"""
core/submissions.py
-------------------
Read helpers for a table that can now hold more than one row per candidate and
assessment. A retake writes a new `submissions` row with a higher
`attempt_number`; pages that want "the result" want the latest attempt, and a
plain `.first()` would silently return the oldest one instead.
"""
from typing import Optional

import models


def latest_submission(db, exam_id: int, student_id: int) -> Optional[models.Submission]:
    """The candidate's most recent attempt for this assessment, or None."""
    return (
        db.query(models.Submission)
        .filter(models.Submission.exam_id == exam_id, models.Submission.student_id == student_id)
        .order_by(models.Submission.attempt_number.desc(), models.Submission.id.desc())
        .first()
    )


def submission_for_attempt(db, exam_id: int, student_id: int, attempt_number: int) -> Optional[models.Submission]:
    """The submission written by one specific attempt."""
    return (
        db.query(models.Submission)
        .filter(
            models.Submission.exam_id == exam_id,
            models.Submission.student_id == student_id,
            models.Submission.attempt_number == (attempt_number or 1),
        )
        .first()
    )


def latest_submissions_by_exam(db, student_id: int, exam_ids) -> dict:
    """{exam_id: latest submission} for a candidate, one query.

    Keeps the highest attempt per exam, which is what a dashboard means by "the
    student's result".
    """
    if not exam_ids:
        return {}
    rows = (
        db.query(models.Submission)
        .filter(models.Submission.student_id == student_id, models.Submission.exam_id.in_(list(exam_ids)))
        .order_by(models.Submission.attempt_number.asc())
        .all()
    )
    return {row.exam_id: row for row in rows}
