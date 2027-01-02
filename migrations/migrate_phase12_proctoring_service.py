"""
migrations/migrate_phase12_proctoring_service.py
------------------------------------------------
Phase 12: tables owned by the proctoring service.

Creates proctoring_sessions and proctoring_events. Additive only: existing
tables (cheat_flags, exam_sessions, proctoring_policies) are untouched, and no
data is deleted or rewritten.

Historical events stay in cheat_flags until the cutover, when they will be
backfilled once into proctoring_events. Until then the service's live view
refreshes candidate sessions from the core candidate engine on each read, so a
new assessment shows every candidate from the first request.

Fully reversible (downgrade drops the two new tables only).
Compatible with PostgreSQL and SQLite.
"""
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import inspect

from services.proctoring.models import ProctoringEvent, ProctoringSession

TABLES = (ProctoringSession.__table__, ProctoringEvent.__table__)


def upgrade(bind=None) -> dict:
    from database import engine as default_engine

    # The runner hands a session/transaction target; DDL and reflection want
    # the underlying connection.
    engine = bind.get_bind() if hasattr(bind, "get_bind") else (bind or default_engine)
    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    created = []
    for table in TABLES:
        if table.name not in existing:
            table.create(bind=engine, checkfirst=True)
            created.append(table.name)
    return {"created": created, "status": "ok"}


def downgrade(bind=None) -> dict:
    from database import engine as default_engine

    # The runner hands a session/transaction target; DDL and reflection want
    # the underlying connection.
    engine = bind.get_bind() if hasattr(bind, "get_bind") else (bind or default_engine)
    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    dropped = []
    for table in reversed(TABLES):
        if table.name in existing:
            table.drop(bind=engine, checkfirst=True)
            dropped.append(table.name)
    return {"dropped": dropped, "status": "ok"}


if __name__ == "__main__":
    print(upgrade())
