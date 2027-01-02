"""
testing/test_phase80_api_contract.py
------------------------------------
The audit's API-design finding: three parallel contracts, wrong status codes,
and a redirect where an error belongs.

1. **303 instead of 401.** `require_auth` raised `HTTPException(303, Location:
   /login)`, so an unauthenticated JSON client got a redirect with no body and
   followed it onto an HTML login page. Pages keep the 303; JSON gets a 401.
2. **Create answered 200.** `POST /teacher/api/create_exam` returned
   `{"status": "success"}` with no way to learn the new exam's URL. It now
   answers 201 with a Location header, and a queued bulk import answers 202
   with the poll URL.
3. **The unversioned `/api/...` handlers were invisible in the contract.**
   They still work for this release, but they carry Deprecation and Link
   headers pointing at `/api/v1/...`, and the published schema lists `/api/v1`
   only.
4. **Page sizes were unbounded.** A page route took `page_size` straight from
   the query string, so `?page_size=100000` asked for the whole table.
"""
import os
os.environ["TESTING"] = "1"

import re
import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import auth, main, models
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


def _exam_payload(group_id, title="Contract Exam"):
    now = utc_now()
    return {
        "title": title, "group_id": group_id, "duration_minutes": 30,
        "passing_marks": 1, "default_marks": 1, "timer_type": "overall",
        "start_time": (now + timedelta(minutes=1)).isoformat(),
        "end_time": (now + timedelta(minutes=31)).isoformat(),
        "questions": [{"text": "Q", "marks": 1,
                       "options": [{"text": "A", "is_correct": True},
                                   {"text": "B", "is_correct": False}]}],
    }


class _Seeded(unittest.TestCase):
    """One teacher, one group, signed in the way a browser is."""

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(main.app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Contract Org", slug="contract-org")
        self.db.add(self.org)
        self.db.commit()
        self.teacher = models.User(
            email="contract-teacher@example.com", name="Teacher", role="teacher",
            organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"),
        )
        self.db.add(self.teacher)
        self.db.commit()
        self.group = models.Group(name="Contract Group", teacher_id=self.teacher.id,
                                  organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.client.cookies.clear()
        token = auth.create_access_token({"sub": self.teacher.email})
        self.client.cookies.set("access_token", f"Bearer {token}")

    def tearDown(self):
        self.client.cookies.clear()
        self.db.close()
        cleanup_test_db()

    def _csrf(self):
        page = self.client.get("/teacher/dashboard")
        match = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
        self.assertIsNotNone(match, "the page must carry a csrf meta tag")
        return match.group(1)


class UnauthenticatedStatusTests(unittest.TestCase):
    """The status code is the contract: a redirect is not an error."""

    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        cleanup_test_db()

    def test_a_json_caller_gets_401_with_a_body(self):
        response = self.client.get("/api/v1/notifications")
        self.assertEqual(response.status_code, 401)
        self.assertIn("application/json", response.headers.get("content-type", ""))
        self.assertIn("detail", response.json())

    def test_a_legacy_api_caller_gets_401_too(self):
        response = self.client.get("/teacher/api/exam/1/release_status")
        self.assertEqual(response.status_code, 401)

    def test_an_api_post_gets_401(self):
        response = self.client.post("/teacher/api/create_exam", json={})
        self.assertEqual(response.status_code, 401)

    def test_a_browser_page_still_redirects_to_login(self):
        response = self.client.get("/teacher/dashboard", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers.get("location"), "/login")


class DeprecationHeaderTests(_Seeded):
    def test_a_legacy_path_advertises_its_successor(self):
        response = self.client.get("/teacher/api/exam/1/release_status")
        self.assertEqual(response.headers.get("deprecation"), "true")
        self.assertIn("/api/v1/", response.headers.get("link", ""))
        self.assertIn("successor-version", response.headers.get("link", ""))

    def test_a_versioned_path_is_not_deprecated(self):
        response = self.client.get("/api/v1/notifications")
        self.assertNotIn("deprecation", response.headers)

    def test_a_page_is_not_deprecated(self):
        response = self.client.get("/teacher/dashboard")
        self.assertNotIn("deprecation", response.headers)


class PublishedSchemaTests(unittest.TestCase):
    def test_the_published_schema_lists_the_versioned_surface_only(self):
        app = main.app
        app.openapi_schema = None
        schema = app.openapi()
        paths = list(schema.get("paths", {}))
        self.assertTrue(paths, "the schema must list something")
        stray = [p for p in paths if not p.startswith("/api/v1/")]
        self.assertEqual(stray, [], f"non-versioned paths in the published schema: {stray[:5]}")


class StatusCodeTests(_Seeded):
    def test_create_answers_201_with_a_location(self):
        response = self.client.post(
            "/teacher/api/create_exam", json=_exam_payload(self.group.id),
            headers={"X-CSRF-Token": self._csrf()},
        )
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["status"], "success")
        self.assertTrue(body.get("exam_id"))
        self.assertIn(str(body["exam_id"]), response.headers.get("location", ""))

    def test_a_queued_import_answers_202(self):
        from modules.groups import bulk_import as bulk
        rows = ["email,name"] + [f"s{i}@example.com,S{i}" for i in range(bulk.INLINE_ROW_LIMIT + 1)]
        response = self.client.post(
            f"/teacher/api/group/{self.group.id}/bulk_import",
            data={"csv_text": "\n".join(rows)},
            headers={"X-CSRF-Token": self._csrf()},
        )
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        self.assertEqual(body["status"], "queued")
        self.assertIn("Location", response.headers)


class PageSizeCapTests(_Seeded):
    def test_a_huge_page_size_is_refused_on_the_api(self):
        response = self.client.get("/api/v1/notifications?page_size=100000")
        self.assertEqual(response.status_code, 422, response.text)

    def test_a_huge_page_size_is_refused_on_a_page(self):
        # A page route answers a bad value with its own page, not a 200 that
        # asks the database for the whole table.
        response = self.client.get("/teacher/notifications?page_size=100000")
        self.assertEqual(response.status_code, 400, response.text)

    def test_a_normal_page_size_still_works(self):
        response = self.client.get("/teacher/dashboard?page_size=5")
        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
