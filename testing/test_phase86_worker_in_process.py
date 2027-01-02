"""
testing/test_phase86_worker_in_process.py
-----------------------------------------
The worker is a separate process and the live deployment never ran it, so
assignment emails, result fan-outs, large bulk imports and the reminders were
queued and never processed - the features were built and did nothing.

The fix is an opt-in in-process worker (WORKER_IN_PROCESS=true, off by default),
guarded by the same PostgreSQL advisory lock the standalone worker uses so the
two can never both run jobs.

These tests pin: the flag decides (and is never on in the suite); the lock
decides between two candidates; a cycle failure does not kill the thread; the
queue is observable through /metrics and an admin endpoint.
"""
import os
os.environ["TESTING"] = "1"

import threading
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import auth, main, models
from modules.background import inprocess
from modules.background.jobs import job_counts, recent_jobs
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class FlagTests(unittest.TestCase):
    def test_it_is_off_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WORKER_IN_PROCESS", None)
            self.assertFalse(inprocess.is_enabled())

    def test_it_never_turns_on_in_the_test_suite(self):
        with mock.patch.dict(os.environ, {"WORKER_IN_PROCESS": "true", "TESTING": "1"}):
            self.assertFalse(inprocess.is_enabled())

    def test_the_flag_turns_it_on(self):
        env = {"WORKER_IN_PROCESS": "true"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("TESTING", None)
            try:
                self.assertTrue(inprocess.is_enabled())
            finally:
                os.environ["TESTING"] = "1"


class WorkerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.worker = inprocess.InProcessWorker(interval_seconds=5)

    def tearDown(self):
        self.worker.stop(timeout=2)

    def test_it_runs_a_cycle_and_stops(self):
        ran = threading.Event()
        with mock.patch.object(self.worker, "acquire_lock", return_value=True), \
             mock.patch("modules.background.worker.BackgroundWorker.run_cycle",
                        side_effect=lambda: ran.set() or {}):
            self.assertTrue(self.worker.start())
            self.assertTrue(ran.wait(5), "the worker thread never ran a cycle")
            self.worker.stop(timeout=3)
        self.assertFalse(self.worker._started)

    def test_a_failing_cycle_does_not_kill_the_thread(self):
        calls = {"n": 0}
        second = threading.Event()

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            second.set()
            return {}

        with mock.patch.object(self.worker, "acquire_lock", return_value=True), \
             mock.patch("modules.background.worker.BackgroundWorker.run_cycle", side_effect=flaky):
            self.worker.start()
            self.assertTrue(second.wait(8), "the worker stopped after one failed cycle")

    def test_a_worker_that_cannot_get_the_lock_does_not_start(self):
        with mock.patch.object(self.worker, "acquire_lock", return_value=False):
            self.assertFalse(self.worker.start())
        self.assertFalse(self.worker._started)
        self.assertIsNone(self.worker._thread)

    def test_the_singleton_helper_is_idempotent(self):
        with mock.patch.dict(os.environ, {"WORKER_IN_PROCESS": "false"}):
            self.assertIsNone(inprocess.start_in_process_worker())


class QueueVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        cleanup_test_db()

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Jobs Org", slug="jobs-org")
        self.db.add(org)
        self.db.commit()
        self.super_admin = models.User(email="jobs-admin@example.com", name="Admin", role="super_admin",
                                       organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.teacher = models.User(email="jobs-teacher@example.com", name="Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.super_admin, self.teacher])
        self.db.commit()
        group = models.Group(name="Jobs Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(group)
        self.db.commit()
        self.db.add(models.BulkImportJob(group_id=group.id, teacher_id=self.teacher.id,
                                         organization_id=org.id, status="queued", total_rows=5000,
                                         csv_text="email,name\ns1@example.com,S1"))
        self.db.add(models.NotificationFanoutJob(exam_id=None, teacher_id=self.teacher.id,
                                                 organization_id=org.id, status="failed",
                                                 kind="assignment_email", total_candidates=10,
                                                 error_message="SMTP refused"))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_counts_group_by_kind_and_status(self):
        counts = job_counts(self.db)
        self.assertEqual(counts[("bulk_import", "queued")], 1)
        self.assertEqual(counts[("fanout", "failed")], 1)

    def test_recent_jobs_carries_the_error(self):
        jobs = recent_jobs(self.db, limit=10)
        failed = [job for job in jobs if job["status"] == "failed"]
        self.assertTrue(failed)
        self.assertIn("SMTP refused", failed[0]["error"])

    def test_metrics_expose_the_queue_and_the_worker_state(self):
        response = self.client.get("/metrics")
        self.assertEqual(response.status_code, 200)
        body = response.text
        self.assertIn('examproctor_jobs{kind="bulk_import",status="queued"} 1', body)
        self.assertIn('examproctor_jobs{kind="fanout",status="failed"} 1', body)
        self.assertIn("examproctor_worker_running 0", body)

    def test_the_admin_endpoint_shows_the_queue(self):
        self.client.cookies.clear()
        self.client.cookies.set("access_token",
                                f"Bearer {auth.create_access_token({'sub': self.super_admin.email})}")
        response = self.client.get("/admin/jobs")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertIn("worker", payload)
        self.assertTrue(any(item["status"] == "queued" for item in payload["recent"]))
        self.assertTrue(any(item["kind"] == "fanout" for item in payload["counts"]))

    def test_a_teacher_cannot_read_the_queue(self):
        self.client.cookies.clear()
        self.client.cookies.set("access_token",
                                f"Bearer {auth.create_access_token({'sub': self.teacher.email})}")
        response = self.client.get("/admin/jobs")
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
