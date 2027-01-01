"""
testing/test_phase62_new_endpoint_scope.py
------------------------------------------
The endpoints added this run stay inside the caller's organization.

Two progress endpoints came with the background jobs:
`GET /api/v1/assessments/{id}/publish_status` and
`GET /teacher/api/announcements/{id}/delivery_status`. Both are scoped: a teacher
in another organization must not be able to read either, and a candidate must not
reach the teacher one.
"""
import os
os.environ["TESTING"] = "1"

import unittest

import auth, models
from testing.test_db import init_test_db, TestingSessionLocal


class NewEndpointScopeCase(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org_a = models.Organization(name="Scope A", slug="scope-a")
        self.org_b = models.Organization(name="Scope B", slug="scope-b")
        self.db.add_all([self.org_a, self.org_b]); self.db.commit()

        def _user(email, role, org):
            user = models.User(email=email, name=email, role=role, organization_id=org.id,
                               password_hash=auth.get_password_hash("Pass123!"))
            self.db.add(user); self.db.commit(); self.db.refresh(user)
            return user

        self.teacher_a = _user("a-t@example.com", "teacher", self.org_a)
        self.teacher_b = _user("b-t@example.com", "teacher", self.org_b)
        self.student_b = _user("b-s@example.com", "student", self.org_b)

        self.group_a = models.Group(name="Scope Group A", teacher_id=self.teacher_a.id, organization_id=self.org_a.id)
        self.db.add(self.group_a); self.db.commit()
        self.exam_a = models.Exam(title="Scoped Exam", group_id=self.group_a.id, creator_id=self.teacher_a.id,
                                  organization_id=self.org_a.id, duration_minutes=30, status="published")
        self.db.add(self.exam_a); self.db.commit(); self.db.refresh(self.exam_a)
        self.announcement_a = models.Announcement(
            organization_id=self.org_a.id, sender_id=self.teacher_a.id, title="Scoped announcement",
            content="Body", target_type="group", target_id=self.group_a.id, channel="email",
            recipient_count=1, status="sending",
        )
        self.db.add(self.announcement_a); self.db.commit(); self.db.refresh(self.announcement_a)

        from fastapi.testclient import TestClient
        import main as app_main
        self.client = TestClient(app_main.app)

    def tearDown(self):
        self.db.close()

    def _as(self, user):
        token = auth.create_access_token({"sub": user.email})
        self.client.cookies.set("access_token", token)
        return self.client

    def test_another_organizations_teacher_cannot_read_the_publish_status(self):
        response = self._as(self.teacher_b).get(f"/api/v1/assessments/{self.exam_a.id}/publish_status")
        self.assertIn(response.status_code, (403, 404), response.text[:200])

    def test_the_owner_can_read_the_publish_status(self):
        response = self._as(self.teacher_a).get(f"/api/v1/assessments/{self.exam_a.id}/publish_status")
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertIn("status", response.json()["data"])

    def test_another_organizations_teacher_cannot_read_the_delivery_status(self):
        response = self._as(self.teacher_b).get(
            f"/teacher/api/announcements/{self.announcement_a.id}/delivery_status")
        self.assertIn(response.status_code, (403, 404), response.text[:200])

    def test_a_candidate_cannot_read_the_delivery_status(self):
        response = self._as(self.student_b).get(
            f"/teacher/api/announcements/{self.announcement_a.id}/delivery_status")
        self.assertIn(response.status_code, (401, 403), response.text[:200])

    def test_the_owner_can_read_the_delivery_status(self):
        response = self._as(self.teacher_a).get(
            f"/teacher/api/announcements/{self.announcement_a.id}/delivery_status")
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertIn("announcement_status", response.json())


if __name__ == "__main__":
    unittest.main()
