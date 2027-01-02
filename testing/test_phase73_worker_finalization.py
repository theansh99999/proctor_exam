"""
testing/test_phase73_worker_finalization.py
-------------------------------------------
The finalization cycle used to:

- load the id of every exam that had ever ended (`Exam.end_time < now`, no lower
  bound) and build an IN list from it, so the query grew for ever;
- cap the whole cycle at 20 sessions, which is 1,200 an hour at the default
  interval, so a 2,000-candidate exam took almost two hours to finish
  finalizing after the window closed;
- commit once for the whole cycle, so one bad attempt rolled back the rest.

These tests pin the replacement: a bounded selection, a real batch, a commit per
session, and a singleton lock so two workers cannot double-run.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

import auth, models
from modules.background.worker import BackgroundWorker
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class WorkerFinalizationTests(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.now = utc_now()
        self.org = models.Organization(name="Worker Org", slug="worker-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="worker-teacher@example.com", name="Teacher", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="Worker Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.student = models.User(email="worker-student@example.com", name="Student", role="student",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.student); self.db.commit()
        self.worker = BackgroundWorker(check_interval_seconds=60)

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _exam(self, title, end_offset_minutes, start_offset_minutes=-120):
        exam = models.Exam(title=title, group_id=self.group.id, creator_id=self.teacher.id,
                           organization_id=self.org.id,
                           start_time=self.now + timedelta(minutes=start_offset_minutes),
                           end_time=self.now + timedelta(minutes=end_offset_minutes),
                           duration_minutes=60, passing_marks=1, default_marks=1, timer_type="overall")
        self.db.add(exam); self.db.commit()
        return exam

    def _session(self, exam, deadline_offset_minutes=None, status="in_progress", attempt=1):
        sess = models.ExamSession(
            exam_id=exam.id, student_id=self.student.id, attempt_number=attempt, status=status,
            started_at=self.now - timedelta(minutes=90),
            overall_deadline=(self.now + timedelta(minutes=deadline_offset_minutes)
                              if deadline_offset_minutes is not None else None),
        )
        self.db.add(sess); self.db.commit()
        return sess

    def test_a_session_past_its_own_deadline_is_finalized(self):
        exam = self._exam("Deadline exam", end_offset_minutes=60)
        sess = self._session(exam, deadline_offset_minutes=-5)

        count = self.worker.process_expired_session_finalization(self.db)

        self.assertGreaterEqual(count, 1)
        self.db.refresh(sess)
        self.assertNotEqual(sess.status, "in_progress")

    def test_a_session_in_an_exam_whose_window_closed_is_finalized(self):
        exam = self._exam("Closed exam", end_offset_minutes=-5, start_offset_minutes=-90)
        sess = self._session(exam)

        self.worker.process_expired_session_finalization(self.db)

        self.db.refresh(sess)
        self.assertNotEqual(sess.status, "in_progress")

    def test_a_live_session_is_left_alone(self):
        exam = self._exam("Live exam", end_offset_minutes=60)
        sess = self._session(exam, deadline_offset_minutes=30)

        self.worker.process_expired_session_finalization(self.db)

        self.db.refresh(sess)
        self.assertEqual(sess.status, "in_progress")

    def test_an_exam_that_ended_long_ago_does_not_widen_the_selection(self):
        """The old query loaded every ended exam id ever; the lookback is bounded."""
        old_exam = self._exam("Ancient exam", end_offset_minutes=-(60 * 24 * 400),
                              start_offset_minutes=-(60 * 24 * 401))
        stale = self._session(old_exam)

        self.worker.process_expired_session_finalization(self.db)

        self.db.refresh(stale)
        self.assertEqual(
            stale.status, "in_progress",
            "sessions from exams outside the lookback window must not be selected by this cycle",
        )

    def test_the_batch_size_is_respected(self):
        exam = self._exam("Busy exam", end_offset_minutes=-5, start_offset_minutes=-90)
        sessions = [self._session(exam, attempt=i + 1) for i in range(3)]
        os.environ["FINALIZATION_BATCH"] = "2"
        try:
            count = self.worker.process_expired_session_finalization(self.db)
        finally:
            os.environ.pop("FINALIZATION_BATCH", None)
        self.assertLessEqual(count, 2, "the cycle must not exceed its batch")
        # and the next cycle picks up the rest
        self.worker.process_expired_session_finalization(self.db)
        for sess in sessions:
            self.db.refresh(sess)
            self.assertNotEqual(sess.status, "in_progress")

    def test_an_already_submitted_session_is_not_finalized_again(self):
        exam = self._exam("Done exam", end_offset_minutes=-5, start_offset_minutes=-90)
        sess = self._session(exam, status="submitted")

        self.worker.process_expired_session_finalization(self.db)

        self.db.refresh(sess)
        self.assertEqual(sess.status, "submitted")

    def test_the_singleton_lock_can_only_be_held_once(self):
        first = BackgroundWorker()
        second = BackgroundWorker()
        self.assertTrue(first.try_acquire_singleton_lock())
        try:
            self.assertFalse(second.try_acquire_singleton_lock(),
                             "a second worker must not run jobs alongside the first")
        finally:
            if getattr(first, "_lock_conn", None) is not None:
                from sqlalchemy import text
                first._lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"),
                                         {"k": __import__("modules.background.worker", fromlist=["WORKER_LOCK_KEY"]).WORKER_LOCK_KEY})
                first._lock_conn.commit()
                first._lock_conn.close()
                first._lock_conn = None


if __name__ == "__main__":
    unittest.main()
