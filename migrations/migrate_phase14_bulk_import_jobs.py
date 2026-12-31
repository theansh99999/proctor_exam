"""
migrations/migrate_phase14_bulk_import_jobs.py
----------------------------------------------
Phase 14: bulk student imports run as jobs.

Adds the bulk_import_jobs table the background worker reads:

- group_id / teacher_id / organization_id: who asked for what
- status: queued, running, done, failed
- total_rows / processed_rows / imported / already_members / failed: progress
- csv_text: the uploaded file, so the worker can process it after the request
  that received it has gone
- errors / new_credentials: JSON, the per-row reasons and the generated
  passwords (handed to the teacher once)
- credentials_seen_at: set when the passwords have been shown
- error_message / created_at / updated_at / finished_at

Additive only: no existing table is touched. Fully reversible (downgrade drops
the table). Compatible with PostgreSQL and SQLite.
"""
import sys
import os

from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from database import SessionLocal

TABLE = "bulk_import_jobs"

CREATE_TABLE_POSTGRES = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id SERIAL PRIMARY KEY,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    teacher_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    organization_id INTEGER REFERENCES organizations(id) ON DELETE SET NULL,
    status VARCHAR(20) DEFAULT 'queued',
    total_rows INTEGER DEFAULT 0,
    processed_rows INTEGER DEFAULT 0,
    imported INTEGER DEFAULT 0,
    already_members INTEGER DEFAULT 0,
    failed INTEGER DEFAULT 0,
    csv_text TEXT NOT NULL,
    errors TEXT,
    new_credentials TEXT,
    credentials_seen_at TIMESTAMP WITH TIME ZONE,
    error_message TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP WITH TIME ZONE
)
"""

CREATE_TABLE_SQLITE = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    teacher_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    organization_id INTEGER REFERENCES organizations(id) ON DELETE SET NULL,
    status VARCHAR(20) DEFAULT 'queued',
    total_rows INTEGER DEFAULT 0,
    processed_rows INTEGER DEFAULT 0,
    imported INTEGER DEFAULT 0,
    already_members INTEGER DEFAULT 0,
    failed INTEGER DEFAULT 0,
    csv_text TEXT NOT NULL,
    errors TEXT,
    new_credentials TEXT,
    credentials_seen_at DATETIME,
    error_message TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    finished_at DATETIME
)
"""

INDEXES = (
    f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_group_id ON {TABLE} (group_id)",
    f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_teacher_id ON {TABLE} (teacher_id)",
    f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_status ON {TABLE} (status)",
)


def _session(db):
    """Accept a Session, an Engine, or nothing (make our own)."""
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
        if "groups" not in tables or "users" not in tables:
            return {"status": "skipped", "reason": "base schema not present yet", "created": False}

        statement = CREATE_TABLE_SQLITE if dialect == "sqlite" else CREATE_TABLE_POSTGRES
        with bind.begin() as conn:
            conn.execute(text(statement))
            for index in INDEXES:
                try:
                    conn.execute(text(index))
                except Exception:
                    # An index that already exists under another name is fine.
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
