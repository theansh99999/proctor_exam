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

    def test_boot_migrations_are_not_gated_on_production(self):
        """A production boot must reach bootstrap_schema, not skip it."""
        src = inspect.getsource(main)
        boot = src.split("# Schema at boot.", 1)[1].split("@asynccontextmanager", 1)[0]
        self.assertIn("bootstrap_schema(engine)", boot)
        # the only condition allowed to skip the call is TESTING
        self.assertNotIn("IS_PRODUCTION and", boot)
        self.assertNotIn("not IS_PRODUCTION:", boot.split("bootstrap_schema")[0].replace(
            "if not IS_PRODUCTION:", ""))
        self.assertIn('if not os.getenv("TESTING", ""):', boot)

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
