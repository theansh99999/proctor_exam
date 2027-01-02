"""
testing/test_phase74_email_path.py
----------------------------------
The legacy email path had four problems the audit called out:

1. it hardcoded `smtp.gmail.com:587` and ignored MAIL_SERVER/MAIL_PORT;
2. it opened the socket with no timeout, so a stalled server held the thread;
3. it ignored MOCK_EMAIL entirely, so a "mock email" test sent real mail;
4. it opened one connection per recipient, so a 100-student cohort meant 100
   sequential connections on a request thread.

These tests pin the replacement: configuration, a timeout, the mock guard, and
one connection per batch.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import datetime, timezone
from unittest import mock

import email_service
import core.config as config


class _Member:
    def __init__(self, email):
        self.student_email = email


class EmailPathTests(unittest.TestCase):
    def test_the_host_and_port_come_from_configuration(self):
        self.assertEqual(email_service.SMTP_HOST, config.MAIL_SERVER)
        self.assertEqual(email_service.SMTP_PORT, config.MAIL_PORT)
        source = open("email_service.py").read()
        self.assertNotIn('SMTP_HOST = "smtp.gmail.com"', source)
        self.assertNotIn('SMTP_PORT = 587', source)

    def test_a_timeout_is_always_passed_to_smtp(self):
        with mock.patch.object(email_service, "MOCK_EMAIL", False), \
             mock.patch.object(email_service, "_EMAIL_ENABLED", True), \
             mock.patch.object(email_service.smtplib, "SMTP") as smtp:
            email_service.send_email("a@example.com", "s", "<p>x</p>")
        smtp.assert_called_once()
        self.assertEqual(smtp.call_args.kwargs.get("timeout"), email_service.SMTP_TIMEOUT_SECONDS)
        self.assertGreater(email_service.SMTP_TIMEOUT_SECONDS, 0)

    def test_mock_email_sends_nothing(self):
        with mock.patch.object(email_service, "MOCK_EMAIL", True), \
             mock.patch.object(email_service, "_open_connection") as connect:
            sent = email_service.send_emails([("a@example.com", "s", "<p>x</p>"),
                                              ("b@example.com", "s", "<p>x</p>")])
        self.assertEqual(sent, 2, "a mock send counts as handled")
        connect.assert_not_called()

    def test_one_connection_for_the_whole_batch(self):
        server = mock.MagicMock()
        with mock.patch.object(email_service, "MOCK_EMAIL", False), \
             mock.patch.object(email_service, "_EMAIL_ENABLED", True), \
             mock.patch.object(email_service, "_open_connection", return_value=server) as connect:
            sent = email_service.send_emails([(f"c{i}@example.com", "s", "<p>x</p>") for i in range(25)])
        self.assertEqual(sent, 25)
        connect.assert_called_once()
        self.assertEqual(server.sendmail.call_count, 25)
        server.quit.assert_called_once()

    def test_a_dead_server_does_not_raise(self):
        import smtplib
        with mock.patch.object(email_service, "MOCK_EMAIL", False), \
             mock.patch.object(email_service, "_EMAIL_ENABLED", True), \
             mock.patch.object(email_service, "_open_connection",
                               side_effect=smtplib.SMTPServerDisconnected("gone")):
            self.assertEqual(email_service.send_emails([("d@example.com", "s", "<p>x</p>")]), 0)

    def test_assignment_notification_batches_its_recipients(self):
        members = [_Member(f"m{i}@example.com") for i in range(10)]
        with mock.patch.object(email_service, "send_emails", return_value=10) as batch:
            email_service.notify_students_exam_assigned(
                members, "Exam", "Group", "Teacher",
                datetime.now(timezone.utc), datetime.now(timezone.utc), 60,
            )
        batch.assert_called_once()
        self.assertEqual(len(batch.call_args.args[0]), 10, "all recipients in one batch")


if __name__ == "__main__":
    unittest.main()
