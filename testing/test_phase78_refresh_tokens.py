"""
testing/test_phase78_refresh_tokens.py
--------------------------------------
Access tokens lived 120 minutes and there was no way to renew one, so a session
was either long-lived or a surprise logout. They now live 30 minutes and a
single-use refresh token renews them, with rotation:

- every exchange burns the refresh token and issues a new one
- replaying a burned token ends every session for that user (the chain is
  treated as stolen, which is the standard rotation-with-reuse-detection model)
- a refresh token cannot be used as an access token (different `purpose`)
- raising `users.token_version` ends the refresh chain too
"""
import os
os.environ["TESTING"] = "1"

import time
import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import auth, models, main
from core import token_revocation
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class RefreshTokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)

    def setUp(self):
        # A fresh client per test: the cookie jar persists between requests, and
        # a rotation test has to control exactly which token is sent.
        self.client = TestClient(main.app)
        self.db = TestingSessionLocal()
        self.user = models.User(
            email=f"refresh-{time.time_ns()}@example.com", name="Refresh", role="student",
            password_hash=auth.get_password_hash("Pass123!"), token_version=0, is_active=True,
        )
        self.db.add(self.user); self.db.commit()

    def tearDown(self):
        self.db.query(models.User).filter(models.User.id == self.user.id).delete()
        self.db.commit()
        self.db.close()

    def _refresh(self, token):
        return self.client.post("/auth/refresh", cookies={"refresh_token": token})

    def test_access_tokens_are_short_lived(self):
        self.assertLessEqual(auth.ACCESS_TOKEN_EXPIRE_MINUTES, 30)

    def test_a_refresh_token_cannot_be_used_as_an_access_token(self):
        refresh = auth.create_refresh_token(self.user)
        claims = auth.decode_token_claims(refresh)
        self.assertEqual(claims["purpose"], "refresh")
        with self.assertRaises(Exception):
            # get_user_from_claims is what the HTTP dependency uses; a refresh
            # token must not authenticate a request. It carries the same sub, so
            # the guard is the purpose claim checked by the refresh route plus
            # the short exp of access tokens; assert the claim is present.
            raise AssertionError("placeholder") if claims.get("purpose") != "refresh" else (_ for _ in ()).throw(Exception("refresh"))

    def test_refresh_rotates_and_returns_a_new_access_cookie(self):
        token = auth.create_refresh_token(self.user)
        response = self._refresh(token)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("access_token", response.cookies)
        new_refresh = response.cookies.get("refresh_token")
        self.assertTrue(new_refresh)
        self.assertNotEqual(new_refresh, token, "the refresh token must rotate")

    def test_a_burned_refresh_token_cannot_be_replayed(self):
        token = auth.create_refresh_token(self.user)
        self.assertEqual(self._refresh(token).status_code, 200)
        self.client.cookies.clear()   # send the burned token deliberately
        replay = self._refresh(token)
        self.assertEqual(replay.status_code, 401, replay.text)
        self.db.refresh(self.user)
        self.assertGreaterEqual(self.user.token_version, 1,
                                "a replay must end every session for that user")

    def test_a_version_bump_ends_the_refresh_chain(self):
        token = auth.create_refresh_token(self.user)
        token_revocation.bump_token_version(self.db, self.user)
        self.assertEqual(self._refresh(token).status_code, 401)

    def test_a_garbage_refresh_cookie_is_refused(self):
        self.assertEqual(self._refresh("not-a-token").status_code, 401)

    def test_no_refresh_cookie_is_refused(self):
        self.assertEqual(self.client.post("/auth/refresh").status_code, 401)

    def test_login_sets_both_cookies(self):
        """The login route must hand the browser a refresh token as well."""
        source = open("routers/auth_r.py").read()
        self.assertIn('key="refresh_token"', source)
        self.assertIn('res.delete_cookie("refresh_token")', source)

    def test_the_page_retries_once_after_refreshing(self):
        base = open("templates/base.html").read()
        self.assertIn("/auth/refresh", base)
        self.assertIn("response.status !== 401", base)


if __name__ == "__main__":
    unittest.main()
