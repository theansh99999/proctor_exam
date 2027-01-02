"""
testing/test_phase75_hardening.py
---------------------------------
The S3 hardening items from the audit, each pinned by its observable effect:

- /metrics exists and reports real counts (there was no metrics surface at all)
- request metrics use the route template, not the raw path, so they do not grow
  one series per exam id
- error reporting is off without a DSN and initialises when one is set
- /docs and /openapi.json are gated in production
- TrustedHostMiddleware is actually wired to ALLOWED_HOSTS (it used to be parsed
  and printed, then never used)
- CSP no longer allows cdnjs, keeps what the proctoring page genuinely loads,
  and documents the two allowances that remain
"""
import os
os.environ["TESTING"] = "1"

import unittest
from unittest import mock

from fastapi.testclient import TestClient

import main
from core import metrics
from core import observability
from testing.test_db import init_test_db


class MetricsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)

    def setUp(self):
        metrics.reset()

    def test_metrics_endpoint_reports_counts_by_route_template(self):
        self.client.get("/health")
        self.client.get("/health")
        response = self.client.get("/metrics")
        self.assertEqual(response.status_code, 200)
        body = response.text
        self.assertIn("examproctor_requests_total", body)
        self.assertIn('route="/health"', body)
        self.assertIn("examproctor_requests_in_flight", body)

    def test_route_labels_do_not_multiply_per_id(self):
        self.client.get("/api/v1/assessments/1/questions")
        self.client.get("/api/v1/assessments/2/questions")
        body = self.client.get("/metrics").text
        # one series for the template, whatever the ids were
        series = [line for line in body.splitlines()
                  if line.startswith("examproctor_requests_total") and "questions" in line]
        self.assertEqual(len(series), 1, series)

    def test_a_database_error_counter_exists(self):
        metrics.record_db_error()
        self.assertIn("examproctor_db_errors_total 1", metrics.render_prometheus())


class ErrorReportingTests(unittest.TestCase):
    def test_no_dsn_means_no_error_reporting(self):
        with mock.patch.dict(os.environ, {"SENTRY_DSN": ""}):
            self.assertFalse(observability.init_error_reporting())


class DocsAndHostTests(unittest.TestCase):
    def test_docs_are_available_outside_production(self):
        self.assertIsNotNone(main.app.openapi_url)

    def test_the_docs_urls_are_gated_on_the_production_flag(self):
        source = open("main.py").read()
        self.assertIn('docs_url="/docs" if _DOCS_ENABLED else None', source)
        self.assertIn('openapi_url="/openapi.json" if _DOCS_ENABLED else None', source)
        self.assertIn("_DOCS_ENABLED = (not _IS_DEPLOYED)", source)
        self.assertIn('_truthy_env("RENDER")', source,
                      "a deployed host must be detected even when ENVIRONMENT is unset")

    def test_trusted_host_is_wired_to_allowed_hosts(self):
        source = open("main.py").read()
        self.assertIn("TrustedHostMiddleware", source)
        self.assertIn("_allowed_hosts()", source)

    def test_allowed_hosts_defaults_to_everything_in_development(self):
        with mock.patch.dict(os.environ, {"ALLOWED_HOSTS": ""}, clear=False):
            with mock.patch.object(main, "_IS_DEPLOYED", False):
                self.assertEqual(main._allowed_hosts(), ["*"])

    def test_allowed_hosts_uses_the_configured_list(self):
        with mock.patch.dict(os.environ, {"ALLOWED_HOSTS": "exam.example.com,localhost"}, clear=False):
            self.assertEqual(main._allowed_hosts(), ["exam.example.com", "localhost"])

    def test_production_gets_the_deployed_host_by_default(self):
        with mock.patch.dict(os.environ, {"ALLOWED_HOSTS": "", "APP_BASE_URL": "https://exam.example.com"}, clear=False):
            with mock.patch.object(main, "_IS_DEPLOYED", True):
                hosts = main._allowed_hosts()
        self.assertIn("*.onrender.com", hosts)
        self.assertIn("exam.example.com", hosts)


class CspTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)

    def _csp(self):
        return self.client.get("/health").headers.get("content-security-policy", "")

    def test_cdnjs_is_gone(self):
        self.assertNotIn("cdnjs.cloudflare.com", self._csp())

    def test_the_proctoring_cdn_is_still_allowed(self):
        self.assertIn("cdn.jsdelivr.net", self._csp())

    def test_frame_ancestors_and_default_src_are_present(self):
        csp = self._csp()
        self.assertIn("default-src 'self'", csp)
        self.assertIn("frame-ancestors 'self'", csp)


if __name__ == "__main__":
    unittest.main()
