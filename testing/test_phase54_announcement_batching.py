"""
testing/test_phase54_announcement_batching.py
---------------------------------------------
An announcement to a cohort goes out in chunks, not one candidate at a time.

`send_announcement` looked up each candidate, committed per candidate and opened
an SMTP connection per email: against the local sink, 1,000 candidates cost
48.6 s and 1,000 connections, and a 10,250-candidate group did not finish inside
a two-minute request. The dispatch now runs in chunks of 100 with the lookups
batched, one flush for the notifications and one connection for the emails:
1,000 candidates take 1.4 s and 10 connections.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

import auth, models
from modules.background.worker import BackgroundWorker
from modules.notifications.service import NotificationService
from testing.smtp_sink import SMTPSink
from testing.test_db import init_test_db, TestingSessionLocal
from time_utils import utc_now


class AnnouncementCase(unittest.TestCase):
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
        now = utc_now()
        self.org = models.Organization(name="Ann Org", slug="ann-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="ann-t@example.com", name="Ann T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="Ann Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()

    def tearDown(self):
        self.sink.stop()
        self.db.close()
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _candidates(self, count):
        ids = []
        for i in range(count):
            student = models.User(email=f"ann{i}@example.com", name=f"Ann {i}", role="student",
                                  organization_id=self.org.id, password_hash="x")
            self.db.add(student); self.db.flush()
            self.db.add(models.GroupMember(group_id=self.group.id, student_email=student.email,
                                           student_id=student.id))
            ids.append(student.id)
        self.db.commit()
        return ids

    def _announcement(self, channel="email"):
        announcement = models.Announcement(
            organization_id=self.org.id, sender_id=self.teacher.id,
            title="Exam moved", content="The exam starts at 10am.",
            target_type="group", target_id=self.group.id, channel=channel,
            recipient_count=0, status="sent",
        )
        self.db.add(announcement); self.db.commit(); self.db.refresh(announcement)
        return announcement

    def _deliver(self, ids, channel="email", announcement=None):
        announcement = announcement or self._announcement(channel)
        channels = ["in_app", "email"] if channel == "both" else [channel]
        return NotificationService.send_bulk_announcement(
            self.db, announcement, ids, channels, self.org.id
        ), announcement


class TestAnnouncementBatching(AnnouncementCase):
    def test_one_connection_per_chunk(self):
        ids = self._candidates(250)
        result, _ = self._deliver(ids)
        self.assertEqual(result["notified"], 250)
        self.assertEqual(self.sink.messages, 250)
        self.assertEqual(self.sink.connections, 3, "250 candidates is three chunks of 100")

    def test_an_opt_out_is_skipped(self):
        ids = self._candidates(3)
        prefs = NotificationService.get_or_create_preferences(self.db, ids[0], self.org.id)
        prefs.announcements_enabled = False
        self.db.commit()
        result, _ = self._deliver(ids)
        self.assertEqual(result["notified"], 2)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(self.sink.messages, 2)

    def test_a_second_delivery_sends_nothing(self):
        ids = self._candidates(5)
        _, announcement = self._deliver(ids)
        first = self.sink.messages
        again, _ = self._deliver(ids, announcement=announcement)
        self.assertEqual(again["notified"], 0)
        self.assertEqual(self.sink.messages, first, "the idempotency key must stop a second send")

    def test_in_app_only_opens_no_connection(self):
        ids = self._candidates(5)
        result, _ = self._deliver(ids, channel="in_app")
        self.assertEqual(result["notified"], 5)
        self.assertEqual(self.sink.connections, 0)
        self.assertEqual(
            self.db.query(models.Notification).filter(
                models.Notification.event_type == "announcement").count(), 5
        )

    def test_the_words_match_the_single_path(self):
        ids = self._candidates(1)
        _, announcement = self._deliver(ids, channel="in_app")
        bulk = self.db.query(models.Notification).filter(
            models.Notification.user_id == ids[0],
            models.Notification.event_type == "announcement",
        ).first()

        # The same announcement through send_notification for a second candidate.
        other = models.User(email="ann-other@example.com", name="Ann Other", role="student",
                            organization_id=self.org.id, password_hash="x")
        self.db.add(other); self.db.commit()
        other = other.id
        from modules.notifications.templates.renderer import render_event_content
        title, message, html = render_event_content(
            "announcement", "Ann 0", {"title": announcement.title,
                                      "content": announcement.content, "action_url": "/dashboard"}
        )
        NotificationService.send_notification(
            self.db, recipient_id=other, category="announcement", event_type="announcement",
            title=title, message=message, organization_id=self.org.id, channels=["in_app"],
            action_url="/dashboard", html_content=html,
            idempotency_key=f"announcement:{announcement.id}:{other}",
        )
        single = self.db.query(models.Notification).filter(
            models.Notification.user_id == other,
            models.Notification.event_type == "announcement",
        ).first()
        self.assertEqual(bulk.title, single.title)
        self.assertEqual(bulk.message, single.message)
        self.assertEqual(bulk.action_url, single.action_url)


class TestLargeAnnouncementBecomesAJob(AnnouncementCase):
    """Above the small-cohort limit the delivery leaves the request."""

    def _large_announcement(self, count):
        from modules.notifications import fanout
        from modules.notifications.schemas import AnnouncementCreateRequest

        ids = self._candidates(count)
        req = AnnouncementCreateRequest(
            title="Exam moved", content="The exam starts at 10am.",
            target_type="group", target_id=self.group.id, channel="email",
        )
        announcement = NotificationService.send_announcement(self.db, req, self.teacher)
        return announcement, ids

    def test_the_request_queues_a_job_and_sends_nothing(self):
        from modules.notifications import fanout

        announcement, ids = self._large_announcement(fanout.SMALL_COHORT_LIMIT + 5)
        jobs = self.db.query(models.NotificationFanoutJob).filter_by(
            announcement_id=announcement.id).all()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].kind, "announcement")
        self.assertEqual(jobs[0].status, "queued")
        self.assertEqual(jobs[0].total_candidates, fanout.SMALL_COHORT_LIMIT + 5)
        self.db.refresh(announcement)
        self.assertEqual(announcement.status, "sending")
        self.assertEqual(self.sink.messages, 0, "the request must not send the emails itself")

    def test_the_worker_delivers_and_reports_progress(self):
        from modules.notifications import fanout

        announcement, ids = self._large_announcement(fanout.SMALL_COHORT_LIMIT + 5)
        BackgroundWorker(check_interval_seconds=60).process_notification_fanouts(self.db)
        status = self.client_status(announcement.id)
        self.assertEqual(status["status"], "done")
        self.assertEqual(status["processed_candidates"], fanout.SMALL_COHORT_LIMIT + 5)
        self.assertEqual(self.sink.messages, fanout.SMALL_COHORT_LIMIT + 5)
        self.db.refresh(announcement)
        self.assertEqual(announcement.status, "sent")

    def test_an_interrupted_delivery_resumes(self):
        from datetime import timedelta

        from modules.notifications import fanout

        announcement, ids = self._large_announcement(fanout.SMALL_COHORT_LIMIT + fanout.CHUNK_SIZE + 5)
        job = fanout.claim_next_job(self.db)
        fanout.run_job(self.db, job, max_chunks=1)
        done_first = job.processed_candidates
        self.assertEqual(done_first, fanout.CHUNK_SIZE)

        job.status = "running"
        job.updated_at = utc_now() - timedelta(minutes=30)
        self.db.commit()
        self.assertEqual(fanout.requeue_stale_jobs(self.db), 1)

        BackgroundWorker(check_interval_seconds=60).process_notification_fanouts(self.db)
        self.db.refresh(job)
        self.assertEqual(job.status, "done")
        self.assertEqual(job.processed_candidates, fanout.SMALL_COHORT_LIMIT + fanout.CHUNK_SIZE + 5)
        self.assertEqual(
            self.sink.messages, fanout.SMALL_COHORT_LIMIT + fanout.CHUNK_SIZE + 5,
            "resuming must not send the first chunk twice",
        )

    def test_a_rerun_sends_nothing(self):
        from modules.notifications import fanout

        announcement, ids = self._large_announcement(fanout.SMALL_COHORT_LIMIT + 5)
        BackgroundWorker(check_interval_seconds=60).process_notification_fanouts(self.db)
        before = self.sink.messages
        job = self.db.query(models.NotificationFanoutJob).filter_by(
            announcement_id=announcement.id).first()
        job.status = "queued"
        job.cursor_student_id = 0
        job.processed_candidates = 0
        self.db.commit()
        BackgroundWorker(check_interval_seconds=60).process_notification_fanouts(self.db)
        self.assertEqual(self.sink.messages, before, "a re-run must not send duplicates")

    def client_status(self, announcement_id):
        from fastapi.testclient import TestClient
        from main import app

        client = TestClient(app)
        headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.teacher.email})}"}
        response = client.get(f"/teacher/api/announcements/{announcement_id}/delivery_status",
                              headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()


class TestSmallAnnouncementStaysInline(AnnouncementCase):
    def test_a_class_announcement_finishes_in_the_request(self):
        from modules.notifications import fanout
        from modules.notifications.schemas import AnnouncementCreateRequest

        self._candidates(5)
        req = AnnouncementCreateRequest(
            title="Exam moved", content="The exam starts at 10am.",
            target_type="group", target_id=self.group.id, channel="email",
        )
        announcement = NotificationService.send_announcement(self.db, req, self.teacher)
        self.assertEqual(
            self.db.query(models.NotificationFanoutJob).filter_by(
                announcement_id=announcement.id).count(),
            0,
            "a small announcement must not create a job",
        )
        self.db.refresh(announcement)
        self.assertEqual(announcement.status, "sent")
        self.assertEqual(self.sink.messages, 5)


if __name__ == "__main__":
    unittest.main()
