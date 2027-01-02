"""
modules/background/inprocess.py
-------------------------------
The background worker, inside the web process.

The worker is a separate process (`python worker.py`), and the live deployment
never ran it: there is no worker service on the free plan, so assignment emails,
result-release fan-outs, large bulk imports and the scheduled reminders were all
queued and never processed. The features looked built and did nothing.

`WORKER_IN_PROCESS=true` starts the same worker loop on a daemon thread inside
the web process, so a single-instance deployment drains its own queue. It is
off by default: on a host that runs a real worker, two workers would double-run
the same jobs.

Double-running is prevented the same way the standalone worker prevents it - the
PostgreSQL advisory lock `WORKER_LOCK_KEY`. A lock is held per database session,
so the second holder (another instance, or the standalone worker) fails to take
it and stays idle. Whichever process takes it is the one that runs jobs.

What this does not do: it does not make the queue durable across a process
restart beyond what the job rows already are (they are rows; a killed worker's
`running` job is requeued after STALE_RUNNING_MINUTES). It also does not give a
free instance the ability to run jobs while it is asleep - a sleeping instance
runs nothing, so a job queued at 3 AM is processed when the next request wakes
the service.
"""
from __future__ import annotations

import logging
import os
import threading
import time

logger = logging.getLogger("examproctor.worker.inprocess")

# One key for the job lock, shared with the standalone worker so the two can
# never both run jobs.
from modules.background.worker import WORKER_LOCK_KEY


def _truthy(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def is_enabled() -> bool:
    """WORKER_IN_PROCESS, and never inside the test suite."""
    if os.getenv("TESTING"):
        return False
    return _truthy("WORKER_IN_PROCESS")


class InProcessWorker:
    """One worker loop per process, guarded by the shared advisory lock."""

    def __init__(self, interval_seconds: int = 60):
        self.interval = max(5, int(interval_seconds))
        self._thread = None
        self._stop = threading.Event()
        self._lock_conn = None
        self._started = False

    # ── lock ──────────────────────────────────────────────────────────────────
    def acquire_lock(self) -> bool:
        """Take the job lock, or return False if someone else holds it."""
        from sqlalchemy import text

        from database import engine

        if engine.dialect.name != "postgresql":
            # SQLite (tests, a laptop): one process is the only process.
            return True
        try:
            self._lock_conn = engine.connect()
            got = self._lock_conn.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK_KEY}
            ).scalar()
            self._lock_conn.commit()
            if not got:
                self._lock_conn.close()
                self._lock_conn = None
                return False
            return True
        except Exception as exc:
            logger.warning("[WORKER] Could not take the job lock (%s); not starting in-process.", exc)
            if self._lock_conn is not None:
                try:
                    self._lock_conn.close()
                except Exception:
                    pass
                self._lock_conn = None
            return False

    def release_lock(self) -> None:
        if self._lock_conn is None:
            return
        try:
            from sqlalchemy import text

            self._lock_conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK_KEY})
            self._lock_conn.commit()
        except Exception:
            pass
        finally:
            try:
                self._lock_conn.close()
            except Exception:
                pass
            self._lock_conn = None

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def start(self) -> bool:
        """Start the loop. False when another process holds the lock."""
        if self._started:
            return True
        if not self.acquire_lock():
            logger.info("[WORKER] Job lock is held by another process; this instance will not run jobs.")
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="examproctor-worker", daemon=True)
        self._thread.start()
        self._started = True
        logger.info("[WORKER] In-process worker started (every %ss, single-instance lock held).", self.interval)
        return True

    def stop(self, timeout: float = 10.0) -> None:
        if not self._started:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        self.release_lock()
        self._started = False
        logger.info("[WORKER] In-process worker stopped.")

    def _run(self) -> None:
        from modules.background.worker import BackgroundWorker

        worker = BackgroundWorker(check_interval_seconds=self.interval)
        while not self._stop.is_set():
            try:
                stats = worker.run_cycle()
                if any(stats.values()):
                    logger.info("[WORKER] cycle: %s", stats)
            except Exception:
                # A cycle must never kill the thread: the next one may succeed.
                logger.error("[WORKER] cycle failed", exc_info=True)
            # Sleep in one-second slices so shutdown is prompt.
            for _ in range(self.interval):
                if self._stop.is_set():
                    break
                time.sleep(1)


_worker: InProcessWorker | None = None


def start_in_process_worker() -> InProcessWorker | None:
    """Start the singleton worker if WORKER_IN_PROCESS is on. Idempotent."""
    global _worker
    if not is_enabled():
        return None
    if _worker is not None and _worker._started:
        return _worker
    _worker = InProcessWorker(interval_seconds=int(os.getenv("WORKER_INTERVAL_SECONDS", "60")))
    _worker.start()
    return _worker


def stop_in_process_worker() -> None:
    global _worker
    if _worker is not None:
        _worker.stop()
        _worker = None


def status() -> dict:
    """What the worker is doing, for /health/ready and the admin view."""
    return {
        "enabled": is_enabled(),
        "running": bool(_worker is not None and _worker._started),
        "interval_seconds": _worker.interval if _worker is not None else None,
    }
