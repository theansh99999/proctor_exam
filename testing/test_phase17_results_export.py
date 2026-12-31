"""
testing/test_phase17_results_export.py
--------------------------------------
The results export surface.

1. The submissions page offers the export control to the teacher who owns the
   assessment.
2. The export endpoint the control calls is reachable for that teacher and
   refuses a candidate.
3. Exporting twice does not duplicate records (the endpoint is idempotent).
"""
import os
os.environ["TESTING"] = "1"

import unittest
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from time_utils import utc_now
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TestResultsExportSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Export Org", slug="export-org")
        self.db.add(self.org)
        self.db.commit()

        self.teacher = models.User(
            email="export-teacher@example.com", name="Export Teacher", role="teacher",
            organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"),
        )
        self.candidate = models.User(
            email="export-candidate@example.com", name="Export Candidate", role="student",
            organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"),
        )
        self.db.add_all([self.teacher, self.candidate])
        self.db.commit()

        self.group = models.Group(name="Export Cohort", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_email=self.candidate.email, student_id=self.candidate.id))
        self.db.commit()

        now = utc_now()
        self.exam = models.Exam(
            title="Export Exam", group_id=self.group.id, creator_id=self.teacher.id,
            organization_id=self.org.id, start_time=now, end_time=now,
            passing_marks=5.0, default_marks=1.0,
        )
        self.db.add(self.exam)
        self.db.commit()
        self.db.add(models.Submission(exam_id=self.exam.id, student_id=self.candidate.id, score=7.0))
        self.db.commit()

        self.teacher_token = auth.create_access_token({"sub": self.teacher.email})
        self.candidate_token = auth.create_access_token({"sub": self.candidate.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_submissions_page_offers_the_export(self):
        response = self.client.get(
            f"/teacher/exam/{self.exam.id}/submissions",
            headers={"Authorization": f"Bearer {self.teacher_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertIn("Export to ServiceNow", response.text)
        self.assertIn("/api/v1/integrations/servicenow/sync", response.text)

    def test_teacher_can_call_the_export_endpoint(self):
        response = self.client.post(
            "/api/v1/integrations/servicenow/sync",
            json={"exam_id": self.exam.id, "sync_type": "all"},
            headers={"Authorization": f"Bearer {self.teacher_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn(body["status"], ("success", "partial_success", "failed"))
        self.assertEqual(body["exam_id"], self.exam.id)

    def test_candidate_cannot_export(self):
        response = self.client.post(
            "/api/v1/integrations/servicenow/sync",
            json={"exam_id": self.exam.id, "sync_type": "all"},
            headers={"Authorization": f"Bearer {self.candidate_token}"},
        )
        self.assertEqual(response.status_code, 403)

    def test_export_is_idempotent(self):
        first = self.client.post(
            "/api/v1/integrations/servicenow/sync",
            json={"exam_id": self.exam.id, "sync_type": "all"},
            headers={"Authorization": f"Bearer {self.teacher_token}"},
        ).json()
        second = self.client.post(
            "/api/v1/integrations/servicenow/sync",
            json={"exam_id": self.exam.id, "sync_type": "all"},
            headers={"Authorization": f"Bearer {self.teacher_token}"},
        ).json()
        # The first export sends the records; the second recognises them as
        # already synced and sends nothing, so nothing is duplicated.
        self.assertGreaterEqual(first["records_synced"], 1)
        self.assertEqual(second["records_synced"], 0)
        self.assertEqual(second["records_failed"], 0)
        self.assertIn(second["status"], ("success", "partial_success"))


if __name__ == "__main__":
    unittest.main()
