"""
testing/test_phase85_form_input_kept.py
---------------------------------------
A failed login used to throw away the address the person had just typed: the
error page rendered a blank email field, so the second attempt started from
scratch. Same on registration, where a password that was too short or an email
that already existed came back with an empty form.

These tests pin the field values being carried back into the page.
"""
import os
os.environ["TESTING"] = "1"

import re
import unittest

from fastapi.testclient import TestClient

import auth, main, models
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal, get_csrf_token


def _input_value(html: str, name: str) -> str:
    match = re.search(r'<input[^>]*name="%s"[^>]*>' % name, html)
    assert match, f"no input named {name} in the page"
    value = re.search(r'value="([^"]*)"', match.group(0))
    return value.group(1) if value else ""


class FormInputIsKeptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        cleanup_test_db()

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Form Org", slug="form-org")
        self.db.add(org)
        self.db.commit()
        self.user = models.User(email="form-user@example.com", name="Form User", role="teacher",
                                organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.user)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_a_failed_login_keeps_the_email(self):
        client = TestClient(main.app)
        token = get_csrf_token(client, "/login")
        response = client.post("/login", data={"email": "someone@example.com",
                                              "password": "wrong-password",
                                              "csrf_token": token})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Invalid email or password", response.text)
        self.assertEqual(_input_value(response.text, "email"), "someone@example.com")

    def test_a_short_password_on_registration_keeps_email_and_name(self):
        client = TestClient(main.app)
        token = get_csrf_token(client, "/register")
        response = client.post("/register", data={"email": "new-person@example.com",
                                                  "name": "New Person",
                                                  "password": "short",
                                                  "role": "student",
                                                  "csrf_token": token})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(_input_value(response.text, "email"), "new-person@example.com")
        self.assertEqual(_input_value(response.text, "name"), "New Person")

    def test_a_duplicate_email_keeps_the_email(self):
        client = TestClient(main.app)
        token = get_csrf_token(client, "/register")
        response = client.post("/register", data={"email": "form-user@example.com",
                                                  "name": "Someone Else",
                                                  "password": "Pass123!",
                                                  "role": "student",
                                                  "csrf_token": token})
        self.assertEqual(response.status_code, 200)
        self.assertIn("already registered", response.text)
        self.assertEqual(_input_value(response.text, "email"), "form-user@example.com")


if __name__ == "__main__":
    unittest.main()
