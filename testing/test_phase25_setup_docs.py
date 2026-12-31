"""
testing/test_phase25_setup_docs.py
----------------------------------
The documented setup path has to work on a machine that has never run the app.

1. `python migrations/run_migrations.py upgrade` works on a completely empty
   database (it used to crash with NoSuchTableError: users, because every step
   is additive and assumes the ORM schema is already there).
2. The upgrade is idempotent: a second run applies nothing and does not fail.
3. Phase 13 accepts both an Engine (what the runner passes) and a Session (what
   scripts pass); it used to raise "'Engine' object has no attribute 'get_bind'"
   and take the whole upgrade, and the app's own startup migration, down with it.
4. The background worker's sync-retry loop queries a column that exists
   (SyncRecord.attempts, not the non-existent retry_count).
5. Documentation stays true: every environment variable the code reads is
   documented, and every docs/ link in the README resolves.
"""
import os
os.environ["TESTING"] = "1"

import pathlib
import re
import tempfile
import unittest

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

import models
from migrations import run_migrations
from migrations.migrate_phase13_proctoring_detection import upgrade as phase13_upgrade
from modules.background.worker import BackgroundWorker
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestMigrationsOnEmptyDatabase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmpdir, "fresh.db")
        self.engine = create_engine(f"sqlite:///{self.db_path}")

    def tearDown(self):
        self.engine.dispose()

    def _applied(self):
        with self.engine.connect() as conn:
            return run_migrations.get_applied_migrations(conn)

    def test_upgrade_works_on_an_empty_database(self):
        run_migrations.run_upgrade(self.engine, confirm=True)

        expected = {version for version, _module, _desc in run_migrations.MIGRATION_STEPS}
        self.assertEqual(self._applied(), expected)

        inspector = inspect(self.engine)
        self.assertIn("proctoring_policies", inspector.get_table_names())
        columns = {c["name"] for c in inspector.get_columns("proctoring_policies")}
        self.assertIn("look_away_threshold_seconds", columns)
        self.assertIn("phone_detection", columns)

    def test_upgrade_is_idempotent(self):
        run_migrations.run_upgrade(self.engine, confirm=True)
        first = self._applied()
        # A second run must apply nothing and must not raise.
        run_migrations.run_upgrade(self.engine, confirm=True)
        self.assertEqual(self._applied(), first)

    def test_status_reports_every_step_after_upgrade(self):
        run_migrations.run_upgrade(self.engine, confirm=True)
        self.assertEqual(len(self._applied()), len(run_migrations.MIGRATION_STEPS))


class TestPhase13MigrationSignatures(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.engine = create_engine(f"sqlite:///{os.path.join(self.tmpdir, 'p13.db')}")
        models.Base.metadata.create_all(bind=self.engine)
        with self.engine.begin() as conn:
            conn.execute(text("DROP TABLE proctoring_policies"))
            conn.execute(text(
                "CREATE TABLE proctoring_policies (id INTEGER PRIMARY KEY, exam_id INTEGER)"
            ))

    def tearDown(self):
        self.engine.dispose()

    def _columns(self):
        return {c["name"] for c in inspect(self.engine).get_columns("proctoring_policies")}

    def test_accepts_an_engine(self):
        result = phase13_upgrade(self.engine)
        self.assertEqual(result["status"], "success")
        self.assertEqual(set(result["columns_added"]),
                         {"look_away_threshold_seconds", "phone_detection"})
        self.assertIn("phone_detection", self._columns())

    def test_accepts_a_session(self):
        Session = sessionmaker(bind=self.engine)
        session = Session()
        try:
            result = phase13_upgrade(session)
        finally:
            session.close()
        self.assertEqual(result["status"], "success")
        self.assertIn("look_away_threshold_seconds", self._columns())

    def test_second_run_adds_nothing(self):
        phase13_upgrade(self.engine)
        result = phase13_upgrade(self.engine)
        self.assertEqual(result["columns_added"], [])


class TestWorkerSyncRetry(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Worker Org", slug="worker-org")
        self.db.add(self.org)
        self.db.commit()
        self.super_admin = models.User(
            email="worker-admin@example.com", name="Worker Admin", role="super_admin",
            organization_id=self.org.id, password_hash="x",
        )
        self.db.add(self.super_admin)
        self.db.commit()
        self.worker = BackgroundWorker(check_interval_seconds=1)

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _failed_sync(self, attempts):
        record = models.SyncRecord(
            integration_name="servicenow", organization_id=self.org.id,
            entity_type="result", entity_id=1,
            idempotency_key=f"worker-{attempts}-{os.urandom(4).hex()}",
            status="failed", attempts=attempts, last_error="timeout",
        )
        self.db.add(record)
        self.db.commit()
        return record

    def test_retry_loop_does_not_error_on_a_failed_record(self):
        record = self._failed_sync(attempts=1)
        # The loop used to raise AttributeError on every poll and return 0.
        self.worker.process_failed_sync_retries(self.db)
        self.db.refresh(record)
        self.assertGreaterEqual(record.attempts, 2)

    def test_exhausted_records_are_not_retried(self):
        record = self._failed_sync(attempts=3)
        retried = self.worker.process_failed_sync_retries(self.db)
        self.assertEqual(retried, 0)
        self.db.refresh(record)
        self.assertEqual(record.attempts, 3)

    def test_sync_record_model_has_every_column_the_worker_queries(self):
        self.assertTrue(hasattr(models.SyncRecord, "attempts"))
        self.assertFalse(hasattr(models.SyncRecord, "retry_count"))


class TestDocumentationStaysTrue(unittest.TestCase):
    def _documented_names(self):
        documented = set()
        for doc in (".env.example", ".env.production.example", "docs/ENVIRONMENT_VARIABLES.md"):
            path = REPO_ROOT / doc
            if path.exists():
                documented |= set(re.findall(r"\b([A-Z][A-Z0-9_]{2,})\b", path.read_text()))
        return documented

    def test_every_env_var_the_code_reads_is_documented(self):
        documented = self._documented_names()
        undocumented = set()
        for path in REPO_ROOT.rglob("*.py"):
            if ".git" in path.parts or "testing" in path.parts:
                continue
            text = path.read_text(errors="ignore")
            for match in re.finditer(r'os\.getenv\(\s*["\']([A-Z0-9_]+)["\']', text):
                if match.group(1) not in documented:
                    undocumented.add(match.group(1))
        self.assertEqual(undocumented, set(),
                         f"env vars read by code but missing from the docs: {sorted(undocumented)}")

    def test_readme_doc_links_resolve(self):
        readme = (REPO_ROOT / "README.md").read_text()
        linked = set(re.findall(r"\]\((docs/[A-Za-z0-9_./-]+)\)", readme))
        self.assertTrue(linked, "README should link its operational docs")
        missing = [link for link in linked if not (REPO_ROOT / link).exists()]
        self.assertEqual(missing, [], f"README links to files that do not exist: {missing}")

    def test_readme_does_not_promise_an_older_test_count(self):
        readme = (REPO_ROOT / "README.md").read_text()
        self.assertIsNone(re.search(r"\b\d{2,3}-test\b", readme),
                          "README states a fixed test count; it drifts as the suite grows")


if __name__ == "__main__":
    unittest.main()
