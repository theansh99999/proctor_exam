"""
testing/test_phase26_tenant_isolation.py
----------------------------------------
A teacher must not be able to read or write another organization's data by
guessing an id.

1. `/teacher/student/{id}/profile` used to render any student in the database to
   any teacher: it looked the user up by id and role only. It is now limited to
   students in the teacher's own organization and in one of their groups.
2. `POST /teacher/api/create_exam` accepted any `group_id`, so a teacher could
   plant an exam inside another organization's group. The group now has to
   belong to the teacher.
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


def _exam_payload(group_id):
    now = utc_now()
    return {
        "title": "Tenant Exam", "group_id": group_id, "duration_minutes": 30,
        "passing_marks": 1, "default_marks": 1, "timer_type": "overall",
        "start_time": (now + timedelta(minutes=1)).isoformat(),
        "end_time": (now + timedelta(minutes=31)).isoformat(),
        "questions": [{"text": "Q", "marks": 1,
                       "options": [{"text": "A", "is_correct": True},
                                   {"text": "B", "is_correct": False}]}],
    }


class TestTeacherTenantIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.alpha = self._org("Alpha", "alpha")
        self.beta = self._org("Beta", "beta")

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _org(self, name, slug):
        org = models.Organization(name=name, slug=slug)
        self.db.add(org)
        self.db.commit()
        teacher = models.User(email=f"teacher@{slug}.test", name=f"{name} Teacher", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        student = models.User(email=f"student@{slug}.test", name=f"{name} Student", role="student",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        outsider = models.User(email=f"outsider@{slug}.test", name=f"{name} Outsider", role="student",
                               organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([teacher, student, outsider])
        self.db.commit()
        group = models.Group(name=f"{name} Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group)
        self.db.commit()
        self.db.add(models.GroupMember(group_id=group.id, student_email=student.email, student_id=student.id))
        self.db.commit()
        return {
            "org": org.id, "teacher": teacher, "student": student, "outsider": outsider, "group": group.id,
            "teacher_token": auth.create_access_token({"sub": teacher.email}),
        }

    def _headers(self, org):
        return {"Authorization": f"Bearer {org['teacher_token']}"}

    def test_teacher_cannot_open_another_orgs_student(self):
        response = self.client.get(f"/teacher/student/{self.beta['student'].id}/profile",
                                   headers=self._headers(self.alpha))
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(self.beta["student"].email, response.text)

    def test_teacher_can_open_their_own_student(self):
        response = self.client.get(f"/teacher/student/{self.alpha['student'].id}/profile",
                                   headers=self._headers(self.alpha))
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.alpha["student"].email, response.text)

    def test_teacher_cannot_open_a_student_outside_their_groups(self):
        response = self.client.get(f"/teacher/student/{self.alpha['outsider'].id}/profile",
                                   headers=self._headers(self.alpha))
        self.assertEqual(response.status_code, 404)

    def test_teacher_cannot_create_an_exam_in_another_orgs_group(self):
        response = self.client.post("/teacher/api/create_exam", json=_exam_payload(self.beta["group"]),
                                    headers=self._headers(self.alpha))
        self.assertEqual(response.status_code, 403)
        planted = self.db.query(models.Exam).filter_by(group_id=self.beta["group"]).first()
        self.assertIsNone(planted)

    def test_dashboard_does_not_list_another_orgs_students(self):
        response = self.client.get("/teacher/dashboard", headers=self._headers(self.alpha))
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.alpha["student"].email, response.text)
        self.assertNotIn(self.beta["student"].email, response.text)
        self.assertNotIn(self.beta["outsider"].email, response.text)

    def test_teacher_can_create_an_exam_in_their_own_group(self):
        response = self.client.post("/teacher/api/create_exam", json=_exam_payload(self.alpha["group"]),
                                    headers=self._headers(self.alpha))
        self.assertEqual(response.status_code, 200, response.text)
        created = self.db.query(models.Exam).filter_by(group_id=self.alpha["group"]).first()
        self.assertIsNotNone(created)
        self.assertEqual(created.organization_id, self.alpha["org"])
        self.assertEqual(created.creator_id, self.alpha["teacher"].id)


if __name__ == "__main__":
    unittest.main()
