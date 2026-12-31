"""
testing/test_phase29_teacher_audit_and_student_org.py
-----------------------------------------------------
1. The remaining teacher mutations are audited: group create/delete, add and
   remove member, student create/update/delete and exam edit.
2. A student created from the teacher dashboard belongs to the teacher's
   organization. It used to be created with no `organization_id` at all, so the
   account vanished from every organization-scoped list and page.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import models, auth
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class TestTeacherMutationAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Audit2 Org", slug="audit2-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="audit2-teacher@example.com", name="A2 Teacher", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="A2 Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.student = models.User(email="audit2-student@example.com", name="A2 Student", role="student",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.student); self.db.commit()
        self.member = models.GroupMember(group_id=self.group.id, student_email=self.student.email,
                                         student_id=self.student.id)
        self.db.add(self.member); self.db.commit()
        self.h = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.teacher.email})}"}

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _audit(self, action):
        return self.db.query(models.AuditLog).filter_by(action=action).all()

    def test_group_create_and_delete_are_audited(self):
        self.client.post("/teacher/create_group", data={"name": "Brand New"}, headers=self.h, follow_redirects=False)
        self.assertEqual(len(self._audit("teacher.group.create")), 1)
        created = self.db.query(models.Group).filter_by(name="Brand New").first()
        self.assertIsNotNone(created)
        self.client.post(f"/teacher/group/{created.id}/delete", headers=self.h, follow_redirects=False)
        self.assertEqual(len(self._audit("teacher.group.delete")), 1)

    def test_member_add_and_remove_are_audited(self):
        self.client.post(f"/teacher/group/{self.group.id}/add_member",
                         data={"student_email": "fresh-member@example.com"}, headers=self.h, follow_redirects=False)
        self.assertEqual(len(self._audit("teacher.group.member_add")), 1)
        member = self.db.query(models.GroupMember).filter_by(student_email="fresh-member@example.com").first()
        self.assertIsNotNone(member)
        self.client.post(f"/teacher/group/{self.group.id}/member/{member.id}/delete", headers=self.h,
                         follow_redirects=False)
        self.assertEqual(len(self._audit("teacher.group.member_remove")), 1)

    def test_student_create_is_audited_and_joins_the_teachers_organization(self):
        response = self.client.post("/teacher/student/create",
                                    data={"name": "Fresh Student", "email": "fresh-student@example.com",
                                          "password": "Passw0rd!"},
                                    headers=self.h, follow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        student = self.db.query(models.User).filter_by(email="fresh-student@example.com").first()
        self.assertIsNotNone(student)
        self.assertEqual(student.organization_id, self.org.id,
                         "a student created by a teacher must belong to that teacher's organization")
        self.assertEqual(len(self._audit("teacher.student.create")), 1)

    def test_student_update_and_delete_are_audited(self):
        self.client.post(f"/teacher/student/{self.student.id}/update",
                         data={"name": "Renamed Student", "email": self.student.email, "password": ""},
                         headers=self.h, follow_redirects=False)
        self.assertEqual(len(self._audit("teacher.student.update")), 1)
        self.client.post(f"/teacher/student/{self.student.id}/delete", headers=self.h, follow_redirects=False)
        self.assertEqual(len(self._audit("teacher.student.delete")), 1)


if __name__ == "__main__":
    unittest.main()
