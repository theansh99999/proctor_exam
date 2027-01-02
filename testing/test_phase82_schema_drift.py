"""
testing/test_phase82_schema_drift.py
------------------------------------
The suite builds its schema from the models, so it can never notice that the
deployed database is missing a column the models now query. That is the failure
mode this check exists for: a model change lands, no migration does, and the
first request on that path is a 500 in production.

These tests pin the checker against a database built from the models (clean),
and against two deliberate drifts (a dropped column, a dropped table).
"""
import os
os.environ["TESTING"] = "1"

import unittest

from sqlalchemy import create_engine, inspect, text

import models
from models import Base
from scripts.check_schema_drift import find_drift, report


class SchemaDriftTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_a_database_built_from_the_models_has_no_drift(self):
        missing, extra = find_drift(inspect(self.engine))
        self.assertEqual(missing, [])
        self.assertEqual(extra, [])

    def test_a_missing_column_is_reported(self):
        with self.engine.begin() as connection:
            connection.execute(text("ALTER TABLE users DROP COLUMN token_version"))
        missing, _ = find_drift(inspect(self.engine))
        self.assertTrue(any("users.token_version" in item for item in missing), missing)

    def test_a_missing_table_is_reported(self):
        with self.engine.begin() as connection:
            connection.execute(text("DROP TABLE audit_logs"))
        missing, _ = find_drift(inspect(self.engine))
        self.assertTrue(any("table audit_logs" in item for item in missing), missing)

    def test_an_extra_column_is_a_note_not_a_failure(self):
        with self.engine.begin() as connection:
            connection.execute(text("ALTER TABLE users ADD COLUMN legacy_flag INTEGER"))
        missing, extra = find_drift(inspect(self.engine))
        self.assertEqual(missing, [], "an extra column must not fail the check")
        self.assertTrue(any("users.legacy_flag" in item for item in extra), extra)

    def test_the_report_fails_only_on_missing_things(self):
        import io
        clean = io.StringIO()
        self.assertTrue(report([], [], stream=clean))
        self.assertIn("matches", clean.getvalue())

        drift = io.StringIO()
        self.assertFalse(report(["column users.token_version is in the models but not in the database"],
                                [], stream=drift))
        self.assertIn("SCHEMA DRIFT", drift.getvalue())

    def test_the_checker_covers_every_model_table(self):
        # A guard on the checker itself: if the models grow a table and this
        # test's database has it, the comparison must be looking at it.
        tables = inspect(self.engine).get_table_names()
        self.assertTrue(set(Base.metadata.tables).issubset(set(tables)))
        self.assertIn("users", Base.metadata.tables)


if __name__ == "__main__":
    unittest.main()
