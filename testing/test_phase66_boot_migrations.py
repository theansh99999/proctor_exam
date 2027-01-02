"""
testing/test_phase66_boot_migrations.py
---------------------------------------
The schema has to be current on every host, production included, because the
deployed container has no shell access: a migration that only ran in
development would leave the live database without the new columns and tables.

bootstrap_schema() is the boot entry point. It creates the base schema only on
an empty database and then applies each additive, recorded migration step, so
running it twice changes nothing the second time.
"""
import os
os.environ["TESTING"] = "1"

import inspect
import tempfile
import unittest

from sqlalchemy import create_engine, inspect as sa_inspect, text

import main  # noqa: F401  - import first so the app is configured before models load
from migrations import run_migrations


class BootMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.engine = create_engine(f"sqlite:///{self.tmp.name}")

    def tearDown(self):
        self.engine.dispose()
        os.unlink(self.tmp.name)

    def _applied(self):
        with self.engine.connect() as conn:
            return {r[0] for r in conn.execute(text("SELECT version FROM schema_migrations"))}

    def test_boot_creates_and_records_every_migration_on_an_empty_database(self):
        run_migrations.bootstrap_schema(self.engine)

        applied = self._applied()
        expected = {v for v, _m, _d in run_migrations.MIGRATION_STEPS}
        self.assertEqual(expected, applied)

        tables = set(sa_inspect(self.engine).get_table_names())
        for needed in ("users", "submissions", "exams", "schema_migrations"):
            self.assertIn(needed, tables)

    def test_boot_is_idempotent(self):
        run_migrations.bootstrap_schema(self.engine)
        first = self._applied()

        run_migrations.bootstrap_schema(self.engine)  # a second deploy/boot

        self.assertEqual(first, self._applied())
        self.assertEqual(len(run_migrations.MIGRATION_STEPS), len(first))

    def test_boot_migrations_run_in_the_lifespan_not_at_import(self):
        """The schema is applied once per deploy, in the lifespan, not on import.

        Import time is where every worker raced the same migration list and
        where a failure was logged and ignored. The boot step must live in the
        lifespan and must not be gated on production.
        """
        src = inspect.getsource(main)
        import_block = src.split("@asynccontextmanager", 1)[0]
        self.assertNotIn("bootstrap_schema(engine)", import_block)
        self.assertNotIn("run_migrations", import_block)

        lifespan = src.split("async def lifespan", 1)[1].split("@asynccontextmanager", 1)[0]
        self.assertIn("run_migrations.ensure_schema(engine)", lifespan)
        # the only condition allowed to skip the call is TESTING
        self.assertIn('if not os.getenv("TESTING", ""):', lifespan)
        self.assertNotIn("IS_PRODUCTION and", lifespan)

    def test_a_failed_step_fails_the_boot(self):
        """ensure_schema() must raise, not warn: a half-migrated schema must not serve."""
        original = run_migrations.MIGRATION_STEPS
        run_migrations.MIGRATION_STEPS = original + [
            ("phase_99_broken", "testing.test_phase67_migration_safety", "deliberately broken step"),
        ]
        try:
            with self.assertRaises(run_migrations.MigrationError):
                run_migrations.ensure_schema(self.engine)
        finally:
            run_migrations.MIGRATION_STEPS = original

    def test_upgrade_functions_are_additive(self):
        """No migration step may drop or truncate in its upgrade path."""
        import ast
        import glob
        import re
        bad = re.compile(r"\b(DROP\s+TABLE|DROP\s+COLUMN|TRUNCATE|DELETE\s+FROM)\b", re.I)
        for path in sorted(glob.glob("migrations/migrate_*.py")):
            with open(path) as fh:
                src = fh.read()
            tree = ast.parse(src)
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == "upgrade":
                    segment = ast.get_source_segment(src, node) or ""
                    for line in segment.splitlines():
                        if bad.search(line) and not line.strip().startswith("#"):
                            self.fail(f"{path} upgrade() is destructive: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
