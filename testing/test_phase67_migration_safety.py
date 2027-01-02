"""
testing/test_phase67_migration_safety.py
----------------------------------------
The migration runner is the one component that can take the site down during a
deploy, so these tests pin the properties the audit asked for:

1. The whole upgrade holds a PostgreSQL advisory lock (two runners cannot apply
   the same step at once).
2. A step and its schema_migrations row commit together: a failing step leaves
   the database unchanged and is not recorded.
3. The CLI refuses a production target without an explicit flag.
4. The retake migration is safe on a populated legacy table, and it refuses
   (rather than deletes) when the data would violate the new key.
5. The token_version migration backfills existing rows.

Each test that needs real DDL runs against its own throwaway PostgreSQL
database, so nothing here touches the suite's database.
"""
import os
os.environ.setdefault("TESTING", "1")

import sys
import types
import unittest
import uuid

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

import main  # noqa: F401  - configures the app before models load
from core.config import DATABASE_URL
from migrations import run_migrations


def _is_postgres(url: str) -> bool:
    return url.startswith("postgresql")


class MigrationRunnerTests(unittest.TestCase):
    """Behaviour that does not need a database of its own."""

    def test_production_gate_requires_explicit_flag(self):
        original_env = run_migrations.ENVIRONMENT
        original_prod = run_migrations.IS_PRODUCTION
        original_flag = os.environ.pop("MIGRATION_ALLOW_PRODUCTION", None)
        run_migrations.ENVIRONMENT = "production"
        run_migrations.IS_PRODUCTION = True
        try:
            engine = create_engine("sqlite://")
            with self.assertRaises(SystemExit):
                run_migrations.production_gate(engine, confirm=False, source="cli")
            # the flag is the explicit consent
            os.environ["MIGRATION_ALLOW_PRODUCTION"] = "true"
            run_migrations.production_gate(engine, confirm=False, source="cli")
            # the boot path is its own consent
            os.environ.pop("MIGRATION_ALLOW_PRODUCTION", None)
            run_migrations.production_gate(engine, confirm=False, source="boot")
        finally:
            run_migrations.ENVIRONMENT = original_env
            run_migrations.IS_PRODUCTION = original_prod
            if original_flag is None:
                os.environ.pop("MIGRATION_ALLOW_PRODUCTION", None)
            else:
                os.environ["MIGRATION_ALLOW_PRODUCTION"] = original_flag

@unittest.skipUnless(_is_postgres(DATABASE_URL), "needs PostgreSQL for advisory locks and DDL")
class PostgresMigrationTests(unittest.TestCase):
    """Real DDL, in a throwaway database."""

    @classmethod
    def setUpClass(cls):
        base = make_url(DATABASE_URL)
        cls.admin = create_engine(
            base.set(database="postgres"), isolation_level="AUTOCOMMIT", future=True
        )
        cls.db_name = f"examproctor_migtest_{uuid.uuid4().hex[:8]}"
        with cls.admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{cls.db_name}"'))
        cls.engine = create_engine(base.set(database=cls.db_name), future=True)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        with cls.admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{cls.db_name}" WITH (FORCE)'))
        cls.admin.dispose()

    def setUp(self):
        with self.engine.begin() as conn:
            for table in ("submissions", "users", "exams", "schema_migrations"):
                conn.execute(text(f"DROP TABLE IF EXISTS {table} CASCADE"))

    def test_a_failing_step_rolls_back_and_is_not_recorded(self):
        """The step's DDL and its version row are one transaction."""
        engine = self.engine
        if True:
            import models
            models.Base.metadata.create_all(bind=engine)

            module = types.ModuleType("testing._failing_migration")
            def upgrade(db=None):
                bind = db.get_bind()
                bind.execute(text("CREATE TABLE half_written (id INTEGER PRIMARY KEY)"))
                raise RuntimeError("boom")
            module.upgrade = upgrade
            sys.modules["testing._failing_migration"] = module

            original = run_migrations.MIGRATION_STEPS
            run_migrations.MIGRATION_STEPS = [
                ("phase_98_failing", "testing._failing_migration", "deliberately failing step"),
            ]
            try:
                with self.assertRaises(run_migrations.MigrationError):
                    run_migrations.run_upgrade(engine, confirm=True, source="boot")
            finally:
                run_migrations.MIGRATION_STEPS = original

            tables = set(inspect(engine).get_table_names())
            self.assertNotIn("half_written", tables, "a failed step must not leave DDL behind")
            with engine.connect() as conn:
                versions = {r[0] for r in conn.execute(text("SELECT version FROM schema_migrations"))}
            self.assertNotIn("phase_98_failing", versions, "a failed step must not be recorded")
        pass


    def test_upgrade_holds_an_advisory_lock(self):
        import models
        models.Base.metadata.create_all(bind=self.engine)

        with run_migrations.advisory_lock(self.engine) as locked:
            self.assertTrue(locked)
            with self.engine.connect() as conn:
                held = conn.execute(text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted"
                )).scalar()
            self.assertGreaterEqual(held, 1)

        with self.engine.connect() as conn:
            after = conn.execute(text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted"
            )).scalar()
        self.assertEqual(after, 0, "the advisory lock must be released")

    def test_two_upgrades_do_not_double_apply(self):
        """Two runners racing the same list both finish, and each step is recorded once."""
        import threading
        import models
        models.Base.metadata.create_all(bind=self.engine)

        errors = []

        def run():
            try:
                run_migrations.run_upgrade(self.engine, confirm=True, source="boot")
            except Exception as exc:  # pragma: no cover - the assertion reports it
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        with self.engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT version, count(*) FROM schema_migrations GROUP BY version HAVING count(*) > 1"
            )).fetchall()
        self.assertEqual(rows, [], "a version must never be applied twice")

    def _legacy_submissions(self, with_unique: bool):
        with self.engine.begin() as conn:
            conn.execute(text("CREATE TABLE users (id SERIAL PRIMARY KEY, email VARCHAR)"))
            conn.execute(text("CREATE TABLE exams (id SERIAL PRIMARY KEY, title VARCHAR)"))
            unique = "CONSTRAINT uq_submission_exam_student UNIQUE (exam_id, student_id)" if with_unique else ""
            conn.execute(text(f"""
                CREATE TABLE submissions (
                    id SERIAL PRIMARY KEY,
                    exam_id INTEGER REFERENCES exams(id),
                    student_id INTEGER REFERENCES users(id),
                    score FLOAT,
                    submitted_at TIMESTAMPTZ DEFAULT now()
                    {',' + unique if unique else ''}
                )
            """))
            conn.execute(text("INSERT INTO users (email) VALUES ('a@example.com'), ('b@example.com')"))
            conn.execute(text("INSERT INTO exams (title) VALUES ('Exam 1')"))
            conn.execute(text(
                "INSERT INTO submissions (exam_id, student_id, score) VALUES (1, 1, 10), (1, 2, 20)"
            ))

    def test_retake_migration_keeps_existing_rows_and_allows_a_retake(self):
        from migrations import migrate_phase18_submission_attempts as m18
        self._legacy_submissions(with_unique=True)

        with self.engine.begin() as conn:
            result = m18.upgrade(conn)
        self.assertTrue(result["added_column"])

        cols = {c["name"] for c in inspect(self.engine).get_columns("submissions")}
        self.assertIn("attempt_number", cols)

        with self.engine.connect() as conn:
            attempts = [r[0] for r in conn.execute(text("SELECT attempt_number FROM submissions ORDER BY id"))]
            self.assertEqual(attempts, [1, 1], "existing rows become attempt 1")
            count = conn.execute(text("SELECT count(*) FROM submissions")).scalar()
            self.assertEqual(count, 2, "no row may be deleted")

            # the old key is gone and a retake can be stored next to the first attempt
            conn.execute(text(
                "INSERT INTO submissions (exam_id, student_id, attempt_number, score) VALUES (1, 1, 2, 15)"
            ))
            conn.commit()
            total = conn.execute(text("SELECT count(*) FROM submissions WHERE exam_id = 1 AND student_id = 1")).scalar()
            self.assertEqual(total, 2)

        # idempotent: a second run changes nothing
        with self.engine.begin() as conn:
            again = m18.upgrade(conn)
        self.assertFalse(again["added_column"])

    def test_retake_migration_refuses_duplicates_instead_of_deleting(self):
        from migrations import migrate_phase18_submission_attempts as m18
        self._legacy_submissions(with_unique=False)
        with self.engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO submissions (exam_id, student_id, score) VALUES (1, 1, 11)"
            ))

        with self.assertRaises(RuntimeError):
            with self.engine.begin() as conn:
                m18.upgrade(conn)

        with self.engine.connect() as conn:
            count = conn.execute(text("SELECT count(*) FROM submissions")).scalar()
        self.assertEqual(count, 3, "the migration must not delete the duplicates it refuses")

    def test_token_version_migration_backfills_existing_users(self):
        from migrations import migrate_phase19_token_version as m19
        with self.engine.begin() as conn:
            conn.execute(text("CREATE TABLE users (id SERIAL PRIMARY KEY, email VARCHAR)"))
            conn.execute(text("INSERT INTO users (email) VALUES ('x@example.com')"))

        with self.engine.begin() as conn:
            result = m19.upgrade(conn)
        self.assertTrue(result["added_column"])

        with self.engine.connect() as conn:
            versions = [r[0] for r in conn.execute(text("SELECT token_version FROM users"))]
        self.assertEqual(versions, [0])

        with self.engine.begin() as conn:
            again = m19.upgrade(conn)
        self.assertFalse(again["added_column"])


if __name__ == "__main__":
    unittest.main()
