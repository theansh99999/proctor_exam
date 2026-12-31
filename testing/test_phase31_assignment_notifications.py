"""
testing/test_phase31_assignment_notifications.py
------------------------------------------------
A candidate has to be able to see "you have an assessment" in the app, not only
in an email.

1. Creating an exam writes one in-app notification per member of the group.
2. Re-running the notification for the same exam does not duplicate it
   (idempotency key per exam and recipient).
3. A second, different exam adds one notification per member - it is a different
   assessment, not a duplicate.
4. A broken email path does not stop the in-app notification or the exam.
5. The candidate sees it on their dashboard.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta
from unittest import mock

from fastapi.testclient import TestClient

import models, auth
from main import app
from routers import teacher_r
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


def _exam_payload(group_id, title="Assigned Exam"):
    now = utc_now()
    return {
        "title": title, "group_id": group_id, "duration_minutes": 45,
        "passing_marks": 1, "default_marks": 1, "timer_type": "overall",
        "start_time": (now + timedelta(hours=1)).isoformat(),
        "end_time": (now + timedelta(hours=2)).isoformat(),
        "questions": [{"text": "Q", "marks": 1,
                       "options": [{"text": "A", "is_correct": True},
                                   {"text": "B", "is_correct": False}]}],
    }


class TestAssignmentNotifications(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Notif Org", slug="notif-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="notif-teacher@example.com", name="N Teacher", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="Notif Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.students = []
        for index in range(3):
            student = models.User(email=f"notif-student{index}@example.com", name=f"Student {index}",
                                  role="student", organization_id=self.org.id,
                                  password_hash=auth.get_password_hash("Pass123!"))
            self.db.add(student); self.db.flush()
            self.db.add(models.GroupMember(group_id=self.group.id, student_email=student.email,
                                           student_id=student.id))
            self.students.append(student)
        self.db.commit()
        self.h = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.teacher.email})}"}

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _notifications(self):
        return self.db.query(models.Notification).filter_by(event_type="assessment_assigned").all()

    def test_exam_creation_notifies_every_member_in_app(self):
        response = self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id), headers=self.h)
        self.assertEqual(response.status_code, 200, response.text)
        rows = self._notifications()
        self.assertEqual(len(rows), 3, "one notification per group member")
        self.assertEqual({r.user_id for r in rows}, {s.id for s in self.students})
        for row in rows:
            self.assertEqual(row.category, "candidate")
            self.assertIn("Assigned Exam", row.title)
            self.assertIn("/student/instructions/", row.action_url or "")

    def test_repeating_the_notification_does_not_duplicate_it(self):
        self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id), headers=self.h)
        exam = self.db.query(models.Exam).filter_by(title="Assigned Exam").first()
        members = self.db.query(models.GroupMember).filter_by(group_id=self.group.id).all()
        first_count = len(self._notifications())
        teacher_r._notify_assigned_candidates(self.db, exam, members)
        self.db.commit()
        self.assertEqual(len(self._notifications()), first_count,
                         "the idempotency key must stop a second row for the same exam and recipient")

    def test_a_second_exam_adds_one_notification_each(self):
        self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id), headers=self.h)
        self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id, "Second Exam"),
                         headers=self.h)
        rows = self._notifications()
        self.assertEqual(len(rows), 6)
        for student in self.students:
            titles = sorted(r.title for r in rows if r.user_id == student.id)
            self.assertEqual(len(titles), 2)

    def test_a_broken_email_path_does_not_stop_the_notification_or_the_exam(self):
        # The email goes out as a background task, so a raising sender is the
        # realistic failure: the client already has its response and the in-app
        # notification must still be there. raise_server_exceptions=False is what
        # a real client sees when a background task raises.
        client = TestClient(app, raise_server_exceptions=False)
        with mock.patch("email_service.notify_students_exam_assigned", side_effect=RuntimeError("SMTP down")):
            response = client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id),
                                   headers=self.h)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(self._notifications()), 3)

    def test_the_candidate_sees_it_on_the_dashboard(self):
        self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id), headers=self.h)
        token = auth.create_access_token({"sub": self.students[0].email})
        response = self.client.get("/student/dashboard", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Assigned Exam", response.text)


if __name__ == "__main__":
    unittest.main()
