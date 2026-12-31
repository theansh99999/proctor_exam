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
import time
import signal
import sys
import logging
from datetime import datetime
from typing import Dict, Any, Optional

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
        exam's window closes. The second used to be missed entirely - a session
        with no deadline, or one whose deadline sat beyond the exam end, stayed
        `in_progress` for ever, so the examiner saw an attempt that never
        finished and the candidate never got a result.
        """
        finalized_count = 0
        now = utc_now()
        try:
            by_deadline = db.query(models.ExamSession).filter(
                models.ExamSession.status == "in_progress",
                models.ExamSession.overall_deadline.isnot(None),
                models.ExamSession.overall_deadline < now
            ).limit(20).all()

            ended_exam_ids = [
                row[0] for row in db.query(models.Exam.id).filter(models.Exam.end_time < now).all()
            ]
            by_exam_end = []
            if ended_exam_ids:
                by_exam_end = db.query(models.ExamSession).filter(
                    models.ExamSession.status == "in_progress",
                    models.ExamSession.exam_id.in_(ended_exam_ids),
                ).limit(20).all()

            seen = set()
            expired_sessions = []
            for sess in list(by_deadline) + list(by_exam_end):
                if sess.id in seen:
                    continue
                seen.add(sess.id)
                expired_sessions.append(sess)

            for sess in expired_sessions:
                exam = db.query(models.Exam).filter_by(id=sess.exam_id).first()
                student = db.query(models.User).filter_by(id=sess.student_id).first()
                if exam and student:
                    try:
                        finalize_exam_session(db, sess, exam, student, submission_type="auto_submitted")
                        finalized_count += 1
                        logger.info("[WORKER] Auto-finalized expired exam session ID %s", sess.id)
                    except Exception as fin_err:
                        logger.warning("[WORKER] Could not auto-finalize session %s: %s", sess.id, fin_err)
        except Exception as e:
            logger.error("[WORKER] Error in expired session finalization: %s", e)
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

    def start(self):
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
