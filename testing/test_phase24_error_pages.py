"""
testing/test_phase24_error_pages.py
-----------------------------------
Error responses.

1. A browser hitting a page that does not exist gets a branded page, not raw
   JSON in the address bar.
2. An API call still gets the JSON shape clients parse.
3. The auth redirect is untouched.
4. A forbidden page for a signed-in user is the branded 403.
5. Every response carries the request id, including the error pages.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TestErrorPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Error Org", slug="error-org")
        self.db.add(self.org)
        self.db.commit()
        self.student = models.User(email="error-student@example.com", name="Error Student", role="student",
                                   organization_id=self.org.id,
                                   password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.student)
        self.db.commit()
        self.token = auth.create_access_token({"sub": self.student.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_unknown_page_is_branded_html(self):
        response = self.client.get("/this-page-does-not-exist", headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 404)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("Page not found", response.text)

    def test_unknown_api_route_stays_json(self):
        response = self.client.get("/api/v1/this-endpoint-does-not-exist")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "Not Found")

    def test_unauthenticated_page_request_still_redirects(self):
        response = self.client.get("/teacher/dashboard", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/login")

    def test_forbidden_page_for_a_signed_in_user_is_branded(self):
        response = self.client.get("/admin/users", headers={"Authorization": f"Bearer {self.token}"},
                                   follow_redirects=False)
        self.assertEqual(response.status_code, 403)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("do not have access", response.text)

    def test_request_id_is_returned_on_error_pages(self):
        response = self.client.get("/this-page-does-not-exist",
                                   headers={"Accept": "text/html", "X-Request-ID": "req-abc-123"})
        self.assertEqual(response.headers.get("X-Request-ID"), "req-abc-123")


if __name__ == "__main__":
    unittest.main()
