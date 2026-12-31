"""
testing/test_phase41_offline_assets.py
--------------------------------------
The interface must not depend on a third-party CDN.

Bootstrap's CSS and JS were loaded from jsDelivr in base.html and in the
maintenance page. With that CDN unreachable - a school firewall, an exam venue
with no route out, an outage - every page renders unstyled and `bootstrap` is
undefined, so every modal, toast and dropdown is dead. The exam page's submit
confirmation is a Bootstrap modal. Both files are now served from the app.
"""
import os
os.environ["TESTING"] = "1"

import pathlib
import unittest

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal

ROOT = pathlib.Path(__file__).resolve().parent.parent
VENDOR = ROOT / "static" / "vendor" / "bootstrap"


class TestOfflineAssets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Asset Org", slug="asset-org")
        self.db.add(org); self.db.commit()
        self.user = models.User(email="asset-teacher@example.com", name="Asset Teacher", role="teacher",
                                organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.user); self.db.commit()
        self.token = auth.create_access_token({"sub": self.user.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_bootstrap_is_vendored(self):
        css = VENDOR / "bootstrap.min.css"
        js = VENDOR / "bootstrap.bundle.min.js"
        self.assertTrue(css.exists(), "static/vendor/bootstrap/bootstrap.min.css is missing")
        self.assertTrue(js.exists(), "static/vendor/bootstrap/bootstrap.bundle.min.js is missing")
        self.assertGreater(css.stat().st_size, 100_000)
        self.assertGreater(js.stat().st_size, 50_000)

    def test_the_app_serves_them(self):
        for name, minimum in (("bootstrap.min.css", 100_000), ("bootstrap.bundle.min.js", 50_000)):
            response = self.client.get(f"/static/vendor/bootstrap/{name}")
            self.assertEqual(response.status_code, 200, name)
            self.assertGreater(len(response.content), minimum, name)

    def test_pages_do_not_load_bootstrap_from_a_cdn(self):
        response = self.client.get("/teacher/dashboard", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200, response.text)
        page = response.text
        self.assertNotIn("cdn.jsdelivr.net/npm/bootstrap", page)
        self.assertIn("/static/vendor/bootstrap/bootstrap.min.css", page)
        self.assertIn("/static/vendor/bootstrap/bootstrap.bundle.min.js", page)

    def test_chartjs_is_vendored_and_local(self):
        chart = ROOT / "static" / "vendor" / "chartjs" / "chart.umd.min.js"
        self.assertTrue(chart.exists(), "static/vendor/chartjs/chart.umd.min.js is missing")
        self.assertGreater(chart.stat().st_size, 100_000)
        served = self.client.get("/static/vendor/chartjs/chart.umd.min.js")
        self.assertEqual(served.status_code, 200)
        response = self.client.get("/teacher/dashboard", headers={"Authorization": f"Bearer {self.token}"})
        page = response.text
        self.assertNotIn("cdn.jsdelivr.net/npm/chart.js", page)
        self.assertIn("/static/vendor/chartjs/chart.umd.min.js", page)

    def test_the_maintenance_page_does_not_either(self):
        template = (ROOT / "templates" / "maintenance.html").read_text()
        self.assertNotIn("cdn.jsdelivr.net/npm/bootstrap", template)
        self.assertIn("/static/vendor/bootstrap/bootstrap.min.css", template)


if __name__ == "__main__":
    unittest.main()
