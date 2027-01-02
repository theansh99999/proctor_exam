"""
modules/background/worker.py
----------------------------
Background worker and scheduler for asynchronous and scheduled tasks:
- Scheduled assessment reminders (24h and 1h ahead) with idempotency
- External integration sync retry processing (with retry limits)
- Expired exam session auto-finalization
- Graceful shutdown handling (SIGTERM, SIGINT)
- Idempotent and fail-safe execution
"""
import os
import time
import signal
import sys
import logging
from datetime import datetime, timedelta
from typing import Dict, Any, Optional

from sqlalchemy import and_, or_, text

import models
from database import SessionLocal
from time_utils import utc_now
from modules.notifications.service import NotificationService
from modules.integrations.service import IntegrationService
from routers.student_r import finalize_exam_session

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
)
logger = logging.getLogger("examproctor.worker")

RUNNING = True

# One key for the job lock: the second worker exits instead of double-running.
WORKER_LOCK_KEY = 0x45585057  # "EXPW"


def signal_handler(signum, frame):
    global RUNNING
    logger.info("[WORKER] Received shutdown signal (%s). Finishing current jobs...", signum)
    RUNNING = False


class BackgroundWorker:
    def __init__(self, check_interval_seconds: int = 60):
        self.interval = check_interval_seconds
        self.last_reminders_run: Optional[datetime] = None
        self.last_sync_retry_run: Optional[datetime] = None
        self.last_finalization_run: Optional[datetime] = None

    def process_reminders(self, db) -> Dict[str, int]:
        try:
            res = NotificationService.process_scheduled_reminders(db)
            if res.get("reminders_24h", 0) > 0 or res.get("reminders_1h", 0) > 0:
                logger.info("[WORKER] Assessment reminders dispatched: %s", res)
            return res
        except Exception as e:
            logger.error("[WORKER] Error processing assessment reminders: %s", e)
            return {"error": 1}

    def process_failed_sync_retries(self, db) -> int:
        """Retry transient failed external integration syncs up to max retries."""
        retried_count = 0
        try:
            # Query failed sync records that haven't exceeded 3 attempts
            # (SyncRecord.attempts is the retry counter; it starts at 1 and is
            # incremented by IntegrationService.retry_failed_sync).
            failed_syncs = db.query(models.SyncRecord).filter(
                models.SyncRecord.status == "failed",
                models.SyncRecord.attempts < 3
            ).limit(10).all()

            for sync in failed_syncs:
                sync_id = sync.id
                super_admin = db.query(models.User).filter_by(role="super_admin").first()
                if super_admin:
                    try:
                        IntegrationService.retry_failed_sync(db, sync_id, super_admin)
                        retried_count += 1
                        logger.info("[WORKER] Retried sync record ID %s", sync_id)
                    except Exception as re_err:
                        logger.warning("[WORKER] Retry failed for sync record %s: %s", sync_id, re_err)
        except Exception as e:
            logger.error("[WORKER] Error in sync retry loop: %s", e)
        return retried_count

    def process_expired_session_finalization(self, db) -> int:
        """Finalize attempts that ran out of time.

        Two ways an attempt runs out: its own overall deadline passes, or the
        exam's window closes.

        This used to load the id of every exam that had ever ended
        (`Exam.end_time < now`, no lower bound), build an IN list from it, and
        cap the whole cycle at 20 sessions. The list grew for ever, and 20 per
        minute means a 2,000-candidate exam takes almost two hours to finalize
        after the window closes - during which candidates see "pending".

        Now: one time-bounded query, `FOR UPDATE SKIP LOCKED` so two workers
        never take the same session, a real batch size, and a commit per
        session so one bad attempt cannot roll back the others.
        """
        finalized_count = 0
        now = utc_now()
        batch = int(os.getenv("FINALIZATION_BATCH", "200") or 200)
        # The exam-end arm is bounded: a session in an exam that ended more than
        # a week ago has already been through many cycles (or was handled by the
        # deadline arm), and dragging the whole history in is what blew the
        # query up.
        lookback_days = int(os.getenv("FINALIZATION_LOOKBACK_DAYS", "7") or 7)
        since = now - timedelta(days=lookback_days)

        try:
            deadline_passed = and_(
                models.ExamSession.overall_deadline.isnot(None),
                models.ExamSession.overall_deadline < now,
            )
            window_closed = and_(
                models.Exam.end_time.isnot(None),
                models.Exam.end_time < now,
                models.Exam.end_time > since,
            )
            query = (
                db.query(models.ExamSession.id)
                .join(models.Exam, models.Exam.id == models.ExamSession.exam_id)
                .filter(models.ExamSession.status == "in_progress", or_(deadline_passed, window_closed))
                .order_by(models.ExamSession.id)
                .limit(batch)
            )
            if db.bind.dialect.name == "postgresql":
                # Two workers must never take the same attempt. The lock is
                # released when the session's own commit lands.
                query = query.with_for_update(skip_locked=True, of=models.ExamSession)
            session_ids = [row[0] for row in query.all()]
        except Exception as e:
            logger.error("[WORKER] Could not select expired sessions: %s", e)
            db.rollback()
            return 0

        for session_id in session_ids:
            try:
                sess = db.query(models.ExamSession).filter_by(id=session_id).first()
                if sess is None or sess.status != "in_progress":
                    continue
                exam = db.query(models.Exam).filter_by(id=sess.exam_id).first()
                student = db.query(models.User).filter_by(id=sess.student_id).first()
                if not (exam and student):
                    continue
                finalize_exam_session(db, sess, exam, student, submission_type="auto_submitted")
                db.commit()
                finalized_count += 1
                logger.info("[WORKER] Auto-finalized expired exam session ID %s", session_id)
            except Exception as fin_err:
                db.rollback()
                logger.warning("[WORKER] Could not auto-finalize session %s: %s", session_id, fin_err)

        if finalized_count:
            logger.info("[WORKER] Finalized %s expired attempt(s) this cycle.", finalized_count)
        return finalized_count

    def process_bulk_import_jobs(self, db) -> int:
        """Run queued bulk imports. One job per cycle: a row costs about 200 ms
        of password hashing, so a large import should not starve the rest."""
        from modules.groups.bulk_import import claim_next_job, requeue_stale_jobs, run_job

        requeued = requeue_stale_jobs(db)
        if requeued:
            logger.warning("[WORKER] Re-queued %s interrupted bulk import job(s)", requeued)

        job = claim_next_job(db)
        if job is None:
            return 0
        logger.info("[WORKER] Starting bulk import job %s (%s rows)", job.id, job.total_rows)
        run_job(db, job)
        logger.info("[WORKER] Bulk import job %s finished with status %s", job.id, job.status)
        return 1

    def process_notification_fanouts(self, db) -> int:
        """Send result-release notifications for released assessments.

        One job per cycle, in chunks: the request that released the results has
        already answered, so this only has to make steady progress.
        """
        from modules.notifications.fanout import claim_next_job, requeue_stale_jobs, run_job

        requeued = requeue_stale_jobs(db)
        if requeued:
            logger.warning("[WORKER] Re-queued %s interrupted notification fan-out(s)", requeued)

        job = claim_next_job(db)
        if job is None:
            return 0
        logger.info("[WORKER] Sending result notifications for exam %s", job.exam_id)
        run_job(db, job, max_chunks=10)
        logger.info("[WORKER] Fan-out %s: %s/%s candidates, status %s",
                    job.id, job.processed_candidates, job.total_candidates, job.status)
        return 1

    def run_cycle(self) -> Dict[str, Any]:
        """Execute one complete cycle of background jobs with isolated DB session."""
        db = SessionLocal()
        stats = {}
        try:
            stats["reminders"] = self.process_reminders(db)
            stats["sync_retries"] = self.process_failed_sync_retries(db)
            stats["expired_finalizations"] = self.process_expired_session_finalization(db)
            stats["bulk_imports"] = self.process_bulk_import_jobs(db)
            stats["notification_fanouts"] = self.process_notification_fanouts(db)
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error("[WORKER] Cycle error: %s", e)
        finally:
            db.close()
        return stats

    def try_acquire_singleton_lock(self) -> bool:
        """Only one worker may run jobs, even if the host starts two.

        Without this, two workers double-send reminders and both finalize the
        same expired sessions. The lock is a PostgreSQL advisory lock on its own
        connection, held for the life of the process; the second worker exits.
        """
        from database import engine
        try:
            if engine.dialect.name != "postgresql":
                return True
            self._lock_conn = engine.connect()
            got = self._lock_conn.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK_KEY}
            ).scalar()
            self._lock_conn.commit()
            if not got:
                self._lock_conn.close()
                self._lock_conn = None
            return bool(got)
        except Exception as e:
            logger.warning("[WORKER] Could not take the singleton lock (%s); continuing.", e)
            return True

    def start(self):
        if not self.try_acquire_singleton_lock():
            logger.warning("[WORKER] Another worker holds the job lock; this process will not run jobs.")
            return
        logger.info("[WORKER] ExamProctor Background Worker started (poll interval: %ds).", self.interval)
        while RUNNING:
            self.run_cycle()
            # Sleep in small increments to respond quickly to SIGINT/SIGTERM
            for _ in range(self.interval):
                if not RUNNING:
                    break
                time.sleep(1)
        logger.info("[WORKER] Worker shutdown gracefully.")


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    worker = BackgroundWorker(check_interval_seconds=int(sys.argv[1]) if len(sys.argv) > 1 else 30)
    worker.start()
