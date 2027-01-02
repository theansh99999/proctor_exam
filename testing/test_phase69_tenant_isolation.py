"""
testing/test_phase69_tenant_isolation.py
----------------------------------------
The 24 tenant checks used to be one conjunction:

    if user.organization_id and exam.organization_id and user.organization_id != exam.organization_id:
        raise 403

which passes when either side is NULL. The concrete exploit the audit found: an
`org_admin` whose own `organization_id` is NULL skipped the comparison, and the
very next line in `analytics._can_view_exam` returned True for org_admin, so
that account could read the analytics of every assessment on the platform.

These tests pin the deny-by-default helper and the two places where the old
logic was worst.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from fastapi import HTTPException
from fastapi.testclient import TestClient

import auth, models
from core.rbac import require_org_access, can_access_org
from main import app
from modules.analytics.service import AnalyticsService, _can_view_exam
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class _User:
    def __init__(self, role, organization_id):
        self.role = role
        self.organization_id = organization_id


class RequireOrgAccessTests(unittest.TestCase):
    """The helper's decision table, with no database involved."""

    def test_super_admin_reaches_everything(self):
        require_org_access(_User("super_admin", None), None, "assessment")
        require_org_access(_User("super_admin", 1), 2, "assessment")

    def test_user_without_an_organization_is_denied(self):
        with self.assertRaises(HTTPException) as ctx:
            require_org_access(_User("org_admin", None), 2, "assessment")
        self.assertEqual(ctx.exception.status_code, 403)

    def test_user_without_an_organization_is_denied_even_when_the_resource_has_none(self):
        with self.assertRaises(HTTPException) as ctx:
            require_org_access(_User("org_admin", None), None, "assessment")
        self.assertEqual(ctx.exception.status_code, 403)

    def test_resource_without_an_organization_is_denied(self):
        with self.assertRaises(HTTPException) as ctx:
            require_org_access(_User("examiner", 1), None, "assessment")
        self.assertEqual(ctx.exception.status_code, 403)

    def test_cross_organization_is_denied(self):
        with self.assertRaises(HTTPException) as ctx:
            require_org_access(_User("examiner", 1), 2, "assessment")
        self.assertEqual(ctx.exception.status_code, 403)

    def test_same_organization_is_allowed(self):
        require_org_access(_User("examiner", 1), 1, "assessment")

    def test_boolean_form_matches(self):
        self.assertTrue(can_access_org(_User("examiner", 1), 1))
        self.assertFalse(can_access_org(_User("examiner", 1), 2))
        self.assertFalse(can_access_org(_User("org_admin", None), 2))


class NullOrgAdminTests(unittest.TestCase):
    """The exploit path, end to end through the analytics service and the API."""

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="beta Org", slug="beta-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="teacher-beta@example.com", name="beta Teacher", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(teacher); self.db.commit()
        group = models.Group(name="beta Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.exam = models.Exam(title="beta Exam", group_id=group.id, creator_id=teacher.id,
                                organization_id=org.id, start_time=now - timedelta(minutes=5),
                                end_time=now + timedelta(hours=1), duration_minutes=60, passing_marks=1,
                                default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()

        # The account the audit describes: org_admin, no organization.
        self.null_admin = models.User(email="admin-nowhere@example.com", name="Nowhere Admin",
                                      role="org_admin", organization_id=None,
                                      password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.null_admin); self.db.commit()

        self.org_admin = models.User(email="admin-beta@example.com", name="beta Admin", role="org_admin",
                                     organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.org_admin); self.db.commit()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _headers(self, email):
        token = auth.create_access_token({"sub": email})
        return {"Authorization": f"Bearer {token}"}

    def test_analytics_visibility_denies_a_null_org_org_admin(self):
        self.assertFalse(_can_view_exam(self.null_admin, self.exam))

    def test_analytics_visibility_still_allows_the_same_org_admin(self):
        self.assertTrue(_can_view_exam(self.org_admin, self.exam))

    def test_question_analytics_endpoint_refuses_a_null_org_org_admin(self):
        response = self.client.get(
            f"/api/v1/analytics/assessments/{self.exam.id}/questions",
            headers=self._headers(self.null_admin.email),
        )
        self.assertEqual(response.status_code, 403, response.text)

    def test_question_analytics_endpoint_allows_the_owning_org_admin(self):
        response = self.client.get(
            f"/api/v1/analytics/assessments/{self.exam.id}/questions",
            headers=self._headers(self.org_admin.email),
        )
        self.assertEqual(response.status_code, 200, response.text)


if __name__ == "__main__":
    unittest.main()
