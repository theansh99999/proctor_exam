"""
testing/test_phase68_token_revocation.py
----------------------------------------
JWTs used to have no way back: logout only cleared the cookie, and a password
change left every existing session working. These tests pin the two revocation
paths:

- per session: logout denies the token's jti for the rest of its life
- per user: raising users.token_version invalidates every token minted before

Both are checked by the same validator every route already uses, so a test that
calls `auth.get_current_user_from_token` is testing the real gate.
"""
import os
os.environ.setdefault("TESTING", "1")

import sys
import time
import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from testing.test_db import app, init_test_db, TestingSessionLocal
import models
import auth
from core import token_revocation


def _make_user(db, email, role="student", organization_id=None):
    user = models.User(
        email=email,
        name=email.split("@")[0],
        role=role,
        password_hash=auth.get_password_hash("testpass123"),
        organization_id=organization_id,
        is_active=True,
        is_suspended=False,
        token_version=0,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


class TokenRevocationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(app)

    def setUp(self):
        self.db = TestingSessionLocal()
        self.user = _make_user(self.db, f"revoke-{time.time_ns()}@example.com")

    def tearDown(self):
        self.db.query(models.User).filter(models.User.id == self.user.id).delete()
        self.db.commit()
        self.db.close()

    def _token(self, ver=None):
        return auth.create_access_token(
            data={"sub": self.user.email, "role": self.user.role,
                  "ver": (self.user.token_version if ver is None else ver)},
            expires_delta=timedelta(minutes=5),
        )

    # ── token shape ──────────────────────────────────────────────────────────
    def test_token_carries_jti_iat_and_version(self):
        claims = auth.decode_token_claims(self._token())
        self.assertTrue(claims["jti"])
        self.assertIn("iat", claims)
        self.assertEqual(claims["ver"], 0)
        self.assertEqual(claims["sub"], self.user.email)

    # ── per user: token_version ──────────────────────────────────────────────
    def test_token_minted_before_a_version_bump_is_rejected(self):
        old_token = self._token()
        self.assertEqual(auth.get_current_user_from_token(old_token, self.db).id, self.user.id)

        token_revocation.bump_token_version(self.db, self.user)
        self.db.refresh(self.user)
        self.assertEqual(self.user.token_version, 1)

        with self.assertRaises(Exception) as ctx:
            auth.get_current_user_from_token(old_token, self.db)
        self.assertEqual(getattr(ctx.exception, "status_code", None), 401)

        # a token minted after the bump works
        self.assertEqual(auth.get_current_user_from_token(self._token(), self.db).id, self.user.id)

    def test_password_reset_invalidates_existing_sessions(self):
        """The admin reset path must end the sessions the old password opened."""
        from modules.admin import service as admin_service

        admin = _make_user(self.db, f"admin-{time.time_ns()}@example.com", role="super_admin")
        old_token = self._token()
        self.assertEqual(auth.get_current_user_from_token(old_token, self.db).id, self.user.id)

        result = admin_service.AdminService.reset_user_password(
            db=self.db, user_id=self.user.id, new_password="NewPassw0rd!", current_user=admin
        )
        self.assertEqual(result["user_id"], self.user.id)

        self.db.refresh(self.user)
        self.assertEqual(self.user.token_version, 1)
        with self.assertRaises(Exception) as ctx:
            auth.get_current_user_from_token(old_token, self.db)
        self.assertEqual(getattr(ctx.exception, "status_code", None), 401)

        self.db.query(models.User).filter(models.User.id == admin.id).delete()
        self.db.commit()

    # ── per session: jti denylist ────────────────────────────────────────────
    def test_revoked_jti_is_rejected_before_its_expiry(self):
        token = self._token()
        claims = auth.decode_token_claims(token)
        self.assertEqual(auth.get_current_user_from_token(token, self.db).id, self.user.id)

        token_revocation.revoke_token(claims["jti"], float(claims["exp"]))

        self.assertTrue(token_revocation.is_revoked(claims["jti"]))
        with self.assertRaises(Exception) as ctx:
            auth.get_current_user_from_token(token, self.db)
        self.assertEqual(getattr(ctx.exception, "status_code", None), 401)

        # another session of the same user is untouched
        self.assertEqual(auth.get_current_user_from_token(self._token(), self.db).id, self.user.id)

    def test_logout_denies_the_token_it_cleared(self):
        token = self._token()
        claims = auth.decode_token_claims(token)
        response = self.client.get(
            "/logout",
            cookies={"access_token": f"Bearer {token}"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(token_revocation.is_revoked(claims["jti"]))
        with self.assertRaises(Exception):
            auth.get_current_user_from_token(token, self.db)

    def test_denylist_store_is_reported(self):
        """The API says whether revocations are shared or per-process."""
        self.assertIn(token_revocation.store_name(), ("redis", "memory"))

    def test_expired_denylist_entries_do_not_accumulate(self):
        jti = f"expired-{time.time_ns()}"
        token_revocation.revoke_token(jti, time.time() - 1)
        self.assertFalse(token_revocation.is_revoked(jti))
        self.assertNotIn(jti, token_revocation._local_denylist)


if __name__ == "__main__":
    unittest.main()
