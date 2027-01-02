"""
testing/test_phase79_assignment_email_job.py
--------------------------------------------
The "you have been assigned an exam" email used to be a FastAPI BackgroundTask:
the response returned and a threadpool thread opened SMTP connections for the
whole cohort. A slow or greylisting mail server held that thread for minutes,
and a few of those exhaust the threadpool for every other request.

It is a fan-out job now, like result releases and lifecycle notifications: the
request queues it, the worker sends it in chunks, and an interrupted job resumes
from its cursor instead of re-sending the cohort.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta
from unittest import mock

import auth, models
from modules.notifications import fanout
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class AssignmentEmailJobTests(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        self.org = models.Organization(name="Mail Org", slug="mail-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="mail-teacher@example.com", name="Teacher", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.exam = models.Exam(title="Mail Exam", creator_id=self.teacher.id, organization_id=self.org.id,
                                start_time=now + timedelta(hours=1), end_time=now + timedelta(hours=2),
                                duration_minutes=60, passing_marks=1, default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_the_request_queues_a_job_instead_of_sending_inline(self):
        source = open("routers/teacher_r.py").read()
        self.assertIn("enqueue_assignment_email", source)
        self.assertNotIn("background_tasks.add_task(\n\n        email_service.notify_students_exam_assigned", source)

    def test_enqueueing_records_the_cohort_and_parameters(self):
        job = fanout.enqueue_assignment_email(
            self.db, self.exam, self.teacher,
            emails=["a@example.com", "b@example.com", "a@example.com"],
            exam_title="Mail Exam", group_name="G", teacher_name="Teacher",
            start_time=self.exam.start_time.isoformat(), end_time=self.exam.end_time.isoformat(),
            duration_minutes=60,
        )
        self.assertEqual(job.kind, "assignment_email")
        self.assertEqual(job.status, "queued")
        self.assertEqual(job.total_candidates, 2, "duplicate addresses are collapsed")

    def test_the_worker_sends_the_chunk_and_finishes_the_job(self):
        job = fanout.enqueue_assignment_email(
            self.db, self.exam, self.teacher,
            emails=[f"s{i}@example.com" for i in range(3)],
            exam_title="Mail Exam", group_name="G", teacher_name="Teacher",
            start_time=self.exam.start_time.isoformat(), end_time=self.exam.end_time.isoformat(),
            duration_minutes=60,
        )
        with mock.patch("email_service.send_emails", return_value=3) as send:
            fanout.run_job(self.db, job)
        self.assertEqual(job.status, "done")
        self.assertEqual(job.notified, 3)
        self.assertEqual(send.call_count, 1, "one batch per chunk, not one connection per recipient")

    def test_an_interrupted_job_resumes_from_its_cursor(self):
        job = fanout.enqueue_assignment_email(
            self.db, self.exam, self.teacher,
            emails=[f"r{i}@example.com" for i in range(5)],
            exam_title="Mail Exam", group_name="G", teacher_name="Teacher",
            start_time=self.exam.start_time.isoformat(), end_time=self.exam.end_time.isoformat(),
            duration_minutes=60,
        )
        with mock.patch("email_service.send_emails", return_value=2) as send, \
             mock.patch.object(fanout, "ASSIGNMENT_EMAIL_CHUNK", 2):
            fanout.run_job(self.db, job, max_chunks=1)
            self.assertEqual(job.status, "queued")
            first_batch = send.call_args.args[0]
            fanout.run_job(self.db, job)
            second_batch = send.call_args.args[0]
        self.assertFalse(set(a for a, _s, _h in first_batch) & set(a for a, _s, _h in second_batch),
                         "a resumed job must not re-send addresses it already handled")

    def test_a_missing_payload_finishes_instead_of_failing_forever(self):
        job = models.NotificationFanoutJob(kind="assignment_email", exam_id=self.exam.id,
                                           status="queued", payload="{}", recipient_ids="[]")
        self.db.add(job); self.db.commit()
        fanout.run_job(self.db, job)
        self.assertEqual(job.status, "done")


if __name__ == "__main__":
    unittest.main()
