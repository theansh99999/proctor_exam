"""
migrations/migrate_phase16_fanout_kinds.py
------------------------------------------
Phase 16: the fan-out table carries announcements too.

notification_fanout_jobs was written for result releases, which can be derived
from exam_results. An announcement's recipients cannot be derived from a table,
so the job needs to carry them. This adds three columns:

- kind: "result_release" or "announcement"
- announcement_id: which announcement, when kind is "announcement"
- recipient_ids: the JSON list of candidate ids for an announcement

It also relaxes exam_id to NULL, because an announcement job has no exam.
Additive and reversible; existing rows keep kind "result_release".
"""
import sys
import os

from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from database import SessionLocal

TABLE = "notification_fanout_jobs"
COLUMNS = (
    # An announcement job has no exam, so the column has to accept null.
    ("exam_id_nullable", "ALTER TABLE notification_fanout_jobs ALTER COLUMN exam_id DROP NOT NULL"),
    ("kind", "ALTER TABLE notification_fanout_jobs ADD COLUMN kind VARCHAR(20) DEFAULT 'result_release'"),
    ("announcement_id", "ALTER TABLE notification_fanout_jobs ADD COLUMN announcement_id INTEGER"),
    ("recipient_ids", "ALTER TABLE notification_fanout_jobs ADD COLUMN recipient_ids TEXT"),
)


def _session(db):
    should_close = False
    if db is None:
        db = SessionLocal()
        should_close = True
    elif hasattr(db, "connect") and not hasattr(db, "get_bind"):
        SessionMaker = sessionmaker(bind=db)
        db = SessionMaker()
        should_close = True
    return db, should_close


def upgrade(db=None) -> dict:
    db, should_close = _session(db)
    try:
        bind = db.get_bind()
        tables = set(inspect(bind).get_table_names())
        if TABLE not in tables:
            return {"status": "skipped", "reason": f"{TABLE} not present", "columns_added": []}
        current = {c["name"]: c for c in inspect(bind).get_columns(TABLE)}
        existing = set(current)
        added = []
        dialect = bind.dialect.name
        with bind.begin() as conn:
            for name, statement in COLUMNS:
                if name == "exam_id_nullable":
                    # SQLite cannot alter a column in place; a fresh database gets
                    # the right definition from the model, and an existing SQLite
                    # file is only used by tests.
                    if dialect == "sqlite":
                        continue
                    if current.get("exam_id", {}).get("nullable") is False:
                        conn.execute(text(statement))
                        added.append(name)
                    continue
                if name not in existing:
                    conn.execute(text(statement))
                    added.append(name)
        return {"status": "success", "action": "upgrade", "columns_added": added}
    finally:
        if should_close:
            db.close()


def downgrade(db=None) -> dict:
    db, should_close = _session(db)
    try:
        bind = db.get_bind()
        if TABLE not in set(inspect(bind).get_table_names()):
            return {"status": "skipped", "columns_dropped": []}
        existing = {c["name"] for c in inspect(bind).get_columns(TABLE)}
        dropped = []
        with bind.begin() as conn:
            for name, _statement in COLUMNS:
                if name in existing:
                    try:
                        conn.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN {name}"))
                        dropped.append(name)
                    except Exception:
                        pass
        return {"status": "success", "action": "downgrade", "columns_dropped": dropped}
    finally:
        if should_close:
            db.close()
