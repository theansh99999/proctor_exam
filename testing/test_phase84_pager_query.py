"""
testing/test_phase84_pager_query.py
-----------------------------------
Found by reading the pagers rather than the routes: the shared pager macro and
three inline pagers emitted "?page=N&page_size=M" and nothing else. A teacher
who searched a cohort, then clicked page 2, got the whole cohort back, because
the search term was not in the link. The admin audit log and the notification
list had already grown hand-written query strings for this reason; the rest had
not.

`page_url` builds the link from the request's own query string, replacing only
the page (and page size when given), and the pagers now use it. The macro also
takes the parameter names, because the teacher dashboard pages two lists with
`exams_page` / `exams_page_size`.
"""
import os
os.environ["TESTING"] = "1"

import unittest

from fastapi.testclient import TestClient
from jinja2 import pass_context

import auth, main, models
from core.templates import page_url
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class _FakeUrl:
    def __init__(self, path):
        self.path = path


class _FakeRequest:
    def __init__(self, path, query):
        self.url = _FakeUrl(path)
        self.query_params = query


class PageUrlTests(unittest.TestCase):
    def _call(self, request, *args, **kwargs):
        # page_url is a Jinja context function: it takes the render context first.
        return page_url({"request": request} if request is not None else {}, *args, **kwargs)

    def test_it_keeps_the_other_query_parameters(self):
        from starlette.datastructures import QueryParams
        request = _FakeRequest("/teacher/exam/1/submissions", QueryParams("q=anita&status=passed&page=3"))
        link = self._call(request, 4, "page", 10)
        self.assertIn("q=anita", link)
        self.assertIn("status=passed", link)
        self.assertIn("page=4", link)
        self.assertNotIn("page=3", link)
        self.assertIn("page_size=10", link)

    def test_it_replaces_a_custom_page_parameter(self):
        from starlette.datastructures import QueryParams
        request = _FakeRequest("/teacher/dashboard", QueryParams("exams_page=1&exams_page_size=9"))
        link = self._call(request, 2, "exams_page", 9, "exams_page_size")
        self.assertIn("exams_page=2", link)
        self.assertIn("exams_page_size=9", link)

    def test_it_works_without_a_request(self):
        self.assertEqual(self._call(None, 2, "page", 10), "?page=2&page_size=10")


class PagerLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        cleanup_test_db()

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Pager Org", slug="pager-org")
        self.db.add(org)
        self.db.commit()
        teacher = models.User(email="pager-teacher@example.com", name="T", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(teacher)
        self.db.commit()
        group = models.Group(name="Pager Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group)
        self.db.commit()
        for i in range(3):
            self.db.add(models.GroupMember(group_id=group.id, student_email=f"m{i}@example.com"))
        self.db.commit()
        self.group_id = group.id
        self.client.cookies.clear()
        self.client.cookies.set("access_token",
                                f"Bearer {auth.create_access_token({'sub': teacher.email})}")

    def tearDown(self):
        self.client.cookies.clear()
        self.db.close()
        cleanup_test_db()

    def test_the_group_pager_keeps_the_page_size_and_extra_parameters(self):
        response = self.client.get(f"/teacher/group/{self.group_id}?page=1&page_size=1&keep=me")
        self.assertEqual(response.status_code, 200)
        self.assertIn("page=2", response.text)
        self.assertIn("page_size=1", response.text)
        self.assertIn("keep=me", response.text, "the pager dropped a query parameter")
        self.assertNotIn('href="?page=2&page_size=1"', response.text)


if __name__ == "__main__":
    unittest.main()
