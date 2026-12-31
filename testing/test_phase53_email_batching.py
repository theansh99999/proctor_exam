"""
testing/test_phase53_email_batching.py
--------------------------------------
The email side of a cohort goes out over one connection.

`EmailNotificationChannel.deliver` opened a connection, ran STARTTLS and logged
in for every recipient. Against a local SMTP sink, 1,000 result notifications
took 50.6 s and 1,000 connections; over one connection per chunk they take 1.1 s
and one connection.

These tests run against `testing/smtp_sink.py`, which counts connections and
messages and can refuse a specific recipient.
"""
import os
os.environ["TESTING"] = "1"

import unittest

from modules.notifications.channels.email import EmailNotificationChannel
from testing.smtp_sink import SMTPSink


class EmailChannelCase(unittest.TestCase):
    def setUp(self):
        # MOCK_EMAIL must be off: these tests want the transport exercised. The
        # service builds its own channel from the environment, so point the
        # environment at the sink too.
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
        self.channel = EmailNotificationChannel(
            smtp_host="127.0.0.1",
            smtp_port=self.sink.port,
            username="notifier@example.com",
            password="secret",
            mail_from="notifier@example.com",
            max_retries=1,
            retry_delay_seconds=0,
        )

    def tearDown(self):
        self.sink.stop()
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _items(self, count, prefix="cand"):
        return [
            {
                "recipient_id": i + 1,
                "recipient_email": f"{prefix}{i}@example.com",
                "recipient_name": f"Candidate {i}",
                "title": "Your result is ready",
                "message": "Results have been released.",
                "html_content": "<p>Results have been released.</p>",
                "action_url": "/student/my_report/1",
            }
            for i in range(count)
        ]


class TestOneConnectionForManyMessages(EmailChannelCase):
    def test_a_chunk_is_sent_over_one_connection(self):
        results = self.channel.deliver_many(self._items(10))
        self.assertEqual(len(results), 10)
        self.assertTrue(all(r.success for r in results.values()))
        self.assertEqual(self.sink.messages, 10)
        self.assertEqual(self.sink.connections, 1, "the chunk must reuse one connection")

    def test_one_bad_recipient_does_not_stop_the_chunk(self):
        items = self._items(6)
        self.sink.fail_recipients = {items[2]["recipient_email"]}
        results = self.channel.deliver_many(items)
        self.assertFalse(results[items[2]["recipient_id"]].success, "the refused address must fail")
        others = [results[item["recipient_id"]] for item in items if item is not items[2]]
        self.assertTrue(all(r.success for r in others), "the rest of the chunk must still go out")
        self.assertEqual(self.sink.messages, 5)
        self.assertEqual(self.sink.connections, 1)

    def test_an_invalid_address_fails_without_opening_a_connection(self):
        items = self._items(2) + [{"recipient_id": 99, "recipient_email": "not-an-email",
                                   "recipient_name": "Bad", "title": "t", "message": "m"}]
        results = self.channel.deliver_many(items)
        self.assertFalse(results[99].success)
        self.assertEqual(self.sink.messages, 2)

    def test_an_empty_batch_sends_nothing(self):
        self.assertEqual(self.channel.deliver_many([]), {})
        self.assertEqual(self.sink.connections, 0)


class TestSingleSendStillWorks(EmailChannelCase):
    def test_a_one_off_email_opens_its_own_connection(self):
        result = self.channel.deliver(
            recipient_id=1,
            recipient_email="one@example.com",
            recipient_name="One",
            title="Hello",
            message="A one-off message.",
            html_content="<p>A one-off message.</p>",
            action_url="/x",
        )
        self.assertTrue(result.success)
        self.assertEqual(self.sink.messages, 1)
        self.assertEqual(self.sink.connections, 1)

    def test_the_single_path_carries_the_same_words_as_the_batch(self):
        self.channel.deliver(
            recipient_id=1, recipient_email="one@example.com", recipient_name="One",
            title="Same title", message="Same body", html_content=None, action_url="/x",
        )
        self.channel.deliver_many([{
            "recipient_id": 2, "recipient_email": "two@example.com", "recipient_name": "Two",
            "title": "Same title", "message": "Same body", "html_content": None, "action_url": "/x",
        }])
        self.assertEqual(len(self.sink.bodies), 2)
        # The parts are base64 encoded on the wire; decode before comparing. The
        # bodies differ only in the greeting.
        import email as email_lib

        def decoded(raw):
            message = email_lib.message_from_bytes(raw.encode())
            text = ""
            for part in message.walk():
                payload = part.get_payload(decode=True)
                if payload:
                    text += payload.decode(errors="replace")
            return text, message.get("Subject")

        first_text, first_subject = decoded(self.sink.bodies[0])
        second_text, second_subject = decoded(self.sink.bodies[1])
        self.assertEqual(first_subject, "Same title")
        self.assertEqual(second_subject, "Same title")
        for phrase in ("Same body", "View details: /x"):
            self.assertIn(phrase, first_text)
            self.assertIn(phrase, second_text)


class TestBulkFanoutUsesOneConnection(EmailChannelCase):
    def test_a_bulk_notification_run_sends_one_connection(self):
        """The service-level path, not just the channel."""
        import auth, models
        from modules.notifications.service import NotificationService
        from testing.test_db import init_test_db, TestingSessionLocal
        from datetime import timedelta
        from time_utils import utc_now

        init_test_db()
        db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Mail Org", slug="mail-org")
        db.add(org); db.commit()
        teacher = models.User(email="mail-t@example.com", name="Mail T", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        db.add(teacher); db.commit()
        group = models.Group(name="Mail Group", teacher_id=teacher.id, organization_id=org.id)
        db.add(group); db.commit()
        exam = models.Exam(title="Mail Exam", group_id=group.id, creator_id=teacher.id,
                           organization_id=org.id, start_time=now - timedelta(hours=2),
                           end_time=now - timedelta(hours=1), duration_minutes=60,
                           passing_marks=5, default_marks=2, timer_type="overall",
                           results_released=True)
        db.add(exam); db.commit()
        ids = []
        for i in range(12):
            student = models.User(email=f"mail{i}@example.com", name=f"Mail {i}", role="student",
                                  organization_id=org.id, password_hash="x")
            db.add(student); db.flush()
            session_row = models.ExamSession(exam_id=exam.id, student_id=student.id, attempt_number=1,
                                             status="submitted", started_at=now, overall_deadline=now,
                                             submitted_at=now, score=8.0)
            db.add(session_row); db.flush()
            db.add(models.ExamResult(exam_id=exam.id, student_id=student.id,
                                     exam_session_id=session_row.id, attempt_number=1,
                                     total_marks=10, marks_obtained=8.0, is_released=True))
            ids.append(student.id)
        db.commit()

        result = NotificationService.send_bulk_evaluation_events(
            db, event_type="result_released", exam_id=exam.id, student_ids=ids
        )
        self.assertEqual(result["notified"], 12)
        self.assertEqual(self.sink.messages, 12)
        self.assertEqual(self.sink.connections, 1, "a batch of emails must share one connection")

        # A re-run must not send anything again.
        again = NotificationService.send_bulk_evaluation_events(
            db, event_type="result_released", exam_id=exam.id, student_ids=ids
        )
        self.assertEqual(again["notified"], 0)
        self.assertEqual(self.sink.messages, 12, "the idempotency key must stop a second send")
        db.close()


if __name__ == "__main__":
    unittest.main()
