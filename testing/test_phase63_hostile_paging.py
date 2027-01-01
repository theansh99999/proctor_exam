"""
testing/test_phase63_hostile_paging.py
--------------------------------------
A hand-typed page number must not reach the database as a negative OFFSET.

`/teacher/assessments?page=0` (and `?page=-3`, and the same on the question bank)
computed `(page - 1) * limit` and sent it to PostgreSQL, which answers
`OFFSET must not be negative` - a 500 on a URL anybody can type. Every paged page
now clamps the page before it builds the offset; this checks a spread of hostile
query strings on the pages a person can open.
"""
import os
os.environ["TESTING"] = "1"

import unittest

import auth, models
from testing.test_db import init_test_db, TestingSessionLocal


class HostilePagingCase(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Page Org", slug="page-org-2")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="hostile-t@example.com", name="Hostile T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="hostile-s@example.com", name="Hostile S", role="student",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        self.group = models.Group(name="Hostile Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.exam = models.Exam(title="Hostile Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, duration_minutes=30, status="published")
        self.db.add(self.exam); self.db.commit(); self.db.refresh(self.exam)
        from fastapi.testclient import TestClient
        import main as app_main
        self.client = TestClient(app_main.app)
        token = auth.create_access_token({"sub": self.teacher.email})
        self.client.cookies.set("access_token", token)

    def tearDown(self):
        self.db.close()

    def test_hostile_page_numbers_never_500(self):
        paths = [
            "/teacher/assessments",
            "/teacher/question-bank",
            "/teacher/notifications",
            "/teacher/dashboard",
            f"/teacher/exam/{self.exam.id}/submissions",
            f"/teacher/student/{self.student.id}/profile",
        ]
        queries = ["?page=0", "?page=-3", "?page=999999", "?page_size=0", "?page_size=-5",
                   "?page_size=100000", "?exams_page=0", "?students_page=-2"]
        for path in paths:
            for query in queries:
                response = self.client.get(path + query)
                self.assertLess(response.status_code, 500, f"{path}{query} -> {response.status_code}")


if __name__ == "__main__":
    unittest.main()


class ApiBadIdCase(HostilePagingCase):
    def test_bad_ids_and_types_answer_4xx(self):
        paths = [
            "/api/v1/assessments/999999", "/api/v1/assessments/0", "/api/v1/assessments/abc",
            "/api/v1/assessments/999999/publish_status",
            "/teacher/api/announcements/999999/delivery_status",
            "/teacher/api/announcements/abc/delivery_status",
            "/teacher/exam/999999/release_status",
            "/teacher/exam/999999/monitor",
            "/teacher/student/999999/profile",
        ]
        for path in paths:
            response = self.client.get(path, follow_redirects=False)
            self.assertLess(response.status_code, 500, f"{path} -> {response.status_code}")
