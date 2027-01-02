"""
migrations/migrate_phase18_submission_attempts.py
-------------------------------------------------
Phase 18: a submission belongs to an attempt, not to a student for ever.

`exam_sessions` already carries `(exam_id, student_id, attempt_number)` and the
attempt policies allow retakes, but `submissions` had a unique key on
`(exam_id, student_id)`: a second attempt either overwrote the first result or
raised IntegrityError depending on the path. This migration adds the attempt
number, backfills every existing row to attempt 1, and replaces the unique key
with one that includes it, so a retake is a new row and the first attempt is
kept as evidence.

Additive and idempotent: it adds a column, backfills, and swaps a constraint.
It never deletes a row. If duplicates on the new key somehow exist (a database
where the old constraint was never created), the migration stops and says so
rather than deleting anything.
"""
import sys
import os

from sqlalchemy import inspect, text

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

TABLE = "submissions"
OLD_UNIQUE = "uq_submission_exam_student"
NEW_UNIQUE = "uq_submission_exam_student_attempt"


def _columns(bind):
    return {c["name"] for c in inspect(bind).get_columns(TABLE)}


def _duplicate_count(bind) -> int:
    row = bind.execute(text(f"""
        SELECT COUNT(*) FROM (
            SELECT exam_id, student_id, attempt_number
            FROM {TABLE}
            GROUP BY exam_id, student_id, attempt_number
            HAVING COUNT(*) > 1
        ) AS dupes
    """)).fetchone()
    return int(row[0] or 0)


def _unique_constraints(bind):
    try:
        return {c["name"] for c in inspect(bind).get_unique_constraints(TABLE) if c.get("name")}
    except Exception:
        return set()


def upgrade(db=None) -> dict:
    should_close = False
    if db is None:
        from database import SessionLocal
        db = SessionLocal()
        should_close = True
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else db
        result = {"added_column": False, "backfilled": 0, "dropped_old_key": False,
                  "created_new_key": False}

        if TABLE not in inspect(bind).get_table_names():
            print("[MIGRATION] submissions table does not exist yet - nothing to do.")
            return result

        cols = _columns(bind)
        if "attempt_number" not in cols:
            print("[MIGRATION] Adding submissions.attempt_number...")
            bind.execute(text(
                f"ALTER TABLE {TABLE} ADD COLUMN attempt_number INTEGER NOT NULL DEFAULT 1"
            ))
            result["added_column"] = True
            cols = _columns(bind)

        # Any legacy NULL (a database created before the NOT NULL default took
        # effect) becomes attempt 1: it is the only attempt that exists.
        backfill = bind.execute(text(
            f"UPDATE {TABLE} SET attempt_number = 1 WHERE attempt_number IS NULL"
        ))
        result["backfilled"] = backfill.rowcount or 0

        dupes = _duplicate_count(bind)
        if dupes:
            raise RuntimeError(
                f"{dupes} duplicate (exam_id, student_id, attempt_number) group(s) in "
                f"{TABLE}; refusing to create the new unique key. No rows were changed."
            )

        if bind.dialect.name != "postgresql":
            # SQLite cannot add or drop a table constraint after the fact, and
            # its schemas are built from models (which already carry the new
            # key), so only the column work applies here.
            if hasattr(db, "commit"):
                db.commit()
            print(f"[MIGRATION] submissions attempt model ready (sqlite, column only): {result}")
            return result

        constraints = _unique_constraints(bind)
        if OLD_UNIQUE in constraints:
            print(f"[MIGRATION] Dropping old unique key {OLD_UNIQUE}...")
            if bind.dialect.name == "postgresql":
                bind.execute(text(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {OLD_UNIQUE}"))
            else:
                bind.execute(text(f"DROP INDEX IF EXISTS {OLD_UNIQUE}"))
            result["dropped_old_key"] = True

        constraints = _unique_constraints(bind)
        if NEW_UNIQUE not in constraints:
            print(f"[MIGRATION] Creating unique key {NEW_UNIQUE} (exam_id, student_id, attempt_number)...")
            bind.execute(text(
                f"ALTER TABLE {TABLE} ADD CONSTRAINT {NEW_UNIQUE} "
                f"UNIQUE (exam_id, student_id, attempt_number)"
            ))
            result["created_new_key"] = True

        if hasattr(db, "commit"):
            db.commit()
        print(f"[MIGRATION] submissions attempt model ready: {result}")
        return result
    finally:
        if should_close:
            db.close()


def downgrade(db=None) -> dict:
    """Reverse the constraint swap. The column is kept: dropping it would
    delete data, and an unused column costs nothing."""
    should_close = False
    if db is None:
        from database import SessionLocal
        db = SessionLocal()
        should_close = True
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else db
        if TABLE not in inspect(bind).get_table_names():
            return {"skipped": True}
        constraints = _unique_constraints(bind)
        if NEW_UNIQUE in constraints and bind.dialect.name == "postgresql":
            bind.execute(text(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {NEW_UNIQUE}"))
        dupes = bind.execute(text(f"""
            SELECT COUNT(*) FROM (
                SELECT exam_id, student_id FROM {TABLE} GROUP BY exam_id, student_id HAVING COUNT(*) > 1
            ) AS d
        """)).fetchone()[0]
        if not dupes and OLD_UNIQUE not in constraints:
            bind.execute(text(
                f"ALTER TABLE {TABLE} ADD CONSTRAINT {OLD_UNIQUE} UNIQUE (exam_id, student_id)"
            ))
        if hasattr(db, "commit"):
            db.commit()
        return {"dropped_new_key": True, "duplicates_left": int(dupes or 0)}
    finally:
        if should_close:
            db.close()
