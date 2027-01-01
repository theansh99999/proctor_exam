"""
migrations/migrate_phase17_fanout_lifecycle.py
----------------------------------------------
Phase 17: the fan-out table carries assessment lifecycle notifications too.

Publishing, rescheduling or cancelling an assessment notifies the assigned
candidates. That used to happen inside the teacher's request, which blocked on
10,000 emails; it is a job now, so the job row has to say which event it is and
what the event's parameters were:

- event_type: assessment_published, assessment_scheduled, ...
- payload: the event's own JSON parameters (a start or end time)

Additive and idempotent: existing rows keep NULL in both columns and are read as
result releases, exactly as before.
"""
import sys
import os

from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from database import SessionLocal

TABLE = "notification_fanout_jobs"
COLUMNS = (
    ("event_type", "ALTER TABLE notification_fanout_jobs ADD COLUMN event_type VARCHAR(50)"),
    ("payload", "ALTER TABLE notification_fanout_jobs ADD COLUMN payload TEXT"),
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
        if TABLE not in set(inspect(bind).get_table_names()):
            return {"status": "skipped", "reason": f"{TABLE} not present", "columns_added": []}
        existing = {c["name"] for c in inspect(bind).get_columns(TABLE)}
        added = []
        with bind.begin() as conn:
            for name, statement in COLUMNS:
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
