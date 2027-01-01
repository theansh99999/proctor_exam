"""
testing/test_phase59_teacher_pages_volume.py
--------------------------------------------
The teacher pages at volume: the alert feed is paged, and a null-window exam does
not take a teacher page down.

At the 10k volume `/teacher/notifications` rendered every unresolved cheat flag:
163 MB of HTML in 8.4 s. It pages at 25 now and answers in 0.08 s with 49.7 KB.
The dashboard, the assessments list and the notifications page also compared or
formatted a null start/end time; each returned 500 until the guards below.
"""
import os
os.environ["TESTING"] = "1"

import unittest

import auth, models
from testing.test_db import init_test_db, TestingSessionLocal


class TeacherVolumeCase(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Vol Org", slug="vol-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="vol-t@example.com", name="Vol T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="vol-s@example.com", name="Vol S", role="student",
                                   organization_id=self.org.id, password_hash="x")
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        self.group = models.Group(name="Vol Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_id=self.student.id,
                                       student_email=self.student.email))
        self.exam = models.Exam(title="Vol Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, duration_minutes=30, status="published",
                                start_time=None, end_time=None)
        self.db.add(self.exam); self.db.commit(); self.db.refresh(self.exam)
        token = auth.create_access_token({"sub": self.teacher.email})
        from fastapi.testclient import TestClient
        import main as app_main
        self.client = TestClient(app_main.app)
        self.client.cookies.set("access_token", token)

    def tearDown(self):
        self.db.close()

    def _flags(self, count):
        for i in range(count):
            self.db.add(models.CheatFlag(
                exam_id=self.exam.id, student_id=self.student.id, event_type="tab_switch",
                severity="medium", description=f"flag {i}", validation_status="valid",
                is_resolved=False,
            ))
        self.db.commit()

    def test_the_alert_feed_pages_and_stays_small(self):
        self._flags(120)
        response = self.client.get("/teacher/notifications")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertLess(len(response.content), 120_000, "120 flags must not all render")
        self.assertIn("pagination", response.text)
        self.assertIn("Page 1 of 5", response.text)

        second = self.client.get("/teacher/notifications?page=2")
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(response.text, second.text)

    def test_the_dashboard_survives_an_exam_with_no_window(self):
        response = self.client.get("/teacher/dashboard")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("Vol Exam", response.text)

    def test_the_assessments_page_survives_an_exam_with_no_window(self):
        response = self.client.get("/teacher/assessments")
        self.assertEqual(response.status_code, 200, response.text[:300])


if __name__ == "__main__":
    unittest.main()
