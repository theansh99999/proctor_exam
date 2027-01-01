"""
testing/test_phase22_validation_edges.py
----------------------------------------
Validation and edge cases a real user will hit.

1. An exam cannot be created or edited with a blank or oversized title, a zero or
   negative duration, or an end time before its start time.
2. Bulk student import hashes the shared default password once per request
   instead of once per row, so importing a class does not take a minute.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TestExamValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Validation Org", slug="validation-org")
        self.db.add(self.org)
        self.db.commit()
        self.teacher = models.User(email="val-teacher@example.com", name="Val Teacher", role="teacher",
                                   organization_id=self.org.id,
                                   password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher)
        self.db.commit()
        self.group = models.Group(name="Val Cohort", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _create(self, **overrides):
        payload = {
            "title": "Valid Exam", "group_id": self.group.id,
            "start_time": "2027-02-01T10:00:00Z", "end_time": "2027-02-01T11:00:00Z",
            "duration_minutes": 60, "passing_marks": 2.0,
            "questions": [{"text": "Q", "marks": 2, "options": [{"text": "A", "is_correct": True}]}],
        }
        payload.update(overrides)
        return self.client.post("/teacher/api/create_exam", json=payload,
                                headers={"Authorization": f"Bearer {self.token}"},
                                follow_redirects=False)

    def test_blank_title_is_rejected(self):
        self.assertEqual(self._create(title="   ").status_code, 400)

    def test_oversized_title_is_rejected(self):
        self.assertEqual(self._create(title="A" * 5000).status_code, 400)

    def test_zero_duration_is_rejected(self):
        self.assertEqual(self._create(duration_minutes=0).status_code, 400)

    def test_negative_duration_is_rejected(self):
        self.assertEqual(self._create(duration_minutes=-30).status_code, 400)

    def test_end_before_start_is_rejected(self):
        response = self._create(start_time="2027-02-01T12:00:00Z", end_time="2027-02-01T10:00:00Z")
        self.assertEqual(response.status_code, 400)

    def test_a_valid_exam_still_creates(self):
        response = self._create()
        self.assertIn(response.status_code, (200, 201, 302), response.text[:200])


class TestBulkImportHashing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Hash Org", slug="hash-org")
        self.db.add(self.org)
        self.db.commit()
        self.teacher = models.User(email="hash-teacher@example.com", name="Hash Teacher", role="teacher",
                                   organization_id=self.org.id,
                                   password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher)
        self.db.commit()
        self.group = models.Group(name="Hash Cohort", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_each_imported_student_gets_its_own_password_hash(self):
        rows = "email,name\n" + "\n".join(f"bulk{i}@example.com,Student {i}" for i in range(30))
        calls = {"n": 0}
        real_hash = auth.get_password_hash

        def counting_hash(password):
            calls["n"] += 1
            return real_hash(password)

        # The batch used to share one literal default password, so one hash was
        # enough. Every imported student now gets a random password of their own
        # (shown once to the teacher), so each new student costs a hash - about
        # 200 ms each on this box, which is why the import is a background job.
        with patch("routers.teacher_r.auth.get_password_hash", side_effect=counting_hash):
            response = self.client.post(
                f"/teacher/api/group/{self.group.id}/bulk_import",
                data={"csv_text": rows},
                headers={"Authorization": f"Bearer {self.token}"},
            )
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertEqual(response.json()["imported"], 30)
        self.assertEqual(calls["n"], 30, "one hash per new student, none shared")

        # Importing the same rows again creates nobody and hashes nothing.
        calls["n"] = 0
        with patch("routers.teacher_r.auth.get_password_hash", side_effect=counting_hash):
            again = self.client.post(
                f"/teacher/api/group/{self.group.id}/bulk_import",
                data={"csv_text": rows},
                headers={"Authorization": f"Bearer {self.token}"},
            )
        self.assertEqual(again.status_code, 200, again.text[:200])
        self.assertEqual(calls["n"], 0, "an existing student is not re-hashed")


if __name__ == "__main__":
    unittest.main()
