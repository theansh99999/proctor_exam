"""
testing/test_phase30_teacher_ownership_contract.py
--------------------------------------------------
Pins what every teacher-facing endpoint does when the exam or group is not the
caller's. This file exists so the ownership checks can be consolidated into one
helper without silently changing any of these answers.

The current contract, recorded before the refactor:

| endpoint                                   | not yours              |
|--------------------------------------------|------------------------|
| GET  /teacher/exam/{id}/submissions        | 302 to the dashboard   |
| GET  /teacher/exam/{id}/student/{s}/flags  | 302 to the dashboard   |
| GET  /teacher/exam/{id}/export/csv         | 403                    |
| GET  /teacher/exam/{id}/settings           | 403                    |
| GET  /teacher/exam/{id}/monitor            | 403                    |
| POST /teacher/api/edit_exam/{id}           | 403                    |
| POST /teacher/exam/{id}/delete             | 404                    |
| POST /teacher/exam/{id}/release_results    | 403                    |
| GET  /teacher/group/{id}                   | 302 to the dashboard   |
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


class TestTeacherOwnershipContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.owner = self._teacher("owner")
        self.other = self._teacher("other")
        self.group = models.Group(name="Owner Group", teacher_id=self.owner.id,
                                  organization_id=self.owner.organization_id)
        self.db.add(self.group); self.db.commit()
        self.other_group = models.Group(name="Other Group", teacher_id=self.other.id,
                                        organization_id=self.other.organization_id)
        self.db.add(self.other_group); self.db.commit()
        now = utc_now()
        self.exam = models.Exam(title="Owner Exam", group_id=self.group.id, creator_id=self.owner.id,
                                organization_id=self.owner.organization_id,
                                start_time=now - timedelta(minutes=5), end_time=now + timedelta(minutes=55),
                                passing_marks=2, default_marks=2, duration_minutes=60)
        self.db.add(self.exam); self.db.flush()
        question = models.Question(exam_id=self.exam.id, text="Q", marks=2)
        self.db.add(question); self.db.flush()
        self.db.add(models.Option(question_id=question.id, text="A", is_correct=True))
        self.student = models.User(email="contract-student@example.com", name="C Student", role="student",
                                   organization_id=self.owner.organization_id,
                                   password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.student); self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_email=self.student.email,
                                       student_id=self.student.id))
        self.flag = models.CheatFlag(exam_id=self.exam.id, student_id=self.student.id,
                                     description="tab", severity="medium")
        self.db.add(self.flag); self.db.commit()
        self.owner_h = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.owner.email})}"}
        self.other_h = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.other.email})}"}

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _teacher(self, tag):
        org = models.Organization(name=f"{tag} Org", slug=f"{tag}-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email=f"{tag}@contract.test", name=f"{tag.title()} Teacher", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(teacher); self.db.commit()
        return teacher

    def _get(self, path, headers):
        return self.client.get(path, headers=headers, follow_redirects=False)

    # ── the endpoints that redirect a non-owner to the dashboard ─────────────
    def test_submissions_page_redirects_for_a_non_owner(self):
        response = self._get(f"/teacher/exam/{self.exam.id}/submissions", self.other_h)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], "/teacher/dashboard")

    def test_flags_page_redirects_for_a_non_owner(self):
        response = self._get(f"/teacher/exam/{self.exam.id}/student/{self.student.id}/flags", self.other_h)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], "/teacher/dashboard")

    def test_group_page_redirects_for_a_non_owner(self):
        response = self._get(f"/teacher/group/{self.group.id}", self.other_h)
        self.assertEqual(response.status_code, 302)

    # ── the endpoints that answer 403 ────────────────────────────────────────
    def test_export_csv_is_403_for_a_non_owner(self):
        self.assertEqual(self._get(f"/teacher/exam/{self.exam.id}/export/csv", self.other_h).status_code, 403)

    def test_exam_settings_is_403_for_a_non_owner(self):
        self.assertEqual(self._get(f"/teacher/exam/{self.exam.id}/settings", self.other_h).status_code, 403)

    def test_monitor_is_403_for_a_non_owner(self):
        self.assertEqual(self._get(f"/teacher/exam/{self.exam.id}/monitor", self.other_h).status_code, 403)

    def test_edit_exam_is_403_for_a_non_owner(self):
        now = utc_now()
        payload = {
            "title": "Hijacked",
            "start_time": (now + timedelta(minutes=1)).isoformat(),
            "end_time": (now + timedelta(minutes=61)).isoformat(),
            "duration_minutes": 60,
            "timer_type": "overall",
            "passing_marks": 2,
            "default_marks": 2,
            "questions": [{"text": "Q", "marks": 2,
                           "options": [{"text": "A", "is_correct": True}]}],
        }
        response = self.client.post(f"/teacher/api/edit_exam/{self.exam.id}", json=payload, headers=self.other_h)
        self.assertEqual(response.status_code, 403)

    def test_release_results_is_403_for_a_non_owner(self):
        response = self.client.post(f"/teacher/exam/{self.exam.id}/release_results", headers=self.other_h,
                                    follow_redirects=False)
        self.assertEqual(response.status_code, 403)

    # ── the endpoint that answers 404 ────────────────────────────────────────
    def test_delete_exam_is_404_for_a_non_owner(self):
        response = self.client.post(f"/teacher/exam/{self.exam.id}/delete", headers=self.other_h,
                                    follow_redirects=False)
        self.assertEqual(response.status_code, 404)

    # ── the owner still gets in ──────────────────────────────────────────────
    def test_owner_reaches_every_endpoint(self):
        self.assertEqual(self._get(f"/teacher/exam/{self.exam.id}/submissions", self.owner_h).status_code, 200)
        self.assertEqual(self._get(f"/teacher/exam/{self.exam.id}/settings", self.owner_h).status_code, 200)
        self.assertEqual(self._get(f"/teacher/exam/{self.exam.id}/monitor", self.owner_h).status_code, 200)
        self.assertEqual(self._get(f"/teacher/exam/{self.exam.id}/export/csv", self.owner_h).status_code, 200)
        self.assertEqual(self._get(f"/teacher/group/{self.group.id}", self.owner_h).status_code, 200)
        self.assertEqual(self._get(f"/teacher/exam/{self.exam.id}/student/{self.student.id}/flags",
                                   self.owner_h).status_code, 200)


if __name__ == "__main__":
    unittest.main()
