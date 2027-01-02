"""
testing/test_phase72_runtime_config.py
--------------------------------------
Two configuration problems the audit found, and the guards that now exist:

1. Pool arithmetic. `pool_size=20` and `max_overflow=10` with four workers is
   120 connections from the web tier alone, which a free-tier Postgres refuses.
   The pool is now derived from the database's budget.
2. Per-process state. The app claims horizontal scaling while the rate limiter,
   the proctoring bus and the WebSocket registry live inside one process. A
   production deploy that would lose one of those guarantees now refuses to
   start unless it declares itself single-instance.
"""
import os
os.environ["TESTING"] = "1"

import importlib
import unittest
from unittest import mock

import core.config as config
import core.runtime_checks as runtime_checks
import limiter


class PoolSizingTests(unittest.TestCase):
    def _reload_config(self, env):
        with mock.patch.dict(os.environ, env, clear=False):
            for key in ("DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_MAX_CONNECTIONS", "WEB_CONCURRENCY"):
                os.environ.pop(key, None)
            os.environ.update(env)
            return importlib.reload(config)

    def tearDown(self):
        for key in ("DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_MAX_CONNECTIONS", "WEB_CONCURRENCY"):
            os.environ.pop(key, None)
        importlib.reload(config)

    def test_pool_is_derived_from_the_database_budget(self):
        cfg = self._reload_config({"DB_MAX_CONNECTIONS": "90", "WEB_CONCURRENCY": "4", "DB_MAX_OVERFLOW": "5"})
        # 90 // 4 = 22 per worker, minus overflow 5 and the worker's 2 = 15
        self.assertEqual(cfg.DB_POOL_SIZE, 15)
        self.assertLessEqual(cfg.DB_POOL_SIZE + cfg.DB_MAX_OVERFLOW, 90 // 4)

    def test_default_pool_is_small_enough_for_a_free_tier(self):
        cfg = self._reload_config({})
        self.assertLessEqual(cfg.DB_POOL_SIZE, 5)
        self.assertLessEqual(cfg.DB_MAX_OVERFLOW, 5)

    def test_an_explicit_pool_size_is_honoured(self):
        cfg = self._reload_config({"DB_POOL_SIZE": "12", "DB_MAX_OVERFLOW": "3"})
        self.assertEqual(cfg.DB_POOL_SIZE, 12)
        self.assertEqual(cfg.DB_MAX_OVERFLOW, 3)


class RuntimeGateTests(unittest.TestCase):
    def _facts(self, **overrides):
        base = {
            "environment": "production",
            "is_production": True,
            "workers": 1,
            "redis_reachable": False,
            "cache_enabled": True,
            "rate_limit_storage": "memory://",
            "rate_limit_shared": False,
            "proctoring_bus": "memory",
            "bus_shared": False,
            "single_instance": True,
            "upload_dir": "app_uploads",
        }
        base.update(overrides)
        return base

    def test_single_instance_production_is_allowed(self):
        with mock.patch.object(runtime_checks, "collect_runtime_facts", return_value=self._facts()):
            facts = runtime_checks.validate_runtime()
        self.assertTrue(facts["single_instance"])

    def test_multi_instance_without_shared_limits_or_bus_is_refused(self):
        facts = self._facts(single_instance=False, workers=4)
        with mock.patch.object(runtime_checks, "collect_runtime_facts", return_value=facts):
            with self.assertRaises(runtime_checks.RuntimeConfigurationError) as ctx:
                runtime_checks.validate_runtime()
        message = str(ctx.exception)
        self.assertIn("Rate limiting is per-process", message)
        self.assertIn("proctoring bus", message)
        self.assertIn("WEB_CONCURRENCY=4", message)

    def test_multi_instance_with_shared_state_is_allowed(self):
        facts = self._facts(single_instance=False, rate_limit_storage="redis://localhost:6379/0",
                            rate_limit_shared=True, proctoring_bus="redis", bus_shared=True,
                            redis_reachable=True)
        with mock.patch.object(runtime_checks, "collect_runtime_facts", return_value=facts):
            runtime_checks.validate_runtime()  # does not raise

    def test_development_is_never_blocked(self):
        facts = self._facts(is_production=False, environment="development", single_instance=False, workers=4)
        with mock.patch.object(runtime_checks, "collect_runtime_facts", return_value=facts):
            runtime_checks.validate_runtime()


class LimiterStorageTests(unittest.TestCase):
    def test_the_storage_is_reported(self):
        self.assertIn(limiter.STORAGE_URI, ("", "memory://") , "tests must not need Redis")
        self.assertIsNotNone(limiter.limiter)

    def test_the_limiter_accepts_a_shared_storage_uri(self):
        """A Redis URI is passed through rather than ignored (the old code had no storage_uri at all)."""
        source = open("limiter.py").read()
        self.assertIn("storage_uri=STORAGE_URI or \"memory://\"", source)
        self.assertIn('RATE_LIMIT_STORAGE_URI', source)


if __name__ == "__main__":
    unittest.main()
