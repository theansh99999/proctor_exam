"""
testing/test_phase37_user_facing_errors.py
------------------------------------------
What a person sees when a request is wrong.

A page route reached with a malformed id used to answer with pydantic's raw
validation JSON - {"detail":[{"type":"int_parsing","loc":["path","exam_id"],
"input":"abc"}]} - which a browser renders as a wall of text and a user cannot
act on. Pages now get a branded page; API clients keep the JSON they parse.
"""
import os
os.environ["TESTING"] = "1"

import unittest

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class TestUserFacingErrors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Err Org", slug="err-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="err-teacher@example.com", name="Err Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_malformed_id_on_a_page_renders_a_page_not_validation_json(self):
        response = self.client.get("/teacher/exam/abc/export/csv", headers=self.headers)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertNotIn("int_parsing", response.text)
        self.assertNotIn('"loc"', response.text)
        self.assertIn("not valid", response.text)

    def test_malformed_id_on_an_api_route_keeps_json(self):
        response = self.client.get(
            "/api/v1/analytics/reports/assessments/abc/results.csv",
            headers={**self.headers, "Accept": "application/json"},
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("application/json", response.headers["content-type"])
        self.assertIn("detail", response.json())

    def test_unknown_page_is_a_branded_404(self):
        response = self.client.get("/teacher/does-not-exist", headers=self.headers)
        self.assertEqual(response.status_code, 404)
        self.assertIn("text/html", response.headers["content-type"])

    def test_unknown_api_route_stays_json(self):
        response = self.client.get("/api/v1/definitely-not-a-route", headers=self.headers)
        self.assertEqual(response.status_code, 404)
        self.assertIn("application/json", response.headers["content-type"])


if __name__ == "__main__":
    unittest.main()
