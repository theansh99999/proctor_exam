"""
testing/test_phase56_lifecycle_job.py
-------------------------------------
Publishing to a cohort answers at once; the worker sends the notifications.

Publishing an assessment to 10,000 candidates ran the whole notification
fan-out inside the request - 16 s once the chunks were batched, minutes before
that. Above `fanout.SMALL_COHORT_LIMIT` the publish now writes a
`notification_fanout_jobs` row of kind "lifecycle", carrying the event and its
parameters, and returns; the worker drains it in chunks of 100 with the same
`assessment_published:<exam>:<candidate>` idempotency keys, so a resume or a
re-publish cannot send twice. A class (100 or fewer) still goes out inline.
"""
import os
os.environ["TESTING"] = "1"

import unittest

import auth, models
from modules.background.worker import BackgroundWorker
from modules.notifications import fanout
from modules.notifications.service import NotificationService
from testing.smtp_sink import SMTPSink
from testing.test_db import init_test_db, TestingSessionLocal


class LifecycleJobCase(unittest.TestCase):
    def setUp(self):
        self._saved_env = {key: os.environ.get(key) for key in
                           ("MOCK_EMAIL", "SMTP_HOST", "SMTP_PORT", "MAIL_USERNAME", "MAIL_PASSWORD", "MAIL_FROM")}
        os.environ.pop("MOCK_EMAIL", None)
        self.sink = SMTPSink().start()
        os.environ.update({
            "SMTP_HOST": "127.0.0.1",
            "SMTP_PORT": str(self.sink.port),
            "MAIL_USERNAME": "notifier@example.com",
            "MAIL_PASSWORD": "secret",
            "MAIL_FROM": "notifier@example.com",
        })

        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Job Org", slug="job-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="job-t@example.com", name="Job T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="Job Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.exam = models.Exam(title="Job Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, duration_minutes=30, status="published")
        self.db.add(self.exam); self.db.commit(); self.db.refresh(self.exam)

    def tearDown(self):
        self.sink.stop()
        self.db.close()
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _candidates(self, count):
        for i in range(count):
            student = models.User(email=f"job{i}@example.com", name=f"Job {i}", role="student",
                                  organization_id=self.org.id, password_hash="x")
            self.db.add(student); self.db.flush()
            self.db.add(models.GroupMember(group_id=self.group.id, student_email=student.email,
                                           student_id=student.id))
        self.db.commit()

    def _publish_notification(self):
        return NotificationService.trigger_assessment_lifecycle_event(
            self.db, "assessment_published", self.exam.id)

    def _jobs(self):
        return (self.db.query(models.NotificationFanoutJob)
                .filter(models.NotificationFanoutJob.exam_id == self.exam.id,
                        models.NotificationFanoutJob.kind == "lifecycle")
                .order_by(models.NotificationFanoutJob.id).all())


class TestThePublishBecomesAJob(LifecycleJobCase):
    def test_a_cohort_queues_a_job_and_sends_nothing_in_the_request(self):
        self._candidates(fanout.SMALL_COHORT_LIMIT + 20)
        delivered = self._publish_notification()
        self.assertEqual(delivered, 0, "the request must not send")
        self.assertEqual(self.sink.messages, 0)
        jobs = self._jobs()
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job.status, "queued")
        self.assertEqual(job.event_type, "assessment_published")
        self.assertEqual(job.total_candidates, fanout.SMALL_COHORT_LIMIT + 20)

    def test_the_worker_delivers_and_reports_progress(self):
        self._candidates(fanout.SMALL_COHORT_LIMIT + 20)
        self._publish_notification()
        worker = BackgroundWorker(check_interval_seconds=1)
        for _ in range(6):
            worker.process_notification_fanouts(self.db)
            if self._jobs()[0].status == "done":
                break
        job = self._jobs()[0]
        self.assertEqual(job.status, "done")
        self.assertEqual(job.notified, fanout.SMALL_COHORT_LIMIT + 20)
        self.assertEqual(self.sink.messages, fanout.SMALL_COHORT_LIMIT + 20)
        payload = fanout.status_payload(job)
        self.assertEqual(payload["percent"], 100)
        self.assertEqual(payload["kind"], "lifecycle")

    def test_an_interrupted_delivery_resumes_without_repeating(self):
        self._candidates(fanout.SMALL_COHORT_LIMIT * 2 + 10)
        self._publish_notification()
        job = self._jobs()[0]
        claimed = fanout.claim_next_job(self.db)
        self.assertIsNotNone(claimed)
        fanout.run_job(self.db, claimed, max_chunks=1)
        self.assertEqual(self.sink.messages, fanout.CHUNK_SIZE)
        self.assertEqual(claimed.status, "queued", "a chunk-limited pass hands the job back")

        # The worker picks it up again, exactly as after a killed worker.
        worker = BackgroundWorker(check_interval_seconds=1)
        for _ in range(8):
            worker.process_notification_fanouts(self.db)
            if self._jobs()[0].status == "done":
                break
        job = self._jobs()[0]
        self.assertEqual(job.status, "done")
        self.assertEqual(self.sink.messages, fanout.SMALL_COHORT_LIMIT * 2 + 10,
                         "every candidate exactly once")
        self.assertEqual(len(self.sink.recipients_seen), len(set(self.sink.recipients_seen)))

    def test_a_second_publish_sends_nothing(self):
        self._candidates(fanout.SMALL_COHORT_LIMIT + 5)
        self._publish_notification()
        worker = BackgroundWorker(check_interval_seconds=1)
        for _ in range(4):
            worker.process_notification_fanouts(self.db)
            if self._jobs()[0].status == "done":
                break
        first = self.sink.messages
        self._publish_notification()
        for _ in range(4):
            worker.process_notification_fanouts(self.db)
            if self._jobs()[-1].status == "done":
                break
        self.assertEqual(self.sink.messages, first, "the idempotency key must stop a second send")

    def test_a_class_is_still_delivered_inside_the_request(self):
        self._candidates(20)
        delivered = self._publish_notification()
        self.assertEqual(delivered, 20)
        self.assertEqual(self.sink.messages, 20)
        self.assertEqual(self._jobs(), [], "a class does not need a job")


class TestThePublishStatusEndpoint(LifecycleJobCase):
    def _client(self):
        from fastapi.testclient import TestClient
        import main as app_main
        token = auth.create_access_token({"sub": self.teacher.email})
        return TestClient(app_main.app), {"Authorization": f"Bearer {token}"}

    def test_it_reports_the_job_and_then_no_job(self):
        client, headers = self._client()
        small = client.get(f"/api/v1/assessments/{self.exam.id}/publish_status", headers=headers)
        self.assertEqual(small.status_code, 200, small.text[:200])
        self.assertEqual(small.json()["data"]["status"], "no_job")

        self._candidates(fanout.SMALL_COHORT_LIMIT + 10)
        self._publish_notification()
        response = client.get(f"/api/v1/assessments/{self.exam.id}/publish_status", headers=headers)
        self.assertEqual(response.status_code, 200, response.text[:200])
        data = response.json()["data"]
        self.assertEqual(data["status"], "queued")
        self.assertEqual(data["total_candidates"], fanout.SMALL_COHORT_LIMIT + 10)
        self.assertEqual(data["event_type"], "assessment_published")


if __name__ == "__main__":
    unittest.main()
