"""
testing/test_phase83_except_visibility.py
-----------------------------------------
The audit counted 174 broad `except Exception:` blocks. Most are deliberate:
an audit row, a notification or a cleanup must never fail the request that
triggered it. The problem is the ones that swallow the failure *silently*, in
the auth flow, where a security step that did nothing leaves no trace at all -
the user thinks they logged out and the token is still valid.

This is the first slice, not the whole sweep: every broad except in
routers/auth_r.py now logs at debug level, and the control flow is unchanged
(the request still succeeds). The remaining broad excepts in the other routers
are recorded as remaining work rather than claimed as done.
"""
import os
os.environ["TESTING"] = "1"

import re
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import auth, main, models
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class SilentSwallowTests(unittest.TestCase):
    def test_the_auth_router_has_no_silent_broad_except(self):
        source = open("routers/auth_r.py").read()
        silent = re.findall(r"except Exception:\s*\n\s*pass\b", source)
        self.assertEqual(silent, [], "a swallowed failure in the auth flow must be logged")

    def test_every_swallowing_broad_except_in_the_auth_router_logs(self):
        lines = open("routers/auth_r.py").read().split("\n")
        swallowing = 0
        for index, line in enumerate(lines):
            if "except Exception:" not in line:
                continue
            window = "\n".join(lines[index:index + 8])
            if "raise " in window:
                continue  # a re-raise is not a swallow
            swallowing += 1
        logged = sum('logger.debug("[AUTH] non-fatal failure ignored"' in line for line in lines)
        self.assertGreater(swallowing, 0)
        self.assertEqual(swallowing, logged,
                         f"{swallowing} swallowing broad excepts but {logged} log lines")


class LogoutStillSucceedsWhenRevocationFailsTests(unittest.TestCase):
    """The behaviour is unchanged: a failing revocation does not block logout."""

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Except Org", slug="except-org")
        self.db.add(org)
        self.db.commit()
        self.user = models.User(email="except-user@example.com", name="User", role="teacher",
                                organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.user)
        self.db.commit()
        self.client = TestClient(main.app)
        self.client.cookies.set("access_token", f"Bearer {auth.create_access_token({'sub': self.user.email})}")

    def tearDown(self):
        self.client.cookies.clear()
        self.db.close()
        cleanup_test_db()

    def test_a_failing_audit_write_is_logged_and_the_logout_still_answers(self):
        from modules.admin.service import AdminService
        with mock.patch.object(AdminService, "log_audit", side_effect=RuntimeError("audit down")):
            with self.assertLogs("examproctor.auth", level="DEBUG") as logs:
                response = self.client.get("/logout", follow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        self.assertTrue(any("non-fatal failure ignored" in line for line in logs.output), logs.output)


if __name__ == "__main__":
    unittest.main()
