"""
testing/test_phase61_servicenow_panel.py
----------------------------------------
The submissions page shows the ServiceNow export state, and offers a retry.

The export is API-only, so a teacher could not see a failed export or retry it
without calling the API. The page now reads the sync records behind the
assessment and shows one of four states - never synced, synced, partly exported,
failed - with the provider's error and a Retry button that calls the existing
retry endpoint once per failed record.
"""
import os
os.environ["TESTING"] = "1"

import unittest

import auth, models
from testing.test_db import init_test_db, TestingSessionLocal


class ServiceNowPanelCase(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="SN Org", slug="sn-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="sn-t@example.com", name="SN T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="sn-s@example.com", name="SN S", role="student",
                                   organization_id=self.org.id, password_hash="x")
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        self.group = models.Group(name="SN Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.exam = models.Exam(title="SN Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, duration_minutes=30, status="published")
        self.db.add(self.exam); self.db.commit(); self.db.refresh(self.exam)
        session = models.ExamSession(exam_id=self.exam.id, student_id=self.student.id, attempt_number=1,
                                     status="submitted")
        self.db.add(session); self.db.commit(); self.db.refresh(session)
        self.result = models.ExamResult(exam_id=self.exam.id, student_id=self.student.id,
                                        exam_session_id=session.id, attempt_number=1,
                                        marks_obtained=5.0, total_marks=10.0, percentage=50.0,
                                        pass_fail_status="PASS", is_released=True)
        self.db.add(self.result); self.db.commit(); self.db.refresh(self.result)
        token = auth.create_access_token({"sub": self.teacher.email})
        from fastapi.testclient import TestClient
        import main as app_main
        self.client = TestClient(app_main.app)
        self.client.cookies.set("access_token", token)

    def tearDown(self):
        self.db.close()

    def _record(self, entity_type, entity_id, status, error=None):
        record = models.SyncRecord(
            integration_name="servicenow", organization_id=self.org.id, entity_type=entity_type,
            entity_id=entity_id, idempotency_key=f"servicenow_{self.org.id}_{entity_type}_{entity_id}",
            status=status, last_error=error,
        )
        self.db.add(record); self.db.commit()
        return record

    def _page(self):
        response = self.client.get(f"/teacher/exam/{self.exam.id}/submissions")
        self.assertEqual(response.status_code, 200, response.text[:300])
        return response.text

    def test_never_synced(self):
        body = self._page()
        self.assertIn("Not synced", body)
        self.assertNotIn('id="sn-retry"', body)

    def test_synced(self):
        self._record("assessment", self.exam.id, "synced")
        self._record("result", self.result.id, "synced")
        body = self._page()
        self.assertIn(">Synced<", body)
        self.assertNotIn('id="sn-retry"', body)

    def test_partial_run_shows_counts_and_a_retry(self):
        self._record("assessment", self.exam.id, "synced")
        self._record("result", self.result.id, "failed", error="ServiceNow returned 401 for table u_exam_proctor_result")
        body = self._page()
        self.assertIn("Partly exported", body)
        self.assertIn("1 of 2 exported, 1 failed", body)
        self.assertIn("ServiceNow returned 401", body)
        self.assertIn('id="sn-retry"', body)
        self.assertIn("Retry 1 record", body)

    def test_a_total_failure_says_so_and_offers_the_retry(self):
        self._record("result", self.result.id, "failed", error="Connection timed out")
        body = self._page()
        self.assertIn("Export failed", body)
        self.assertIn("Connection timed out", body)
        self.assertIn('id="sn-retry"', body)


if __name__ == "__main__":
    unittest.main()
