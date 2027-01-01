"""
testing/test_phase57_student_null_window.py
-------------------------------------------
A student's pages must survive an exam with no start or end time.

Found at the 10k volume: a published exam whose window was cleared took the
student dashboard down with `TypeError: '<' not supported between
'datetime.datetime' and 'NoneType'`, the notification feed down with
`unsupported operand type(s) for -: 'NoneType' and 'datetime.datetime'`, and the
performance page down with `'None' has no attribute 'strftime'`. Three pages, one
null exam.
"""
import os
os.environ["TESTING"] = "1"

import unittest

import auth, models
from testing.test_db import init_test_db, TestingSessionLocal


class StudentNullWindowCase(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Null Org", slug="null-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="null-t@example.com", name="Null T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="null-s@example.com", name="Null S", role="student",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        self.group = models.Group(name="Null Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_id=self.student.id,
                                       student_email=self.student.email))
        self.exam = models.Exam(title="No Window Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, duration_minutes=30, status="published",
                                start_time=None, end_time=None)
        self.db.add(self.exam); self.db.commit(); self.db.refresh(self.exam)
        self.token = auth.create_access_token({"sub": self.student.email})
        self.client = self._client()

    def tearDown(self):
        self.db.close()

    def _client(self):
        from fastapi.testclient import TestClient
        import main as app_main
        client = TestClient(app_main.app)
        client.cookies.set("access_token", self.token)
        return client

    def test_the_dashboard_renders(self):
        response = self.client.get("/student/dashboard")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("No Window Exam", response.text)

    def test_the_notification_feed_renders(self):
        response = self.client.get("/student/notifications")
        self.assertEqual(response.status_code, 200, response.text[:300])
        payload = response.json()
        self.assertIn("notifications", payload)

    def test_the_performance_page_renders(self):
        response = self.client.get("/student/performance")
        self.assertEqual(response.status_code, 200, response.text[:300])

    def test_a_windowed_exam_still_sorts_into_upcoming_and_past(self):
        from time_utils import utc_now
        from datetime import timedelta

        now = utc_now()
        upcoming = models.Exam(title="Future Exam", group_id=self.group.id, creator_id=self.teacher.id,
                               organization_id=self.org.id, duration_minutes=30, status="published",
                               start_time=now + timedelta(days=2), end_time=now + timedelta(days=3))
        past = models.Exam(title="Past Exam", group_id=self.group.id, creator_id=self.teacher.id,
                           organization_id=self.org.id, duration_minutes=30, status="published",
                           start_time=now - timedelta(days=3), end_time=now - timedelta(days=2))
        self.db.add_all([upcoming, past]); self.db.commit()
        response = self.client.get("/student/dashboard")
        self.assertEqual(response.status_code, 200, response.text[:300])
        body = response.text
        self.assertIn("Future Exam", body)
        self.assertIn("Past Exam", body)


if __name__ == "__main__":
    unittest.main()
