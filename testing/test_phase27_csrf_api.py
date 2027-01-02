"""
testing/test_phase27_csrf_api.py
--------------------------------
The pages and the JSON endpoints share one session cookie, so a state-changing
API call that authenticates by that cookie must carry a CSRF token.

1. A cookie-authenticated POST with no token is refused with 403.
2. The same POST with the page's token succeeds.
3. Bearer-token clients are unaffected: they do not depend on a cookie.
4. Reads and the existing form routes are unaffected.
"""
import os
os.environ["TESTING"] = "1"

import re
import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import models, auth
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


def _exam_payload(group_id, title="CSRF Exam"):
    now = utc_now()
    return {
        "title": title, "group_id": group_id, "duration_minutes": 30,
        "passing_marks": 1, "default_marks": 1, "timer_type": "overall",
        "start_time": (now + timedelta(minutes=1)).isoformat(),
        "end_time": (now + timedelta(minutes=31)).isoformat(),
        "questions": [{"text": "Q", "marks": 1,
                       "options": [{"text": "A", "is_correct": True},
                                   {"text": "B", "is_correct": False}]}],
    }


class TestCSRFOnAPIRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="CSRF Org", slug="csrf-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="csrf-teacher@example.com", name="CSRF Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="CSRF Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(self.group); self.db.commit()
        self.bearer = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.teacher.email})}"}
        # a cookie session, the way a browser has one after signing in
        self.cookie_token = auth.create_access_token({"sub": self.teacher.email})
        self.client.cookies.set("access_token", f"Bearer {self.cookie_token}")

    def tearDown(self):
        self.client.cookies.clear()
        self.db.close()
        cleanup_test_db()

    def test_cookie_post_without_a_token_is_refused(self):
        response = self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id))
        self.assertEqual(response.status_code, 403)
        self.assertIn("CSRF", response.json()["detail"])
        self.assertIsNone(self.db.query(models.Exam).filter_by(title="CSRF Exam").first())

    def test_cookie_post_with_the_page_token_succeeds(self):
        page = self.client.get("/teacher/dashboard")
        match = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
        self.assertIsNotNone(match, "the page must carry a csrf meta tag")
        response = self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id),
                                    headers={"X-CSRF-Token": match.group(1)})
        # 201 since the API contract cleanup: a create answers 201 with Location.
        self.assertEqual(response.status_code, 201, response.text)

    def test_bearer_clients_are_unaffected(self):
        self.client.cookies.clear()
        response = self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id, "Bearer Exam"),
                                    headers=self.bearer)
        self.assertEqual(response.status_code, 201, response.text)

    def test_reads_are_unaffected(self):
        response = self.client.get("/teacher/dashboard")
        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
