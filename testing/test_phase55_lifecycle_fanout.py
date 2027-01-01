"""
testing/test_phase55_lifecycle_fanout.py
----------------------------------------
Publishing an assessment to a cohort notifies in chunks, and a pending group
resolves in one query.

`trigger_assessment_lifecycle_event` notified each candidate on their own: a
recipient lookup, a preference lookup, a delivery-log lookup, a commit and an
SMTP connection each. Against the local sink, 1,000 candidates took 48.2 s,
1,000 connections and 9,005 statements; 10,000 took 16.0 s, 100 connections and
606 statements once the work moved to chunks of 100.

`get_assigned_candidate_ids` and the group branches of `send_announcement` also
looked up an email-only member one at a time - 2,007 statements for a
2,000-member group of imported candidates. That is one query now.
"""
import os
os.environ["TESTING"] = "1"

import unittest

import auth, models
from modules.notifications import fanout
from modules.notifications.service import NotificationService
from testing.smtp_sink import SMTPSink
from testing.test_db import init_test_db, TestingSessionLocal, engine
from time_utils import utc_now
from sqlalchemy import event


class LifecycleCase(unittest.TestCase):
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
        self.org = models.Organization(name="Life Org", slug="life-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="life-t@example.com", name="Life T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="Life Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.exam = models.Exam(title="Life Exam", group_id=self.group.id, creator_id=self.teacher.id,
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

    def _candidates(self, count, link=True):
        ids = []
        for i in range(count):
            student = models.User(email=f"life{i}@example.com", name=f"Life {i}", role="student",
                                  organization_id=self.org.id, password_hash="x")
            self.db.add(student); self.db.flush()
            self.db.add(models.GroupMember(
                group_id=self.group.id,
                student_email=student.email,
                student_id=student.id if link else None,
            ))
            ids.append(student.id)
        self.db.commit()
        return ids

    def _count_statements(self):
        counted = {"n": 0}

        def _before(conn, cursor, statement, params, context, executemany):
            if statement.strip().upper().startswith(("SELECT", "INSERT", "UPDATE", "DELETE")):
                counted["n"] += 1

        return counted, _before


class TestLifecycleFanout(LifecycleCase):
    def test_one_connection_per_chunk(self):
        # At the small-cohort limit the delivery is still inline; above it the
        # publish becomes a job (test_phase56_lifecycle_job covers that path).
        self._candidates(fanout.SMALL_COHORT_LIMIT)
        delivered = NotificationService.trigger_assessment_lifecycle_event(
            self.db, "assessment_published", self.exam.id)
        self.assertEqual(delivered, fanout.SMALL_COHORT_LIMIT)
        self.assertEqual(self.sink.messages, fanout.SMALL_COHORT_LIMIT)
        self.assertEqual(self.sink.connections, 1, "100 candidates is one chunk")
        self.assertEqual(
            self.db.query(models.Notification).filter(
                models.Notification.event_type == "assessment_published").count(),
            fanout.SMALL_COHORT_LIMIT)

    def test_a_candidate_with_every_channel_off_is_skipped(self):
        ids = self._candidates(3)
        prefs = NotificationService.get_or_create_preferences(self.db, ids[0], self.org.id)
        prefs.in_app_enabled = False
        prefs.email_enabled = False
        self.db.commit()
        delivered = NotificationService.trigger_assessment_lifecycle_event(
            self.db, "assessment_published", self.exam.id)
        self.assertEqual(delivered, 2)
        self.assertEqual(self.sink.messages, 2)

    def test_a_second_publish_sends_nothing(self):
        self._candidates(5)
        NotificationService.trigger_assessment_lifecycle_event(
            self.db, "assessment_published", self.exam.id)
        first = self.sink.messages
        again = NotificationService.trigger_assessment_lifecycle_event(
            self.db, "assessment_published", self.exam.id)
        self.assertEqual(again, 0, "the idempotency key must stop a second send")
        self.assertEqual(self.sink.messages, first)

    def test_the_words_match_the_single_path(self):
        ids = self._candidates(1)
        NotificationService.trigger_assessment_lifecycle_event(
            self.db, "assessment_published", self.exam.id)
        bulk = self.db.query(models.Notification).filter(
            models.Notification.user_id == ids[0],
            models.Notification.event_type == "assessment_published",
        ).first()

        other = models.User(email="life-other@example.com", name="Life 0", role="student",
                            organization_id=self.org.id, password_hash="x")
        self.db.add(other); self.db.commit(); other = other.id
        from modules.notifications.templates.renderer import render_event_content
        title, message, html = render_event_content(
            "assessment_published", "Life 0",
            {"exam_title": self.exam.title, "action_url": f"/student/take_exam/{self.exam.id}"}
        )
        NotificationService.send_notification(
            self.db, recipient_id=other, category="lifecycle", event_type="assessment_published",
            title=title, message=message, organization_id=self.org.id,
            action_url=f"/student/take_exam/{self.exam.id}", html_content=html,
            idempotency_key=f"assessment_published:{self.exam.id}:{other}",
        )
        single = self.db.query(models.Notification).filter(
            models.Notification.user_id == other,
            models.Notification.event_type == "assessment_published",
        ).first()
        self.assertEqual(bulk.title, single.title)
        self.assertEqual(bulk.message, single.message)
        self.assertEqual(bulk.action_url, single.action_url)


class TestPendingRecipientsResolveInOneQuery(LifecycleCase):
    """A group of imported candidates carries emails, not user ids."""

    def test_a_pending_group_resolves_with_a_bounded_number_of_queries(self):
        self._candidates(300, link=False)
        counted, listener = self._count_statements()
        event.listen(engine, "before_cursor_execute", listener)
        try:
            ids = NotificationService.get_assigned_candidate_ids(self.db, self.exam.id)
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        self.assertEqual(len(ids), 300, "every imported email that matches a user is a recipient")
        self.assertLessEqual(counted["n"], 10, f"300 pending members cost {counted['n']} statements")

    def test_an_announcement_to_a_pending_group_is_also_bounded(self):
        from modules.notifications.schemas import AnnouncementCreateRequest

        self._candidates(300, link=False)
        req = AnnouncementCreateRequest(title="Pending note", content="Read this.",
                                        target_type="group", target_id=self.group.id, channel="in_app")
        counted, listener = self._count_statements()
        event.listen(engine, "before_cursor_execute", listener)
        try:
            announcement = NotificationService.send_announcement(self.db, req, self.teacher)
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        self.assertEqual(announcement.recipient_count, 300)
        self.assertLessEqual(counted["n"], 30, f"300 pending members cost {counted['n']} statements")

    def test_all_assigned_covers_every_group_of_the_teacher(self):
        self._candidates(5, link=False)
        second = models.Group(name="Life Group 2", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(second); self.db.commit()
        for i in range(4):
            student = models.User(email=f"life-b{i}@example.com", name=f"Life B{i}", role="student",
                                  organization_id=self.org.id, password_hash="x")
            self.db.add(student); self.db.flush()
            self.db.add(models.GroupMember(group_id=second.id, student_email=student.email))
        self.db.commit()
        from modules.notifications.schemas import AnnouncementCreateRequest
        req = AnnouncementCreateRequest(title="All note", content="Read this.",
                                        target_type="all_assigned", channel="in_app")
        announcement = NotificationService.send_announcement(self.db, req, self.teacher)
        self.assertEqual(announcement.recipient_count, 9, "both groups, matched by email")


if __name__ == "__main__":
    unittest.main()


class TestAnExamWithNoWindow(LifecycleCase):
    """A published exam whose start/end were cleared must still serialize."""

    def test_the_effective_status_does_not_crash_on_a_missing_bound(self):
        from modules.assessments.schemas import AssessmentOut

        self.exam.start_time = None
        self.exam.end_time = None
        self.db.commit()
        self.db.refresh(self.exam)
        out = AssessmentOut.from_model(self.exam)
        self.assertEqual(out.effective_status, "active")

        self.exam.start_time = utc_now()
        self.exam.end_time = None
        self.db.commit(); self.db.refresh(self.exam)
        self.assertEqual(AssessmentOut.from_model(self.exam).effective_status, "active")

    def test_the_assessments_api_lists_it_instead_of_returning_500(self):
        from fastapi.testclient import TestClient
        import main as app_main

        self.exam.start_time = None
        self.exam.end_time = None
        self.db.commit()
        token = auth.create_access_token({"sub": self.teacher.email})
        client = TestClient(app_main.app)
        response = client.get("/api/v1/assessments",
                              headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 200, response.text[:300])
