"""
testing/test_phase60_servicenow_states.py
-----------------------------------------
The three states a ServiceNow export can end in, and what a retry does.

The success path and the idempotency path were already covered. What was not:
a provider outage (every pending result must be recorded as failed so the retry
sweep can pick it up, and the answer is "failed", not a 500), a partial run (one
result lands, one does not, so the answer is "partial_success"), and a retry
after an outage (it syncs, and it does not create a second record for the same
key).
"""
import json
import os
os.environ["TESTING"] = "1"

import unittest
from unittest.mock import patch

import models
from modules.integrations.registry import get_provider
from modules.integrations.service import IntegrationService
from testing import test_phase8_integrations as phase8


class _FailingProvider:
    name = "servicenow"

    def sync_assessment(self, payload, config):
        raise RuntimeError("ServiceNow unreachable")

    def sync_results(self, results, config):
        raise RuntimeError("ServiceNow unreachable")


class _PartialProvider:
    name = "servicenow"

    def sync_assessment(self, payload, config):
        raise RuntimeError("ServiceNow unreachable")

    def sync_results(self, results, config):
        # The first result lands, the rest do not.
        external = {}
        for index, item in enumerate(results):
            if index == 0:
                external[str(item["result_id"])] = f"sn_res_{item['result_id']}_ok"
        return {"status": "partial", "external_ids": external}


class TestServiceNowExportStates(unittest.TestCase):
    # The phase-8 fixtures, imported by module so this file does not also
    # collect and re-run that whole suite.
    setUp = phase8.TestPhase8Integrations.setUp
    tearDown = phase8.TestPhase8Integrations.tearDown

    def _configure_mock(self):
        cfg = IntegrationService.get_or_create_config(self.db, "servicenow", self.org1.id)
        cfg.is_enabled = True
        cfg.base_url = "https://mock.service-now.com"
        cfg.connection_status = "connected"
        self.db.commit()
        return cfg

    def _result_records(self):
        return (
            self.db.query(models.SyncRecord)
            .filter_by(integration_name="servicenow", entity_type="result")
            .all()
        )

    def test_never_synced_history_is_empty(self):
        response = self.client.get(
            f"/api/v1/integrations/servicenow/history?exam_id={self.exam.id}",
            headers={"Authorization": f"Bearer {self.examiner1_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertEqual(response.json(), [])

    def test_a_provider_outage_records_every_result_as_failed(self):
        self._configure_mock()
        with patch("modules.integrations.service.get_provider", return_value=_FailingProvider()):
            response = self.client.post(
                "/api/v1/integrations/servicenow/sync",
                headers={"Authorization": f"Bearer {self.examiner1_token}"},
                json={"exam_id": self.exam.id, "sync_type": "results", "force_resync": True},
            )
        self.assertEqual(response.status_code, 200, response.text[:300])
        body = response.json()
        self.assertEqual(body["status"], "failed", "an outage is a failed export, not a 500")
        self.assertEqual(body["records_synced"], 0)
        records = self._result_records()
        self.assertEqual(len(records), 1, "one record for the one result, marked failed")
        self.assertEqual(records[0].status, "failed")
        self.assertIn("unreachable", (records[0].last_error or ""))

    def test_a_partial_run_says_so_and_records_both_outcomes(self):
        self._configure_mock()
        second = models.User(email="student2@test.com", name="Student Two", role="student",
                             organization_id=self.org1.id, password_hash="x")
        self.db.add(second); self.db.commit()
        sess = models.ExamSession(exam_id=self.exam.id, student_id=second.id, attempt_number=1,
                                  status="submitted")
        self.db.add(sess); self.db.commit()
        self.db.add(models.ExamResult(
            exam_id=self.exam.id, student_id=second.id, exam_session_id=sess.id, attempt_number=1,
            marks_obtained=5.0, total_marks=20.0, percentage=25.0, pass_fail_status="FAIL",
            is_released=True,
        ))
        self.db.commit()

        with patch("modules.integrations.service.get_provider", return_value=_PartialProvider()):
            response = self.client.post(
                "/api/v1/integrations/servicenow/sync",
                headers={"Authorization": f"Bearer {self.examiner1_token}"},
                json={"exam_id": self.exam.id, "sync_type": "results", "force_resync": True},
            )
        self.assertEqual(response.status_code, 200, response.text[:300])
        body = response.json()
        self.assertEqual(body["status"], "partial_success")
        self.assertEqual(body["records_synced"], 1)
        self.assertEqual(body["records_failed"], 1)
        statuses = sorted(r.status for r in self._result_records())
        self.assertEqual(statuses, ["failed", "synced"])

    def test_a_retry_after_an_outage_syncs_without_a_duplicate(self):
        self._configure_mock()
        with patch("modules.integrations.service.get_provider", return_value=_FailingProvider()):
            self.client.post(
                "/api/v1/integrations/servicenow/sync",
                headers={"Authorization": f"Bearer {self.examiner1_token}"},
                json={"exam_id": self.exam.id, "sync_type": "results", "force_resync": True},
            )
        failed = self._result_records()
        self.assertEqual(len(failed), 1)
        failed_id = failed[0].id

        # The provider comes back: the retry endpoint pushes it again, for real.
        pushed = []

        class _RecordingProvider:
            name = "servicenow"

            def sync_results(self, results, config):
                pushed.extend(results)
                return {"status": "success",
                        "external_ids": {str(r["result_id"]): f"sn_res_{r['result_id']}_retry" for r in results}}

            def sync_assessment(self, payload, config):
                raise RuntimeError("not used here")

        with patch("modules.integrations.service.get_provider", return_value=_RecordingProvider()):
            response = self.client.post(
                f"/api/v1/integrations/servicenow/retry/{failed_id}",
                headers={"Authorization": f"Bearer {self.examiner1_token}"},
            )
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertEqual(len(pushed), 1, "the retry must actually send the record")
        self.assertEqual(pushed[0]["exam_id"], self.exam.id)
        self.db.expire_all()
        records = self._result_records()
        self.assertEqual(len(records), 1, "the retry must not add a second record for the same result")
        self.assertEqual(records[0].status, "synced")
        self.assertEqual(records[0].attempts, 2, "the attempt count records the retry")
        self.assertTrue(records[0].external_reference_id, "the provider's id is stored")


if __name__ == "__main__":
    unittest.main()
