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


if __name__ == "__main__":
    unittest.main()
