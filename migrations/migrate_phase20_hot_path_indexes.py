"""
migrations/migrate_phase20_hot_path_indexes.py
----------------------------------------------
Phase 20: composite indexes for the filters the hot pages actually use.

The schema had no composite index beyond its unique keys, so Postgres had to
pick one single-column index and filter the rest by hand:

- cheat_flags(exam_id, student_id, timestamp)   live monitor, per-candidate flags
- exam_sessions(status, overall_deadline)       the worker's expiry scan
- submissions(exam_id, student_id)              every dashboard and export
- notifications(user_id, is_read, created_at)   the unread badge and the inbox
- audit_logs(organization_id, created_at)       the admin audit page

Additive and idempotent: CREATE INDEX IF NOT EXISTS, and each index is skipped
when its table or a column is missing, so the step is safe on an older schema.
"""
import sys
import os

from sqlalchemy import inspect, text

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

INDEXES = [
    ("ix_cheat_flags_exam_student_ts", "cheat_flags", ["exam_id", "student_id", "timestamp"]),
    ("ix_exam_sessions_status_deadline", "exam_sessions", ["status", "overall_deadline"]),
    ("ix_submissions_exam_student", "submissions", ["exam_id", "student_id"]),
    ("ix_notifications_user_read_created", "notifications", ["user_id", "is_read", "created_at"]),
    ("ix_audit_org_created", "audit_logs", ["organization_id", "created_at"]),
]


def upgrade(db=None) -> dict:
    should_close = False
    if db is None:
        from database import SessionLocal
        db = SessionLocal()
        should_close = True
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else db
        inspector = inspect(bind)
        tables = set(inspector.get_table_names())
        created, skipped = [], []

        for name, table, columns in INDEXES:
            if table not in tables:
                skipped.append(f"{name} (no {table})")
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            missing = [c for c in columns if c not in existing]
            if missing:
                skipped.append(f"{name} (missing {','.join(missing)})")
                continue
            print(f"[MIGRATION] Creating index {name} on {table}({', '.join(columns)})...")
            bind.execute(text(
                f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({', '.join(columns)})"
            ))
            created.append(name)

        if hasattr(db, "commit"):
            db.commit()
        print(f"[MIGRATION] Composite indexes created: {created}; skipped: {skipped}")
        return {"created": created, "skipped": skipped}
    finally:
        if should_close:
            db.close()


def downgrade(db=None) -> dict:
    should_close = False
    if db is None:
        from database import SessionLocal
        db = SessionLocal()
        should_close = True
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else db
        for name, _table, _cols in INDEXES:
            bind.execute(text(f"DROP INDEX IF EXISTS {name}"))
        if hasattr(db, "commit"):
            db.commit()
        return {"dropped": [n for n, _t, _c in INDEXES]}
    finally:
        if should_close:
            db.close()
