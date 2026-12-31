"""
testing/test_phase42_auth_hardening.py
--------------------------------------
Session cookie flags and the bcrypt password limit.

Two defects found in this pass:
1. The login cookie was set with `httponly=True, samesite="lax"` and no `secure`
   flag, ignoring COOKIE_SECURE / COOKIE_SAMESITE in core/config.py - so in
   production, where COOKIE_SECURE defaults to true, the session cookie still
   travelled over plain HTTP.
2. bcrypt hashes only the first 72 bytes. A password longer than that had its
   tail silently ignored: two different 82-character passwords sharing a 72-byte
   prefix both verified against the same hash. Registration now refuses it.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TestPasswordLength(unittest.TestCase):
    def test_short_password_is_accepted(self):
        self.assertIsNone(auth.password_length_error("A" * 72))

    def test_long_password_is_refused_with_a_reason(self):
        message = auth.password_length_error("A" * 73)
        self.assertIsNotNone(message)
        self.assertIn("72", message)

    def test_the_limit_is_bytes_not_characters(self):
        # 30 four-byte emoji are 120 bytes: fine as characters, too long for bcrypt.
        self.assertIsNotNone(auth.password_length_error("\U0001F600" * 30))

    def test_bcrypt_really_does_ignore_the_tail(self):
        # Why the cap exists: this is the behaviour it prevents from mattering.
        head = "A" * 72
        hashed = auth.get_password_hash(head + "FIRST-TAIL")
        self.assertTrue(auth.verify_password(head + "SECOND-TAIL-DIFFERENT", hashed))

    def test_the_user_schema_refuses_a_long_password(self):
        from modules.users.schemas import UserCreateV1
        with self.assertRaises(Exception):
            UserCreateV1(email="long@example.com", password="x" * 80, name="Long")


class TestSessionCookieFlags(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.user = models.User(email="cookie-user@example.com", name="Cookie User", role="teacher",
                                organization_id=None, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.user); self.db.commit()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _login(self):
        # CSRF is enforced on the form; fetch the page first for the token.
        page = self.client.get("/login")
        token = None
        if 'name="csrf_token"' in page.text:
            import re
            match = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
            token = match.group(1) if match else None
        data = {"email": "cookie-user@example.com", "password": "Pass123!"}
        if token:
            data["csrf_token"] = token
        return self.client.post("/login", data=data, follow_redirects=False)

    def test_cookie_is_httponly_and_samesite(self):
        response = self._login()
        cookie = response.headers.get("set-cookie", "")
        self.assertIn("access_token=", cookie, response.text[:200])
        self.assertIn("HttpOnly", cookie)
        self.assertIn("samesite=lax", cookie.lower())

    def test_cookie_is_secure_when_the_deployment_says_so(self):
        with patch("routers.auth_r.COOKIE_SECURE", True):
            response = self._login()
        cookie = response.headers.get("set-cookie", "")
        self.assertIn("Secure", cookie)

    def test_logout_clears_the_cookie(self):
        self._login()
        response = self.client.get("/logout", follow_redirects=False)
        cookie = response.headers.get("set-cookie", "")
        self.assertIn("access_token=", cookie)
        # A deletion is an empty value with an expiry in the past.
        self.assertTrue('expires=' in cookie.lower() or 'max-age=0' in cookie.lower(), cookie)


if __name__ == "__main__":
    unittest.main()
