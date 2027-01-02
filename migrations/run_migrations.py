"""
migrations/run_migrations.py
----------------------------
Centralized, ordered database migration runner for ExamProctor:
- Tracks executed migrations in schema_migrations table
- Applies migrations in strict sequential dependency order
- Runs the whole upgrade under a PostgreSQL advisory lock, so two workers (or
  a worker and a CLI release command) can never apply the same step at once
- Applies each step and its schema_migrations row in ONE transaction: a failed
  step leaves the database unchanged and raises, so the caller can fail the
  boot/deploy loudly instead of serving traffic on a half-migrated schema
- Safety gate: the CLI refuses a production target unless MIGRATION_ALLOW_PRODUCTION
  is explicitly true (the old substring check looked for a database named
  "exam_proctor" and never matched the deployed "neondb")
"""
import sys
import os
import argparse
from contextlib import contextmanager

from sqlalchemy import create_engine, text, inspect
from sqlalchemy.orm import Session

# Add project root to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.config import DATABASE_URL, ENVIRONMENT, IS_PRODUCTION
from time_utils import utc_now

# Migration modules in exact sequential execution order
MIGRATION_STEPS = [
    ("phase_1_foundation", "migrations.migrate_phase1_foundation", "Phase 1: Foundation, Organizations, Multi-purpose Assessments"),
    ("group_members_student_id", "migrations.migrate_group_members", "Group Members: relational student_id column and backfill"),
    ("phase_2_assignments", "migrations.migrate_phase2_assignments", "Phase 2: Candidate and Group Assignments & Scheduling"),
    ("phase_3_question_bank", "migrations.migrate_phase3_question_bank", "Phase 3: Centralized Question Bank & Six Question Types"),
    ("phase_4_candidate_engine", "migrations.migrate_phase4_candidate_engine", "Phase 4: Candidate Examination Flow, Multi-attempt Sessions"),
    ("phase_5_proctoring", "migrations.migrate_phase5_proctoring", "Phase 5: Proctoring Policies, Cheat Flags & Integrity Scoring"),
    ("phase_6_evaluation", "migrations.migrate_phase6_evaluation", "Phase 6: Unified Evaluation, Sections, Results Release"),
    ("phase_8_integrations", "migrations.migrate_phase8_integrations", "Phase 8: External Integrations (ServiceNow, Question Generator)"),
    ("phase_9_notifications", "migrations.migrate_phase9_notifications", "Phase 9: In-App & Email Notifications & Announcements"),
    ("phase_10_admin", "migrations.migrate_phase10_admin", "Phase 10: Platform & Org Administration, Audit Logs"),
    ("phase_11_advanced", "migrations.migrate_phase11_advanced_assessments", "Phase 11: Blueprints, Templates, Adaptive Engine, Attempt Policies"),
    ("phase_12_proctoring_service", "migrations.migrate_phase12_proctoring_service", "Phase 12: Proctoring Service owned tables (sessions, events)"),
    ("phase_13_proctoring_detection", "migrations.migrate_phase13_proctoring_detection", "Phase 13: Configurable look-away threshold and phone detection"),
    ("phase_14_bulk_import_jobs", "migrations.migrate_phase14_bulk_import_jobs", "Phase 14: Bulk student imports run as background jobs"),
    ("phase_15_notification_fanout_jobs", "migrations.migrate_phase15_notification_fanout_jobs", "Phase 15: Result-release notifications sent by the worker"),
    ("phase_16_fanout_kinds", "migrations.migrate_phase16_fanout_kinds", "Phase 16: Fan-out jobs carry announcements too"),
    ("phase_17_fanout_lifecycle", "migrations.migrate_phase17_fanout_lifecycle", "Phase 17: Fan-out jobs carry assessment lifecycle events"),
    ("phase_18_submission_attempts", "migrations.migrate_phase18_submission_attempts", "Phase 18: Submissions record the attempt number (retakes)"),
    ("phase_19_token_version", "migrations.migrate_phase19_token_version", "Phase 19: users.token_version for token revocation"),
    ("phase_20_hot_path_indexes", "migrations.migrate_phase20_hot_path_indexes", "Phase 20: Composite indexes for the hot filters"),
]

# One key for the whole platform. Two processes that both want to migrate
# block on this, so a deploy with four workers applies each step exactly once.
ADVISORY_LOCK_KEY = 0x45585052  # "EXPR"


class MigrationError(RuntimeError):
    """A migration step failed. The transaction was rolled back."""


def _register_inspection():
    """Teach sqlalchemy.inspect() to look through _TxConn.

    Migration modules reflect with inspect(bind); the bind they receive is the
    transaction wrapper, and the inspector they want is the real connection's.
    """
    try:
        from sqlalchemy import inspection as _inspection
        _inspection._registrars[_TxConn] = lambda subject: _inspection.inspect(subject._conn)
    except Exception:  # pragma: no cover - a future SQLAlchemy without the hook
        pass


def _truthy(value, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _is_postgres(engine) -> bool:
    try:
        return engine.dialect.name == "postgresql"
    except Exception:
        return str(engine.url).startswith("postgres")


def production_gate(engine, confirm: bool = False, source: str = "cli") -> None:
    """Refuse a production target unless the operator asked for it explicitly.

    The old check was `"exam_proctor" in str(engine.url)`, which never matched
    the deployed Neon database (`neondb`) and blocked an unrelated staging
    database that happened to be named exam_proctor. The decision is now an
    explicit environment flag, and the boot path is its own consent: a deploy
    that sets MIGRATIONS_ON_STARTUP (the default) means "migrate on boot".
    """
    if source == "boot":
        return
    if confirm:
        return
    if IS_PRODUCTION or (ENVIRONMENT or "").lower() == "production":
        if _truthy(os.getenv("MIGRATION_ALLOW_PRODUCTION"), False):
            return
        print("[ABORT] Target environment is PRODUCTION.")
        print("Set MIGRATION_ALLOW_PRODUCTION=true (or pass --confirm) to migrate it deliberately.")
        sys.exit(1)


@contextmanager
def advisory_lock(engine):
    """Hold a PostgreSQL advisory lock for the duration of the upgrade.

    SQLite has no advisory locks and only one writer, so this is a no-op there.
    The lock is taken on its own connection: it is session-scoped and must
    outlive the per-step transactions.
    """
    if not _is_postgres(engine):
        yield False
        return

    lock_conn = engine.connect()
    try:
        lock_conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": ADVISORY_LOCK_KEY})
        lock_conn.commit()
        yield True
    finally:
        try:
            lock_conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": ADVISORY_LOCK_KEY})
            lock_conn.commit()
        except Exception:
            pass
        lock_conn.close()


class _TxConn:
    """A connection that belongs to a transaction the runner already owns.

    Migration modules were written against a real Engine/Connection and call
    `connect()`, `begin()`, `commit()` and `rollback()` on it. Inside the
    runner those must all mean "use the transaction that is already open":
    opening a second one is what raised "connection has already initialized a
    Transaction()".
    """

    def __init__(self, conn):
        self._conn = conn

    @contextmanager
    def connect(self):
        yield self

    @contextmanager
    def begin(self):
        yield self

    def commit(self):
        return None

    def rollback(self):
        return None

    def close(self):
        return None

    def __getattr__(self, name):
        return getattr(self._conn, name)


class _TxTarget:
    """What a migration step is handed: a session on the step's transaction.

    Migration modules were written against either an Engine (`engine.connect()`)
    or a Session (`db.get_bind()`, `db.query()`). This adapter supports both
    while every statement lands on the single connection the runner opened, so
    the step and its schema_migrations row commit together.
    """

    def __init__(self, conn):
        self._conn = conn
        self._txconn = _TxConn(conn)
        self._session = Session(bind=conn, join_transaction_mode="create_savepoint")

    # Engine-shaped API
    @contextmanager
    def connect(self):
        yield self._txconn

    @contextmanager
    def begin(self):
        yield self._txconn

    # Session-shaped API
    def get_bind(self):
        return self._txconn

    def commit(self):
        self._session.commit()

    def rollback(self):
        self._session.rollback()

    def close(self):
        try:
            self._session.close()
        except Exception:
            pass

    def __getattr__(self, name):
        return getattr(self._session, name)


def ensure_migration_table(conn):
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version VARCHAR(100) PRIMARY KEY,
            description VARCHAR(255) NOT NULL,
            applied_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
        )
    """))
    conn.commit()


def get_applied_migrations(conn):
    ensure_migration_table(conn)
    result = conn.execute(text("SELECT version FROM schema_migrations ORDER BY applied_at ASC"))
    return {row[0] for row in result.fetchall()}


def show_status(engine):
    print("=" * 70)
    print(f"DATABASE MIGRATION STATUS (Target: {engine.url.render_as_string(hide_password=True)})")
    print("=" * 70)
    with engine.connect() as conn:
        applied = get_applied_migrations(conn)

    for version, mod_path, desc in MIGRATION_STEPS:
        status_label = "[APPLIED]" if version in applied else "[PENDING]"
        print(f"{status_label:<12} {version:<26} {desc}")
    print("=" * 70)


def _bootstrap_empty_database(engine):
    """Create the base schema when the database has no tables yet.

    Development and test hosts may build the base schema from the models; a
    production host may not, because a schema created by the ORM has no
    migration history and the steps then replay over a schema they did not
    build. Set MIGRATION_BOOTSTRAP_SCHEMA=true to allow it in production.
    """
    with engine.connect() as conn:
        existing_tables = set(inspect(conn).get_table_names())
    if "users" in existing_tables:
        return False

    if IS_PRODUCTION and not _truthy(os.getenv("MIGRATION_BOOTSTRAP_SCHEMA"), False):
        raise MigrationError(
            "Refusing to create a production schema from the ORM. Run the migration "
            "steps against a database that already has its base schema, or set "
            "MIGRATION_BOOTSTRAP_SCHEMA=true for a deliberate first install."
        )

    print("[BOOTSTRAP] Empty database detected - creating the base schema from models.")
    import models
    models.Base.metadata.create_all(bind=engine)
    return True


def run_upgrade(engine, confirm: bool = False, source: str = "cli"):
    """Apply every pending step. Raises MigrationError on the first failure."""
    production_gate(engine, confirm=confirm, source=source)

    _bootstrap_empty_database(engine)

    with advisory_lock(engine) as locked:
        if locked:
            print("[MIGRATION] Advisory lock acquired (key=%s)." % ADVISORY_LOCK_KEY)

        with engine.connect() as conn:
            applied = get_applied_migrations(conn)

        print(f"[MIGRATION] Starting migration upgrade on: {engine.url.render_as_string(hide_password=True)}")

        applied_now = []
        for version, mod_path, desc in MIGRATION_STEPS:
            if version in applied:
                print(f"[SKIP] {version} is already applied.")
                continue

            print(f"\n[APPLYING] {version}: {desc}...")
            try:
                mod = __import__(mod_path, fromlist=["upgrade"])
                # One transaction for the step AND its version row.
                with engine.begin() as conn:
                    target = _TxTarget(conn)
                    try:
                        res = mod.upgrade(target)
                    finally:
                        target.close()
                    conn.execute(
                        text("INSERT INTO schema_migrations (version, description, applied_at) VALUES (:ver, :desc, :now)"),
                        {"ver": version, "desc": desc, "now": utc_now()},
                    )
            except Exception as e:
                print(f"[FATAL] Error applying migration {version}: {e}")
                raise MigrationError(f"{version}: {e}") from e
            print(f"[SUCCESS] {version} applied successfully. Result: {res}")
            applied_now.append(version)

    return applied_now


def bootstrap_schema(engine):
    """Bring a database up to date at application boot.

    Safe to call on every start and in every environment: the base schema is
    created only when the database is empty, and each migration step is
    additive and recorded in schema_migrations, so an already-migrated
    database is a no-op. This is what makes a deploy pick up new columns and
    tables on a host without shell access.
    """
    return run_upgrade(engine, confirm=True, source="boot")


def ensure_schema(engine):
    """Boot entry point: run migrations once per deploy, or fail the boot.

    MIGRATIONS_ON_STARTUP=false turns the boot step off for hosts that run
    `python -m migrations.run_migrations upgrade` as a release command instead.
    Any failure propagates: the process must not serve traffic on a schema it
    could not bring up to date.
    """
    if not _truthy(os.getenv("MIGRATIONS_ON_STARTUP"), True):
        print("[MIGRATION] MIGRATIONS_ON_STARTUP is off - skipping boot migrations.")
        return []
    return bootstrap_schema(engine)


def run_downgrade(engine, target_version: str, confirm: bool = False):
    production_gate(engine, confirm=confirm, source="cli")

    matching = next((m for m in MIGRATION_STEPS if m[0] == target_version), None)
    if not matching:
        print(f"[ERROR] Unknown migration version '{target_version}'.")
        print("Available versions:", [m[0] for m in MIGRATION_STEPS])
        sys.exit(1)

    version, mod_path, desc = matching
    with engine.connect() as conn:
        applied = get_applied_migrations(conn)
        if version not in applied:
            print(f"[WARN] {version} is not marked as applied in schema_migrations.")

    print(f"\n[REVERSING] {version}: {desc}...")
    try:
        mod = __import__(mod_path, fromlist=["downgrade"])
        with engine.begin() as conn:
            target = _TxTarget(conn)
            try:
                res = mod.downgrade(target)
            finally:
                target.close()
            conn.execute(text("DELETE FROM schema_migrations WHERE version = :ver"), {"ver": version})
        print(f"[SUCCESS] {version} downgraded successfully. Result: {res}")
    except Exception as e:
        print(f"[FATAL] Error downgrading {version}: {e}")
        raise MigrationError(f"downgrade {version}: {e}") from e


def main():
    parser = argparse.ArgumentParser(description="ExamProctor Migration Runner")
    parser.add_argument("action", choices=["status", "upgrade", "downgrade"], help="Action to perform")
    parser.add_argument("--version", help="Specific migration version (for downgrade)")
    parser.add_argument("--database-url", help="Override DATABASE_URL target")
    parser.add_argument("--confirm", action="store_true", help="Explicit confirmation for production operations")
    args = parser.parse_args()

    db_url = args.database_url or DATABASE_URL
    target_engine = create_engine(db_url)

    if args.action == "status":
        show_status(target_engine)
    elif args.action == "upgrade":
        run_upgrade(target_engine, confirm=args.confirm)
    elif args.action == "downgrade":
        if not args.version:
            print("[ERROR] --version is required for downgrade.")
            sys.exit(1)
        run_downgrade(target_engine, target_version=args.version, confirm=args.confirm)


if __name__ == "__main__":
    main()


_register_inspection()
