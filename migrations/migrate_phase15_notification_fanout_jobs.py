"""
migrations/migrate_phase15_notification_fanout_jobs.py
------------------------------------------------------
Phase 15: result-release notifications are sent by the worker.

Adds notification_fanout_jobs:
- exam_id / teacher_id / organization_id
- status: queued, running, done, failed
- total_candidates / processed_candidates / notified / skipped
- cursor_student_id: the resume point, so an interrupted fan-out continues
  instead of starting the cohort again
- error_message / created_at / updated_at / finished_at

Additive only, fully reversible, PostgreSQL and SQLite.
"""
import sys
import os

from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from database import SessionLocal

TABLE = "notification_fanout_jobs"

CREATE_TABLE_POSTGRES = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id SERIAL PRIMARY KEY,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    teacher_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    organization_id INTEGER REFERENCES organizations(id) ON DELETE SET NULL,
    status VARCHAR(20) DEFAULT 'queued',
    total_candidates INTEGER DEFAULT 0,
    processed_candidates INTEGER DEFAULT 0,
    notified INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    cursor_student_id INTEGER DEFAULT 0,
    error_message TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP WITH TIME ZONE
)
"""

CREATE_TABLE_SQLITE = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    teacher_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    organization_id INTEGER REFERENCES organizations(id) ON DELETE SET NULL,
    status VARCHAR(20) DEFAULT 'queued',
    total_candidates INTEGER DEFAULT 0,
    processed_candidates INTEGER DEFAULT 0,
    notified INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    cursor_student_id INTEGER DEFAULT 0,
    error_message TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    finished_at DATETIME
)
"""

INDEXES = (
    f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_exam_id ON {TABLE} (exam_id)",
    f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_teacher_id ON {TABLE} (teacher_id)",
    f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_status ON {TABLE} (status)",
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
        dialect = bind.dialect.name
        tables = set(inspect(bind).get_table_names())
        if TABLE in tables:
            return {"status": "skipped", "reason": f"{TABLE} already exists", "created": False}
        if "exams" not in tables or "users" not in tables:
            return {"status": "skipped", "reason": "base schema not present yet", "created": False}
        statement = CREATE_TABLE_SQLITE if dialect == "sqlite" else CREATE_TABLE_POSTGRES
        with bind.begin() as conn:
            conn.execute(text(statement))
            for index in INDEXES:
                try:
                    conn.execute(text(index))
                except Exception:
                    pass
        return {"status": "success", "action": "upgrade", "created": True, "dialect": dialect}
    finally:
        if should_close:
            db.close()


def downgrade(db=None) -> dict:
    db, should_close = _session(db)
    try:
        bind = db.get_bind()
        if TABLE not in set(inspect(bind).get_table_names()):
            return {"status": "skipped", "dropped": False}
        with bind.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {TABLE}"))
        return {"status": "success", "action": "downgrade", "dropped": True}
    finally:
        if should_close:
            db.close()
