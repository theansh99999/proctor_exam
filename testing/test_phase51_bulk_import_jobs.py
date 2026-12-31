"""
testing/test_phase51_bulk_import_jobs.py
----------------------------------------
Bulk import: small files inline, large files as a job.

A row costs about 200 ms, almost all of it the bcrypt hash of the generated
password (cycle 53). A 2,000-row cohort therefore cannot run inside one HTTP
request, so a file over the inline limit becomes a bulk_import_jobs row that the
background worker processes, and the page follows its progress.

These tests pin both paths: the small one must stay exactly as it was, and the
job path must report progress, finish, and hand the generated passwords over
once.
"""
import os
os.environ["TESTING"] = "1"

import json
import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import auth, models
from main import app
from modules.background.worker import BackgroundWorker
from modules.groups.bulk_import import INLINE_ROW_LIMIT
from testing.test_db import init_test_db, TestingSessionLocal
from time_utils import utc_now


class BulkImportCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Import Org", slug="import-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="import-t@example.com", name="Import T", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(teacher); self.db.commit()
        self.group = models.Group(name="Import Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(self.group); self.db.commit()
        self.headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': teacher.email})}"}

    def tearDown(self):
        self.db.close()

    def _csv(self, count, prefix="row"):
        rows = "\n".join(f"{prefix}{i}@example.com,{prefix.title()} {i}" for i in range(count))
        return "email,name\n" + rows

    def _post(self, csv_text):
        return self.client.post(
            f"/teacher/api/group/{self.group.id}/bulk_import",
            headers=self.headers,
            data={"csv_text": csv_text},
        )


class TestSmallFileStaysInline(BulkImportCase):
    def test_a_class_import_finishes_in_the_request(self):
        response = self._post(self._csv(10))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["imported"], 10)
        self.assertEqual(body["already_members"], 0)
        self.assertEqual(body["failed"], 0)
        self.assertEqual(len(body["new_credentials"]), 10,
                         "each imported student must get their own password")
        self.assertEqual(
            self.db.query(models.GroupMember).filter(models.GroupMember.group_id == self.group.id).count(), 10
        )
        self.assertEqual(
            self.db.query(models.BulkImportJob).count(), 0, "a small import must not create a job"
        )

    def test_the_small_file_response_has_no_job_fields(self):
        body = self._post(self._csv(5)).json()
        self.assertNotIn("job_id", body)
        self.assertNotIn("poll_url", body)

    def test_bad_rows_are_reported_with_reasons(self):
        csv_text = "email,name\nnot-an-email,Bad\nrow@example.com,Good"
        body = self._post(csv_text).json()
        self.assertEqual(body["imported"], 1)
        self.assertEqual(body["failed"], 1)
        self.assertIn("Invalid or missing email", body["errors"][0]["reason"])


class TestLargeFileBecomesAJob(BulkImportCase):
    def _queued(self, count=INLINE_ROW_LIMIT + 5):
        response = self._post(self._csv(count, prefix="job"))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "queued")
        self.assertIn("job_id", body)
        self.assertIn("poll_url", body)
        self.assertEqual(body["total_rows"], count)
        return body

    def test_a_large_file_answers_immediately_with_a_job(self):
        body = self._queued()
        self.assertEqual(self.db.query(models.BulkImportJob).count(), 1)
        self.assertEqual(
            self.db.query(models.GroupMember).filter(models.GroupMember.group_id == self.group.id).count(),
            0,
            "the request must not import anything itself",
        )

    def test_progress_endpoint_reports_a_queued_job(self):
        body = self._queued()
        status = self.client.get(body["poll_url"], headers=self.headers).json()
        self.assertEqual(status["status"], "queued")
        self.assertEqual(status["processed_rows"], 0)
        self.assertEqual(status["total_rows"], body["total_rows"])

    def test_the_worker_runs_the_job_to_completion(self):
        body = self._queued(INLINE_ROW_LIMIT + 3)
        worker = BackgroundWorker(check_interval_seconds=60)
        processed = worker.process_bulk_import_jobs(self.db)
        self.assertEqual(processed, 1)
        status = self.client.get(body["poll_url"], headers=self.headers).json()
        self.assertEqual(status["status"], "done")
        self.assertEqual(status["imported"], INLINE_ROW_LIMIT + 3)
        self.assertEqual(status["processed_rows"], INLINE_ROW_LIMIT + 3)
        self.assertEqual(status["failed"], 0)

    def test_generated_passwords_are_handed_over_once(self):
        body = self._queued(INLINE_ROW_LIMIT + 2)
        BackgroundWorker(check_interval_seconds=60).process_bulk_import_jobs(self.db)
        first = self.client.get(body["poll_url"], headers=self.headers).json()
        self.assertEqual(len(first["new_credentials"]), INLINE_ROW_LIMIT + 2)
        second = self.client.get(body["poll_url"], headers=self.headers).json()
        self.assertEqual(second["new_credentials"], [], "the passwords must not be readable again")
        self.assertTrue(second["credentials_delivered"])

    def test_a_failed_job_says_why(self):
        body = self._queued()
        job = self.db.query(models.BulkImportJob).filter_by(id=body["job_id"]).first()
        job.csv_text = ""            # nothing the worker can parse
        self.db.commit()
        BackgroundWorker(check_interval_seconds=60).process_bulk_import_jobs(self.db)
        status = self.client.get(body["poll_url"], headers=self.headers).json()
        self.assertEqual(status["status"], "failed")
        self.assertTrue(status["error_message"])

    def test_a_finished_job_is_audited(self):
        body = self._queued(INLINE_ROW_LIMIT + 1)
        BackgroundWorker(check_interval_seconds=60).process_bulk_import_jobs(self.db)
        rows = (
            self.db.query(models.AuditLog)
            .filter(models.AuditLog.action == "teacher.group.bulk_import.completed")
            .all()
        )
        self.assertEqual(len(rows), 1, "the finished import must leave an audit row")
        self.assertIn(str(body["job_id"]), rows[0].metadata_json or "{}")

    def test_another_teacher_cannot_read_the_job(self):
        body = self._queued()
        other = models.User(email="other-t@example.com", name="Other T", role="teacher",
                            organization_id=self.group.organization_id,
                            password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(other); self.db.commit()
        headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': other.email})}"}
        response = self.client.get(body["poll_url"], headers=headers)
        self.assertEqual(response.status_code, 403)


class TestJobClaimingAndRecovery(BulkImportCase):
    """Two workers must not run one import, and a crashed one must not strand it."""

    def _queued_job(self):
        body = self._post(self._csv(INLINE_ROW_LIMIT + 2, prefix="claim")).json()
        self.assertEqual(body["status"], "queued")
        return body

    def test_a_job_is_claimed_by_one_worker_only(self):
        from modules.groups.bulk_import import claim_next_job

        self._queued_job()
        first = claim_next_job(self.db)
        self.assertIsNotNone(first)
        self.assertEqual(first.status, "running")
        second = claim_next_job(self.db)
        self.assertIsNone(second, "a second worker must not take the same job")

    def test_an_interrupted_job_is_queued_again(self):
        from datetime import timedelta

        from modules.groups.bulk_import import requeue_stale_jobs
        from time_utils import utc_now

        body = self._queued_job()
        job = self.db.query(models.BulkImportJob).filter_by(id=body["job_id"]).first()
        job.status = "running"
        job.updated_at = utc_now() - timedelta(minutes=30)
        self.db.commit()

        self.assertEqual(requeue_stale_jobs(self.db), 1)
        self.db.refresh(job)
        self.assertEqual(job.status, "queued")
        self.assertIn("interrupted", job.error_message)

        processed = BackgroundWorker(check_interval_seconds=60).process_bulk_import_jobs(self.db)
        self.assertEqual(processed, 1)
        self.db.refresh(job)
        self.assertEqual(job.status, "done")
        self.assertEqual(job.imported, INLINE_ROW_LIMIT + 2)

    def test_a_running_job_is_left_alone_while_it_is_fresh(self):
        from modules.groups.bulk_import import requeue_stale_jobs

        body = self._queued_job()
        job = self.db.query(models.BulkImportJob).filter_by(id=body["job_id"]).first()
        job.status = "running"
        self.db.commit()
        self.assertEqual(requeue_stale_jobs(self.db), 0)


class TestMigration(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()

    def tearDown(self):
        self.db.close()

    def test_upgrade_creates_the_table_and_keeps_existing_data(self):
        import migrations.migrate_phase14_bulk_import_jobs as migration
        from sqlalchemy import inspect, text

        org = models.Organization(name="Mig Org", slug="mig-org")
        self.db.add(org); self.db.commit()
        before = self.db.query(models.Organization).count()

        result = migration.upgrade(self.db)
        self.assertIn(result["status"], ("success", "skipped"))
        tables = inspect(self.db.get_bind()).get_table_names()
        self.assertIn("bulk_import_jobs", tables)
        self.assertEqual(self.db.query(models.Organization).count(), before)

    def test_upgrade_is_idempotent(self):
        import migrations.migrate_phase14_bulk_import_jobs as migration

        migration.upgrade(self.db)
        again = migration.upgrade(self.db)
        self.assertEqual(again["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
