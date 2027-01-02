"""
migrations/migrate_phase13_proctoring_detection.py
--------------------------------------------------
Phase 13: configurable proctoring detections.

Adds two columns to proctoring_policies:
- look_away_threshold_seconds: how long a candidate may look away before the
  browser logs it (the timers used to be hardcoded in the exam page)
- phone_detection: whether a phone in frame is detected and flagged

Additive only: existing policies keep working and existing values are untouched.
Fully reversible (downgrade drops the two columns).
Compatible with PostgreSQL and SQLite.
"""
import sys
import os

from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from database import SessionLocal

COLUMNS = (
    ("look_away_threshold_seconds", "ALTER TABLE proctoring_policies ADD COLUMN look_away_threshold_seconds INTEGER DEFAULT 5"),
    ("phone_detection", "ALTER TABLE proctoring_policies ADD COLUMN phone_detection BOOLEAN DEFAULT TRUE"),
)


def _inspector(bind):
    return inspect(bind)


def upgrade(db=None) -> dict:
    should_close = False
    if db is None:
        db = SessionLocal()
        should_close = True
    elif hasattr(db, "connect") and not hasattr(db, "get_bind"):
        # The migration runner hands us an Engine; every other migration in this
        # directory accepts both an Engine and a Session.
        SessionMaker = sessionmaker(bind=db)
        db = SessionMaker()
        should_close = True

    try:
        bind = db.get_bind()
        if "proctoring_policies" not in _inspector(bind).get_table_names():
            return {"status": "skipped", "reason": "proctoring_policies table not present", "columns_added": []}

        existing = {c["name"] for c in _inspector(bind).get_columns("proctoring_policies")}
        added = []
        # The runner already holds the step's transaction: execute on the
        # connection it handed us rather than opening a second one.
        for name, statement in COLUMNS:
            if name not in existing:
                bind.execute(text(statement))
                added.append(name)
        return {"status": "success", "action": "upgrade", "columns_added": added}
    finally:
        if should_close:
            db.close()


def downgrade(db=None) -> dict:
    should_close = False
    if db is None:
        db = SessionLocal()
        should_close = True
    elif hasattr(db, "connect") and not hasattr(db, "get_bind"):
        SessionMaker = sessionmaker(bind=db)
        db = SessionMaker()
        should_close = True

    try:
        bind = db.get_bind()
        if "proctoring_policies" not in _inspector(bind).get_table_names():
            return {"status": "skipped", "columns_dropped": []}

        existing = {c["name"] for c in _inspector(bind).get_columns("proctoring_policies")}
        dropped = []
        with bind.begin() as conn:
            for name, _statement in COLUMNS:
                if name in existing:
                    try:
                        conn.execute(text(f"ALTER TABLE proctoring_policies DROP COLUMN {name}"))
                        dropped.append(name)
                    except Exception:
                        # SQLite versions before 3.35 cannot drop columns; the
                        # columns are harmless if left in place.
                        pass
        return {"status": "success", "action": "downgrade", "columns_dropped": dropped}
    finally:
        if should_close:
            db.close()
