"""
migrations/migrate_phase19_token_version.py
-------------------------------------------
Phase 19: users.token_version, the revocation counter for issued JWTs.

A token carries the version it was minted with. Raising the column (password
change, role change, "sign out everywhere") invalidates every token minted
before it, without a session table.

Additive and idempotent: one column with a default, and a backfill for rows
that predate the default.
"""
import sys
import os

from sqlalchemy import inspect, text

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

TABLE = "users"
COLUMN = "token_version"


def upgrade(db=None) -> dict:
    should_close = False
    if db is None:
        from database import SessionLocal
        db = SessionLocal()
        should_close = True
    try:
        bind = db.get_bind() if hasattr(db, "get_bind") else db
        result = {"added_column": False, "backfilled": 0}
        if TABLE not in inspect(bind).get_table_names():
            print("[MIGRATION] users table does not exist yet - nothing to do.")
            return result

        cols = {c["name"] for c in inspect(bind).get_columns(TABLE)}
        if COLUMN not in cols:
            print(f"[MIGRATION] Adding {TABLE}.{COLUMN}...")
            bind.execute(text(
                f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} INTEGER NOT NULL DEFAULT 0"
            ))
            result["added_column"] = True

        backfill = bind.execute(text(f"UPDATE {TABLE} SET {COLUMN} = 0 WHERE {COLUMN} IS NULL"))
        result["backfilled"] = backfill.rowcount or 0
        if hasattr(db, "commit"):
            db.commit()
        print(f"[MIGRATION] token_version ready: {result}")
        return result
    finally:
        if should_close:
            db.close()


def downgrade(db=None) -> dict:
    """Keep the column: dropping it would end every live session's revocation
    state, and an unused integer costs nothing."""
    return {"kept_column": COLUMN}
