"""
testing/test_phase65_custom_export.py
-------------------------------------
The general export: any HTTPS endpoint, JSON or CSV, mapped fields, dry run, and
a read-back import.

The integration framework, the sync records, the idempotency keys and the retry
endpoint are the ones ServiceNow already used; this provider is the "any site"
case on top of them. A local HTTP server stands in for the external site so the
request the provider really sends can be inspected.
"""
import json
import os
os.environ["TESTING"] = "1"

import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import auth, models
from modules.integrations.registry import get_provider
from modules.integrations.service import IntegrationService
from testing.test_db import init_test_db, TestingSessionLocal


class _Recorder(BaseHTTPRequestHandler):
    received = []
    respond_status = 200
    respond_body = b'{"external_ids": {}}'

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else ""
        type(self).received.append({
            "method": self.command,
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": body,
        })
        self.send_response(type(self).respond_status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(type(self).respond_body)

    do_POST = _handle
    do_PUT = _handle
    do_GET = _handle

    def log_message(self, *args):
        pass


class CustomExportCase(unittest.TestCase):
    def setUp(self):
        _Recorder.received = []
        _Recorder.respond_status = 200
        _Recorder.respond_body = b'{"external_ids": {}}'
        self.server = HTTPServer(("127.0.0.1", 0), _Recorder)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/results"

        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Export Org", slug="export-org")
        self.other_org = models.Organization(name="Other Export Org", slug="other-export-org")
        self.db.add_all([self.org, self.other_org]); self.db.commit()
        self.teacher = self._user("export-t@example.com", "teacher", self.org)
        self.stranger = self._user("export-stranger@example.com", "teacher", self.other_org)
        self.student = self._user("export-s@example.com", "student", self.org)
        self.group = models.Group(name="Export Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.exam = models.Exam(title="Export Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, duration_minutes=30, status="published")
        self.db.add(self.exam); self.db.commit(); self.db.refresh(self.exam)
        session = models.ExamSession(exam_id=self.exam.id, student_id=self.student.id, attempt_number=1,
                                     status="submitted")
        self.db.add(session); self.db.commit(); self.db.refresh(session)
        self.result = models.ExamResult(exam_id=self.exam.id, student_id=self.student.id,
                                        exam_session_id=session.id, attempt_number=1, marks_obtained=7.5,
                                        total_marks=10.0, percentage=75.0, pass_fail_status="PASS",
                                        is_released=True)
        self.db.add(self.result); self.db.commit(); self.db.refresh(self.result)
        self._configure()

    def tearDown(self):
        self.db.close()
        self.server.shutdown()
        self.server.server_close()

    def _user(self, email, role, org):
        user = models.User(email=email, name=email.split("@")[0], role=role, organization_id=org.id,
                           password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(user); self.db.commit(); self.db.refresh(user)
        return user

    def _configure(self, **overrides):
        cfg = IntegrationService.get_or_create_config(self.db, "custom_export", self.org.id)
        cfg.is_enabled = True
        cfg.base_url = self.url
        cfg.auth_type = overrides.get("auth_type", "bearer")
        cfg.encrypted_credentials = json.dumps(overrides.get("credentials", {"token": "secret-token"}))
        metadata = {
            "method": overrides.get("method", "POST"),
            "payload_format": overrides.get("payload_format", "json"),
            "headers": overrides.get("headers", {"X-Team": "exams"}),
            "field_mapping": overrides.get("field_mapping", {}),
        }
        cfg.config_metadata = json.dumps(metadata)
        self.db.commit()
        return cfg

    def test_the_provider_sends_only_mapped_fields(self):
        provider = get_provider("custom_export")
        row = provider.map_row(
            {"student_email": "a@b.c", "student_name": "A", "score": 3, "secret": "must not leak"},
            {"field_mapping": {"student_email": "email", "score": "mark"}},
        )
        self.assertEqual(row, {"email": "a@b.c", "mark": 3})

    def test_an_export_posts_the_mapped_json_and_records_it(self):
        self._configure(field_mapping={"student_email": "candidate", "score": "marks"})
        out = IntegrationService.export_results_to(self.db, "custom_export", self.exam.id, self.teacher)
        self.assertEqual(out["status"], "success", out)
        self.assertEqual(out["records_synced"], 1)
        self.assertEqual(len(_Recorder.received), 1)
        sent = _Recorder.received[0]
        self.assertEqual(sent["method"], "POST")
        self.assertEqual(sent["headers"]["authorization"], "Bearer secret-token")
        self.assertEqual(sent["headers"]["x-team"], "exams")
        body = json.loads(sent["body"])
        self.assertEqual(body["records"][0], {"candidate": "export-s@example.com", "marks": 7.5},
                         "only the mapped fields go out")
        record = self.db.query(models.SyncRecord).filter_by(entity_type="result", entity_id=self.result.id).first()
        self.assertEqual(record.status, "synced")
        self.assertTrue(record.external_reference_id)

    def test_a_second_export_sends_nothing_new(self):
        IntegrationService.export_results_to(self.db, "custom_export", self.exam.id, self.teacher)
        first = len(_Recorder.received)
        again = IntegrationService.export_results_to(self.db, "custom_export", self.exam.id, self.teacher)
        self.assertEqual(again["records_synced"], 0)
        self.assertEqual(len(_Recorder.received), first, "the sync record stops a second send")

    def test_a_dry_run_sends_one_sample_and_records_nothing(self):
        out = IntegrationService.export_results_to(self.db, "custom_export", self.exam.id, self.teacher, dry_run=True)
        self.assertEqual(out["status"], "dry_run")
        self.assertEqual(out["would_send"], 1)
        self.assertEqual(len(_Recorder.received), 1)
        self.assertEqual(_Recorder.received[0]["headers"].get("x-examproctor-dry-run"), "true")
        self.assertEqual(self.db.query(models.SyncRecord).count(), 0, "a dry run writes no sync records")

    def test_a_failing_endpoint_records_the_error(self):
        _Recorder.respond_status = 500
        out = IntegrationService.export_results_to(self.db, "custom_export", self.exam.id, self.teacher)
        self.assertEqual(out["status"], "failed", out)
        self.assertEqual(out["records_failed"], 1)
        record = self.db.query(models.SyncRecord).filter_by(entity_type="result", entity_id=self.result.id).first()
        self.assertEqual(record.status, "failed")
        self.assertIn("500", record.last_error or "")

    def test_csv_format_is_sent_as_csv(self):
        self._configure(payload_format="csv", field_mapping={"student_email": "email", "score": "mark"})
        IntegrationService.export_results_to(self.db, "custom_export", self.exam.id, self.teacher)
        sent = _Recorder.received[0]
        self.assertEqual(sent["headers"]["content-type"], "text/csv")
        self.assertTrue(sent["body"].startswith("email,mark"))

    def test_the_import_reads_records_back_and_updates_results(self):
        _Recorder.respond_body = json.dumps({"records": [
            {"student_email": "export-s@example.com", "score": 9.0, "percentage": 90.0, "pass_fail_status": "PASS"},
            {"student_email": "nobody@example.com", "score": 1.0},
        ]}).encode()
        out = IntegrationService.import_results_from(self.db, "custom_export", self.exam.id, self.teacher)
        self.assertEqual(out["records_read"], 2)
        self.assertEqual(out["updated"], 1)
        self.assertEqual(out["unmatched_count"], 1, "an unknown candidate is reported, not guessed")
        self.db.expire_all()
        refreshed = self.db.query(models.ExamResult).filter_by(id=self.result.id).first()
        self.assertEqual(refreshed.marks_obtained, 9.0)
        self.assertEqual(refreshed.percentage, 90.0)

    def test_another_organization_cannot_export(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as raised:
            IntegrationService.export_results_to(self.db, "custom_export", self.exam.id, self.stranger)
        self.assertEqual(raised.exception.status_code, 403)
        self.assertEqual(_Recorder.received, [], "nothing left the building")


if __name__ == "__main__":
    unittest.main()
