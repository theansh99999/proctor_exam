"""
testing/test_phase52_result_release_fanout.py
---------------------------------------------
Releasing results tells the cohort in the background.

Sending one notification per candidate inside the release request took 2.5 s for
1,000 candidates and ran past 75 s for 10,000 (cycle 57). Now the request flips
the release flag and, above a small cohort, queues a fan-out job the worker
processes in chunks.

These tests pin: the small cohort still goes out inline, a large one answers
instantly with a job, the worker finishes it, a killed worker resumes from its
cursor, a re-run does not duplicate a notification, and another teacher cannot
see the status.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import auth, models
from main import app
from modules.background.worker import BackgroundWorker
from modules.notifications import fanout
from testing.test_db import init_test_db, TestingSessionLocal
from time_utils import utc_now


class ReleaseCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Fan Org", slug="fan-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="fan-t@example.com", name="Fan T", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(teacher); self.db.commit()
        group = models.Group(name="Fan Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.exam = models.Exam(title="Fan Exam", group_id=group.id, creator_id=teacher.id,
                                organization_id=org.id, start_time=now - timedelta(hours=3),
                                end_time=now - timedelta(hours=1), duration_minutes=60,
                                passing_marks=5, default_marks=2, timer_type="overall",
                                results_released=False)
        self.db.add(self.exam); self.db.commit()
        self.teacher = teacher
        self.headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': teacher.email})}"}

    def tearDown(self):
        self.db.close()

    def _candidates(self, count):
        """Create `count` candidates with a released-able result each."""
        now = utc_now()
        ids = []
        for i in range(count):
            student = models.User(email=f"fan{i}@example.com", name=f"Fan {i}", role="student",
                                  organization_id=self.teacher.organization_id, password_hash="x")
            self.db.add(student); self.db.flush()
            session_row = models.ExamSession(exam_id=self.exam.id, student_id=student.id, attempt_number=1,
                                             status="submitted", started_at=now - timedelta(hours=2),
                                             overall_deadline=now, submitted_at=now, score=8.0)
            self.db.add(session_row); self.db.flush()
            self.db.add(models.ExamResult(exam_id=self.exam.id, student_id=student.id,
                                          exam_session_id=session_row.id, attempt_number=1,
                                          total_marks=10, marks_obtained=8.0, is_released=False))
            ids.append(student.id)
        self.db.commit()
        return ids

    def _release(self):
        response = self.client.post(f"/teacher/exam/{self.exam.id}/release_results",
                                    headers=self.headers, follow_redirects=False)
        self.assertIn(response.status_code, (200, 302, 303))
        return response

    def _status(self):
        return self.client.get(f"/teacher/api/exam/{self.exam.id}/release_status",
                               headers=self.headers).json()


class TestSmallCohortStaysInline(ReleaseCase):
    def test_a_class_is_told_in_the_request(self):
        self._candidates(5)
        self._release()
        self.assertEqual(self.db.query(models.NotificationFanoutJob).count(), 0,
                         "a small release must not queue a job")
        notifications = self.db.query(models.Notification).filter(
            models.Notification.event_type == "result_released").count()
        self.assertEqual(notifications, 5)

    def test_status_endpoint_says_there_is_no_job(self):
        self._candidates(3)
        self._release()
        self.assertEqual(self._status()["status"], "none")


class TestLargeCohortBecomesAJob(ReleaseCase):
    def test_the_release_answers_instantly_and_queues_a_job(self):
        self._candidates(fanout.SMALL_COHORT_LIMIT + 5)
        self._release()
        jobs = self.db.query(models.NotificationFanoutJob).all()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].status, "queued")
        self.assertEqual(jobs[0].total_candidates, fanout.SMALL_COHORT_LIMIT + 5)
        self.assertEqual(
            self.db.query(models.Notification).filter(
                models.Notification.event_type == "result_released").count(),
            0,
            "the request must not send the notifications itself",
        )
        # The release flag is already set: the teacher does not wait for the mail.
        self.db.refresh(self.exam)
        self.assertTrue(self.exam.results_released)

    def test_the_worker_sends_them_and_reports_progress(self):
        total = fanout.SMALL_COHORT_LIMIT + 5
        self._candidates(total)
        self._release()
        BackgroundWorker(check_interval_seconds=60).process_notification_fanouts(self.db)
        status = self._status()
        self.assertEqual(status["status"], "done")
        self.assertEqual(status["processed_candidates"], total)
        self.assertEqual(status["notified"], total)
        self.assertEqual(status["percent"], 100)
        self.assertEqual(
            self.db.query(models.Notification).filter(
                models.Notification.event_type == "result_released").count(),
            total,
        )

    def test_progress_is_reported_while_it_runs(self):
        total = fanout.SMALL_COHORT_LIMIT + fanout.CHUNK_SIZE + 5
        self._candidates(total)
        self._release()
        job = fanout.claim_next_job(self.db)
        fanout.run_job(self.db, job, max_chunks=1)
        status = self._status()
        # A chunk-limited pass hands the job back to the queue so the next cycle
        # continues it; the progress it reports is what the teacher sees.
        self.assertEqual(status["status"], "queued")
        self.assertEqual(status["processed_candidates"], fanout.CHUNK_SIZE)
        self.assertLess(status["percent"], 100)

    def test_a_killed_worker_resumes_from_its_cursor(self):
        total = fanout.SMALL_COHORT_LIMIT + fanout.CHUNK_SIZE + 5
        self._candidates(total)
        self._release()
        job = fanout.claim_next_job(self.db)
        fanout.run_job(self.db, job, max_chunks=1)
        first_pass = job.processed_candidates
        self.assertEqual(first_pass, fanout.CHUNK_SIZE)

        # The worker dies mid-chunk: the job is left "running" and untouched.
        job.status = "running"
        job.updated_at = utc_now() - timedelta(minutes=30)
        self.db.commit()
        self.assertEqual(fanout.requeue_stale_jobs(self.db), 1)
        self.db.refresh(job)
        self.assertEqual(job.status, "queued")
        self.assertEqual(job.processed_candidates, first_pass, "the cursor must survive")

        BackgroundWorker(check_interval_seconds=60).process_notification_fanouts(self.db)
        self.db.refresh(job)
        self.assertEqual(job.status, "done")
        self.assertEqual(job.processed_candidates, total)
        self.assertEqual(
            self.db.query(models.Notification).filter(
                models.Notification.event_type == "result_released").count(),
            total,
            "resuming must not send the first chunk twice",
        )

    def test_a_second_run_sends_no_duplicates(self):
        total = fanout.SMALL_COHORT_LIMIT + 5
        self._candidates(total)
        self._release()
        BackgroundWorker(check_interval_seconds=60).process_notification_fanouts(self.db)
        before = self.db.query(models.Notification).filter(
            models.Notification.event_type == "result_released").count()

        # Someone re-runs the job from the start, as a retry would.
        job = self.db.query(models.NotificationFanoutJob).first()
        job.status = "queued"
        job.cursor_student_id = 0
        job.processed_candidates = 0
        self.db.commit()
        BackgroundWorker(check_interval_seconds=60).process_notification_fanouts(self.db)
        after = self.db.query(models.Notification).filter(
            models.Notification.event_type == "result_released").count()
        self.assertEqual(after, before, "a re-run must not duplicate notifications")

    def test_another_teacher_cannot_read_the_status(self):
        self._candidates(fanout.SMALL_COHORT_LIMIT + 1)
        self._release()
        other = models.User(email="fan-other@example.com", name="Other", role="teacher",
                            organization_id=self.exam.organization_id,
                            password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(other); self.db.commit()
        headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': other.email})}"}
        response = self.client.get(f"/teacher/api/exam/{self.exam.id}/release_status", headers=headers)
        self.assertIn(response.status_code, (403, 302, 307))


class TestBulkDeliveryMatchesTheSinglePath(ReleaseCase):
    """The batched fan-out must say the same thing the one-by-one path said."""

    def test_title_and_message_match(self):
        from modules.notifications.service import NotificationService

        ids = self._candidates(2)
        self.db.refresh(self.exam)
        self.exam.results_released = True
        self.db.commit()

        # One candidate through the single path, one through the bulk path.
        NotificationService.trigger_evaluation_event(
            db=self.db, event_type="result_released", exam_id=self.exam.id, student_id=ids[0]
        )
        NotificationService.send_bulk_evaluation_events(
            self.db, event_type="result_released", exam_id=self.exam.id, student_ids=[ids[1]]
        )
        rows = (
            self.db.query(models.Notification)
            .filter(models.Notification.event_type == "result_released")
            .order_by(models.Notification.user_id)
            .all()
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].title, rows[1].title)
        self.assertEqual(rows[0].message, rows[1].message)
        self.assertEqual(rows[0].action_url, rows[1].action_url)
        self.assertEqual(rows[0].category, rows[1].category)

    def test_a_candidate_who_opted_out_is_skipped(self):
        from modules.notifications.service import NotificationService

        ids = self._candidates(2)
        prefs = NotificationService.get_or_create_preferences(
            self.db, ids[0], self.exam.organization_id
        )
        prefs.results_enabled = False
        self.db.commit()

        result = NotificationService.send_bulk_evaluation_events(
            self.db, event_type="result_released", exam_id=self.exam.id, student_ids=ids
        )
        self.assertEqual(result["notified"], 1)
        self.assertEqual(result["skipped"], 1)


class TestMigration(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()

    def tearDown(self):
        self.db.close()

    def test_upgrade_creates_the_table_and_is_idempotent(self):
        import migrations.migrate_phase15_notification_fanout_jobs as migration
        from sqlalchemy import inspect

        self.assertIn(migration.upgrade(self.db)["status"], ("success", "skipped"))
        self.assertIn("notification_fanout_jobs", inspect(self.db.get_bind()).get_table_names())
        self.assertEqual(migration.upgrade(self.db)["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
