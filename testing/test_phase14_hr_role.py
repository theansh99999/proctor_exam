"""
testing/test_phase14_hr_role.py
-------------------------------
HR is a teacher-level role.

The product decision: the organisation head (org_admin) sits above teacher and
HR, and teacher and HR carry exactly the same powers. This file pins that down:

1. Role helpers treat hr as a teacher: dashboard routing, display name,
   examiner/admin checks, and the permission level used by every gate.
2. An HR user can open the teacher dashboard and the teacher APIs, and cannot
   reach organization administration.
3. The organization head can create an HR user, and the HR title is preserved in
   storage while permissions stay at teacher level.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from core.rbac import (
    PlatformRole,
    TEACHER_ROLES,
    normalize_role,
    is_examiner_or_admin,
    is_org_admin,
    is_candidate,
    get_dashboard_url,
    get_role_display_name,
)
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal, login_client


class TestHrRoleHelpers(unittest.TestCase):
    def test_hr_normalizes_to_the_teacher_permission_level(self):
        self.assertEqual(normalize_role("hr"), PlatformRole.EXAMINER)
        self.assertEqual(normalize_role("teacher"), PlatformRole.EXAMINER)
        self.assertIn(PlatformRole.HR, TEACHER_ROLES)

    def test_hr_is_a_teacher_not_an_admin_or_candidate(self):
        hr_user = models.User(id=1, email="hr@example.com", name="HR", role="hr")
        self.assertTrue(is_examiner_or_admin(hr_user))
        self.assertFalse(is_org_admin(hr_user))
        self.assertFalse(is_candidate(hr_user))

    def test_hr_lands_on_the_teacher_dashboard_and_is_named_hr(self):
        hr_user = models.User(id=1, email="hr@example.com", name="HR", role="hr")
        self.assertEqual(get_dashboard_url(hr_user), "/teacher/dashboard")
        self.assertEqual(get_role_display_name("hr"), "HR")
        self.assertEqual(get_role_display_name("examiner"), "Examiner")


class TestHrRoleAccess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="HR Org", slug="hr-org")
        self.db.add(self.org)
        self.db.commit()

        self.hr = models.User(
            email="hr-user@example.com",
            name="Hiring Lead",
            password_hash=auth.get_password_hash("Pass123!"),
            role="hr",
            organization_id=self.org.id,
        )
        self.db.add(self.hr)
        self.db.commit()
        self.hr_token = auth.create_access_token({"sub": self.hr.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_hr_can_open_the_teacher_dashboard(self):
        response = self.client.get(
            "/teacher/dashboard",
            headers={"Authorization": f"Bearer {self.hr_token}"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 200, response.text[:200])

    def test_hr_can_use_the_teacher_api(self):
        response = self.client.get(
            "/api/v1/assessments",
            headers={"Authorization": f"Bearer {self.hr_token}"},
        )
        self.assertIn(response.status_code, (200, 422), response.text[:200])

    def test_hr_cannot_reach_organization_administration(self):
        response = self.client.get(
            f"/api/v1/admin/organizations/{self.org.id}/users",
            headers={"Authorization": f"Bearer {self.hr_token}"},
        )
        self.assertEqual(response.status_code, 403)

    def test_org_head_can_create_an_hr_user_and_the_title_is_kept(self):
        head = models.User(
            email="head@example.com",
            name="Org Head",
            password_hash=auth.get_password_hash("Pass123!"),
            role="org_admin",
            organization_id=self.org.id,
        )
        self.db.add(head)
        self.db.commit()

        from modules.admin.schemas import UserCreateAdmin
        from modules.admin.service import AdminService

        created = AdminService.create_user(
            self.db,
            UserCreateAdmin(
                email="new-hr@example.com",
                name="New HR",
                password="Pass123!",
                role="hr",
                organization_id=self.org.id,
            ),
            head,
        )
        self.assertEqual(created.role, "hr")
        self.assertTrue(is_examiner_or_admin(created))
        self.assertFalse(is_org_admin(created))


if __name__ == "__main__":
    unittest.main()
