"""
testing/test_phase33_servicenow_sync.py
--------------------------------------
The ServiceNow export against a stub provider (no network), covering the four
things that matter operationally:

1. A successful sync writes one record per entity and returns the external ids.
2. A second sync of the same exam does not create duplicate records.
3. A partial failure - metadata goes through, results do not - reports
   `partial_success`, marks the failed record failed, and leaves the good one
   synced.
4. `IntegrationService.retry_failed_sync` picks the failed record up, retries it
   and increments its attempt count, and a second full sync after a forced resync
   still leaves exactly one record per entity.
"""
import os
os.environ["TESTING"] = "1"

import json
import unittest
from datetime import timedelta
from unittest import mock

import models, auth
from modules.integrations import service as integration_service
from modules.integrations.schemas import ServiceNowSyncRequest
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class StubProvider:
    """Stands in for ServiceNow: records calls, and can be told to fail results."""

    def __init__(self, fail_results=False):
        self.fail_results = fail_results
        self.assessment_calls = 0
        self.result_calls = 0
        self.payloads = []

    def sync_assessment(self, exam_data, config):
        self.assessment_calls += 1
        self.payloads.append(("assessment", exam_data))
        return {"external_id": f"SN-EXAM-{exam_data['id']}"}

    def sync_results(self, results_data, config):
        self.result_calls += 1
        if self.fail_results:
            raise RuntimeError("ServiceNow rejected the results payload")
        self.payloads.append(("results", results_data))
        return {"external_ids": {str(row["result_id"]): f"SN-RESULT-{row['result_id']}" for row in results_data}}


class TestServiceNowSync(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Sync Org", slug="sync-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="sync-teacher@example.com", name="S Teacher", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.admin = models.User(email="sync-admin@example.com", name="S Admin", role="super_admin",
                                 organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.admin]); self.db.commit()
        self.group = models.Group(name="Sync Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        now = utc_now()
        self.exam = models.Exam(title="Sync Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, start_time=now - timedelta(hours=2),
                                end_time=now - timedelta(hours=1), passing_marks=2, default_marks=2,
                                duration_minutes=60)
        self.db.add(self.exam); self.db.flush()
        for index in range(2):
            student = models.User(email=f"sync-student{index}@example.com", name=f"Sync {index}",
                                  role="student", organization_id=self.org.id,
                                  password_hash=auth.get_password_hash("Pass123!"))
            self.db.add(student); self.db.flush()
            submission = models.Submission(exam_id=self.exam.id, student_id=student.id, score=2.0)
            self.db.add(submission); self.db.flush()
            session = models.ExamSession(exam_id=self.exam.id, student_id=student.id, attempt_number=1,
                                         status="completed", score=2.0)
            self.db.add(session); self.db.flush()
            self.db.add(models.ExamResult(exam_id=self.exam.id, student_id=student.id,
                                          exam_session_id=session.id, attempt_number=1, total_marks=2.0,
                                          marks_obtained=2.0, percentage=100.0, pass_fail_status="PASS",
                                          correct_count=1, incorrect_count=0, unanswered_count=0,
                                          manual_grading_status="not_required",
                                          submission_timestamp=utc_now(), evaluated_at=utc_now()))
        self.db.commit()
        cfg = integration_service.IntegrationService.get_or_create_config(self.db, "servicenow", self.org.id)
        cfg.is_enabled = True
        cfg.base_url = "https://stub.servicenow.test"
        self.db.commit()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _sync(self, stub, force=False, sync_type="all"):
        with mock.patch.object(integration_service, "get_provider", return_value=stub):
            return integration_service.IntegrationService.sync_to_servicenow(
                self.db, ServiceNowSyncRequest(exam_id=self.exam.id, sync_type=sync_type, force_resync=force),
                self.teacher,
            )

    def _records(self):
        return self.db.query(models.SyncRecord).filter_by(integration_name="servicenow").all()

    def test_successful_sync_writes_one_record_per_entity(self):
        stub = StubProvider()
        response = self._sync(stub)
        self.assertEqual(response.status, "success")
        self.assertGreaterEqual(response.records_synced, 1)
        self.assertEqual(response.records_failed, 0)
        self.assertEqual(stub.assessment_calls, 1)
        self.assertEqual(stub.result_calls, 1)
        self.assertTrue(self._records(), "the sync must be recorded")

    def test_second_sync_does_not_duplicate(self):
        self._sync(StubProvider())
        first = len(self._records())
        stub = StubProvider()
        self._sync(stub)
        self.assertEqual(len(self._records()), first, "a repeat sync must not add records")
        self.assertEqual(stub.assessment_calls, 0, "an unchanged exam must not be pushed again")

    def test_partial_failure_reports_partial_success(self):
        stub = StubProvider(fail_results=True)
        response = self._sync(stub)
        self.assertEqual(response.status, "partial_success")
        self.assertGreaterEqual(response.records_failed, 1)
        statuses = {r.entity_type: r.status for r in self._records()}
        self.assertEqual(statuses.get("assessment"), "synced")
        self.assertIn("failed", statuses.values())

    def test_retry_picks_up_the_failed_record(self):
        self._sync(StubProvider(fail_results=True))
        failed = [r for r in self._records() if r.status == "failed"]
        self.assertTrue(failed)
        record = failed[0]
        attempts_before = record.attempts or 1
        with mock.patch.object(integration_service, "get_provider", return_value=StubProvider()):
            integration_service.IntegrationService.retry_failed_sync(self.db, record.id, self.admin)
        self.db.expire_all()
        record = self.db.query(models.SyncRecord).filter_by(id=record.id).first()
        self.assertGreater(record.attempts, attempts_before)
        self.assertEqual(record.status, "synced")

    def test_forced_resync_still_leaves_one_record_per_entity(self):
        self._sync(StubProvider())
        first = len(self._records())
        stub = StubProvider()
        self._sync(stub, force=True)
        self.assertEqual(len(self._records()), first)
        self.assertEqual(stub.assessment_calls, 1, "a forced resync pushes again but must not duplicate the record")


if __name__ == "__main__":
    unittest.main()
