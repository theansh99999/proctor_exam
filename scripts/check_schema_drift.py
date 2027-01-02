"""
scripts/check_schema_drift.py
-----------------------------
A model that gains a column and no migration to match is the failure this
project keeps having: the code is deployed, the ORM queries a column that is
not there, and the first request on that path is a 500 in production. The
suite could not catch it because the tests build their schema from the models
themselves, so the models were always right by construction.

This check compares the ORM's own definition against the database it is
pointed at:

    python scripts/check_schema_drift.py            # the configured DATABASE_URL
    python scripts/check_schema_drift.py --url ...   # some other database

Exit code 0 means every model table and column exists in the database. Exit
code 1 lists what is missing, which is what CI (and a deploy gate) should fail
on. Extra columns and extra tables in the database are reported as notes, not
failures: dropping a column is a destructive migration and is never something
this check should demand.

What it does not do: it does not compare column types or defaults. A changed
type is a migration decision a human makes; the drift that breaks a deploy is
the missing table or column.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import create_engine, inspect

from models import Base


def find_drift(inspector) -> tuple[list[str], list[str]]:
    """Return (missing, extra) schema facts compared with the ORM.

    ``missing`` is fatal: a model table or column the database does not have.
    ``extra`` is informational: something in the database the models no longer
    describe.
    """
    missing: list[str] = []
    extra: list[str] = []

    db_tables = set(inspector.get_table_names())
    model_tables = set(Base.metadata.tables)

    for table_name in sorted(model_tables - db_tables):
        missing.append(f"table {table_name} is in the models but not in the database")

    for table_name in sorted(model_tables & db_tables):
        db_columns = {col["name"] for col in inspector.get_columns(table_name)}
        model_columns = {col.name for col in Base.metadata.tables[table_name].columns}
        for column in sorted(model_columns - db_columns):
            missing.append(f"column {table_name}.{column} is in the models but not in the database")
        for column in sorted(db_columns - model_columns):
            extra.append(f"column {table_name}.{column} exists in the database but not in the models")

    for table_name in sorted(db_tables - model_tables):
        extra.append(f"table {table_name} exists in the database but not in the models")

    return missing, extra


def report(missing: list[str], extra: list[str], stream=sys.stdout) -> bool:
    """Print the result. True when the schema matches (nothing missing)."""
    if missing:
        print("SCHEMA DRIFT: the models describe things this database does not have.", file=stream)
        for item in missing:
            print(f"  missing: {item}", file=stream)
        print("Add a migration (migrations/run_migrations.py) for the above.", file=stream)
    for item in extra:
        print(f"  note: {item}", file=stream)
    if not missing:
        print("Schema matches the models.", file=stream)
    return not missing


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Compare the ORM models with a live database.")
    parser.add_argument("--url", default=None,
                        help="Database URL to check. Defaults to DATABASE_URL / the app config.")
    args = parser.parse_args(argv)

    url = args.url
    if not url:
        from core.config import DATABASE_URL
        url = DATABASE_URL

    engine = create_engine(url)
    try:
        missing, extra = find_drift(inspect(engine))
    finally:
        engine.dispose()

    return 0 if report(missing, extra) else 1


if __name__ == "__main__":
    raise SystemExit(main())
