"""
modules/groups/bulk_import.py
-----------------------------
Bulk student import, as a job.

A row costs about 200 ms, almost all of it the bcrypt hash of the password the
student is given (cycle 53 in TEST_LOG.md). That is fine for a class and not
fine for a cohort: 2,000 rows is seven minutes, which no teacher should spend
watching a spinner in a request that a proxy will cut first.

So a large file becomes a job: the row is written to `bulk_import_jobs`, the
background worker picks it up, and the page polls for progress and then for the
finished result. A small file is still processed inline, so the common case is
unchanged.

Nothing is deleted here: an existing account is reused and an existing
membership is left alone.
"""
import csv
import io
import json
import secrets
from typing import Dict, List, Optional, Tuple

import models
from core.rbac import PlatformRole, normalize_role
import auth

# Below this many rows the import runs inside the request: it is quicker than a
# round trip through the worker, and the page already shows the result.
INLINE_ROW_LIMIT = 50

# The worker processes a chunk, commits, and comes back. Small enough that the
# progress the teacher sees moves, large enough that the commits are not the
# cost.
CHUNK_SIZE = 20


def sniff_delimiter(content: str) -> str:
    """Excel writes a comma, or a semicolon on many Windows locales."""
    first_line = content.splitlines()[0] if content.splitlines() else ""
    if ";" in first_line and first_line.count(";") >= first_line.count(","):
        return ";"
    return ","


def parse_rows(content: str) -> Tuple[List[Dict[str, str]], Optional[str]]:
    """Return (rows, error). Headers are lower-cased and trimmed."""
    reader = csv.DictReader(io.StringIO(content), delimiter=sniff_delimiter(content))
    headers = [f.strip().lower() for f in (reader.fieldnames or [])]
    if not reader.fieldnames or "email" not in headers:
        if len(reader.fieldnames or []) == 1:
            return [], (
                "The first row must be a header row including 'email'. This file looks like a "
                "single column - check that it is comma separated (or semicolon separated)."
            )
        return [], "The first row must be a header row including 'email'."
    rows = []
    for row in reader:
        rows.append({(k or "").strip().lower(): (v or "").strip() for k, v in row.items()})
    return rows, None


def count_rows(content: str) -> int:
    rows, error = parse_rows(content)
    return 0 if error else len(rows)


class ImportOutcome:
    """Running totals for one import."""

    def __init__(self) -> None:
        self.imported = 0
        self.already_members = 0
        self.errors: List[Dict[str, str]] = []
        self.new_credentials: List[Dict[str, str]] = []
        self.processed = 0

    def as_result(self) -> Dict[str, object]:
        return {
            "status": "completed",
            "imported": self.imported,
            "already_members": self.already_members,
            "failed": len(self.errors),
            "errors": self.errors,
            "new_credentials": self.new_credentials,
        }


def import_rows(
    db,
    group: models.Group,
    teacher: models.User,
    rows: List[Dict[str, str]],
    outcome: Optional[ImportOutcome] = None,
    start_row_number: int = 2,
    progress=None,
) -> ImportOutcome:
    """Import rows into `group`, reusing accounts and memberships that exist.

    `progress(processed_delta)` is called after every chunk so a job can write
    its progress down; the caller owns the commits.
    """
    outcome = outcome or ImportOutcome()
    for offset, normalised in enumerate(rows):
        row_number = start_row_number + offset
        email = normalised.get("email", "").lower()
        if not email or "@" not in email:
            outcome.errors.append(
                {"row": row_number, "email": email, "reason": "Invalid or missing email address."}
            )
            outcome.processed += 1
            continue

        student = db.query(models.User).filter(models.User.email == email).first()
        student_created = student is None
        generated = None
        if student is None:
            password = normalised.get("password")
            if password:
                password_hash = auth.get_password_hash(password)
            else:
                # Every imported student used to share the literal default
                # "Student@123". Each one now gets a random password, shown once
                # to the teacher who ran the import.
                generated = secrets.token_urlsafe(12)
                password_hash = auth.get_password_hash(generated)
            student = models.User(
                email=email,
                name=normalised.get("name") or email.split("@")[0].capitalize(),
                role="student",
                organization_id=teacher.organization_id,
                password_hash=password_hash,
            )
            db.add(student)
            db.commit()
            db.refresh(student)
        elif normalize_role(student.role) != PlatformRole.CANDIDATE:
            outcome.errors.append(
                {"row": row_number, "email": email, "reason": "That email belongs to a non-student account."}
            )
            outcome.processed += 1
            continue

        existing = (
            db.query(models.GroupMember)
            .filter(
                models.GroupMember.group_id == group.id,
                (models.GroupMember.student_id == student.id)
                | (models.GroupMember.student_email == email),
            )
            .first()
        )
        if existing:
            outcome.already_members += 1
            outcome.processed += 1
            continue

        db.add(models.GroupMember(group_id=group.id, student_id=student.id, student_email=email))
        db.commit()
        outcome.imported += 1
        if student_created and generated:
            outcome.new_credentials.append({"email": email, "password": generated})
        outcome.processed += 1
        if progress is not None and (offset + 1) % CHUNK_SIZE == 0:
            progress(outcome)
    return outcome


def run_job(db, job: "models.BulkImportJob") -> "models.BulkImportJob":
    """Process one queued job. Safe to call again after a crash: it restarts the
    file from the top, and every step is idempotent (accounts are reused,
    existing memberships are left alone)."""
    from time_utils import utc_now

    group = db.query(models.Group).filter_by(id=job.group_id).first()
    teacher = db.query(models.User).filter_by(id=job.teacher_id).first()
    if group is None or teacher is None:
        job.status = "failed"
        job.error_message = "The group or the teacher for this import no longer exists."
        job.finished_at = utc_now()
        db.commit()
        return job

    rows, error = parse_rows(job.csv_text or "")
    if error:
        job.status = "failed"
        job.error_message = error
        job.finished_at = utc_now()
        db.commit()
        return job

    job.status = "running"
    job.total_rows = len(rows)
    job.processed_rows = 0
    db.commit()

    outcome = ImportOutcome()

    def progress(state: ImportOutcome) -> None:
        job.processed_rows = state.processed
        job.imported = state.imported
        job.already_members = state.already_members
        job.failed = len(state.errors)
        db.commit()

    try:
        import_rows(db, group, teacher, rows, outcome=outcome, progress=progress)
        job.status = "done"
    except Exception as exc:  # a broken row must not leave the job running for ever
        job.status = "failed"
        job.error_message = f"{type(exc).__name__}: {exc}"
    job.processed_rows = outcome.processed
    job.imported = outcome.imported
    job.already_members = outcome.already_members
    job.failed = len(outcome.errors)
    job.errors = json.dumps(outcome.errors[:500])
    job.new_credentials = json.dumps(outcome.new_credentials[:2000])
    job.finished_at = utc_now()
    db.commit()

    # The request wrote "queued"; the row that matters is the finished one, and
    # it is written here because the worker, not the request, did the work.
    try:
        from modules.admin.service import AdminService

        AdminService.log_audit(
            db=db,
            action="teacher.group.bulk_import.completed",
            entity_type="group",
            entity_id=str(group.id),
            actor_id=teacher.id,
            org_id=teacher.organization_id,
            metadata={
                "job_id": job.id,
                "status": job.status,
                "imported": job.imported,
                "already_members": job.already_members,
                "failed": job.failed,
            },
        )
    except Exception:
        # An audit write must never fail the import it describes.
        pass
    return job

STALE_RUNNING_MINUTES = 15


def requeue_stale_jobs(db, minutes: int = STALE_RUNNING_MINUTES) -> int:
    """Put jobs back in the queue if the worker died while running them.

    A job that is "running" and has not been touched for a while was abandoned:
    the process was killed, or the host restarted. Without this it stays
    "running" for ever and the teacher waits on a progress bar that never moves.
    """
    from datetime import timedelta

    from time_utils import utc_now

    cutoff = utc_now() - timedelta(minutes=minutes)
    stale = (
        db.query(models.BulkImportJob)
        .filter(
            models.BulkImportJob.status == "running",
            models.BulkImportJob.updated_at.isnot(None),
            models.BulkImportJob.updated_at < cutoff,
        )
        .all()
    )
    for job in stale:
        job.status = "queued"
        job.error_message = "The import was interrupted and has been queued again."
    if stale:
        db.commit()
    return len(stale)


def claim_next_job(db) -> Optional["models.BulkImportJob"]:
    """Take the oldest queued job, atomically.

    Two workers polling at the same moment must not run the same import twice.
    The conditional UPDATE is the claim: whoever's UPDATE matches the queued row
    owns it, and the other one's rowcount is zero.
    """
    from time_utils import utc_now

    candidate = (
        db.query(models.BulkImportJob)
        .filter(models.BulkImportJob.status == "queued")
        .order_by(models.BulkImportJob.id)
        .first()
    )
    if candidate is None:
        return None
    claimed = (
        db.query(models.BulkImportJob)
        .filter(models.BulkImportJob.id == candidate.id, models.BulkImportJob.status == "queued")
        .update({"status": "running", "updated_at": utc_now()}, synchronize_session=False)
    )
    db.commit()
    if not claimed:
        return None
    db.refresh(candidate)
    return candidate
