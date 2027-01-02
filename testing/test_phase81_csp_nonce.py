"""
testing/test_phase81_csp_nonce.py
---------------------------------
The CSP could only run with `script-src 'unsafe-inline'`, because every page
inlines its script blocks - which means the script policy allowed any injected
`<script>` as well.

These tests pin the nonce pass:

* each response carries a fresh nonce in its CSP header, and the header no
  longer offers 'unsafe-inline' to script *elements*;
* every inline script the page emitted carries that same nonce;
* the two proctoring libraries TensorFlow.js and coco-ssd are served from
  /static instead of a CDN.

The remaining gaps are asserted as they are, not glossed over: inline event
handler attributes are still allowed (script-src-attr), and the MediaPipe
vision bundle is still imported from cdn.jsdelivr.net.
"""
import os
os.environ["TESTING"] = "1"

import re
import unittest

from fastapi.testclient import TestClient

import auth, main, models
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


def _csp(response) -> str:
    return response.headers.get("content-security-policy", "")


def _nonce_from_header(response) -> str:
    match = re.search(r"'nonce-([^']+)'", _csp(response))
    return match.group(1) if match else ""


def _inline_script_nonces(html: str):
    """(nonce attribute or None) for every inline <script> in the page."""
    found = []
    for match in re.finditer(r"<script([^>]*)>(.*?)</script>", html, re.S):
        attrs, body = match.group(1), match.group(2)
        if "src=" in attrs:
            continue
        if not body.strip():
            continue
        nonce = re.search(r'nonce="([^"]*)"', attrs)
        found.append(nonce.group(1) if nonce else None)
    return found


class CspNonceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)
        db = TestingSessionLocal()
        org = models.Organization(name="CSP Org", slug="csp-org")
        db.add(org)
        db.commit()
        teacher = models.User(email="csp-teacher@example.com", name="Teacher", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        student = models.User(email="csp-student@example.com", name="Student", role="student",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        db.add_all([teacher, student])
        db.commit()
        cls.teacher_email, cls.student_email = teacher.email, student.email
        db.close()

    @classmethod
    def tearDownClass(cls):
        cleanup_test_db()

    def _signed_in(self, email):
        client = TestClient(main.app)
        token = auth.create_access_token({"sub": email})
        client.cookies.set("access_token", f"Bearer {token}")
        return client

    def test_the_header_carries_a_nonce_and_no_unsafe_inline_scripts(self):
        response = self.client.get("/login")
        csp = _csp(response)
        self.assertIn("script-src 'self' 'nonce-", csp)
        script_src = [d for d in csp.split(";") if d.strip().startswith("script-src ")][0]
        self.assertNotIn("unsafe-inline", script_src)

    def test_each_response_gets_a_new_nonce(self):
        first = _nonce_from_header(self.client.get("/login"))
        second = _nonce_from_header(self.client.get("/login"))
        self.assertTrue(first and second)
        self.assertNotEqual(first, second)

    def test_the_login_page_scripts_carry_that_nonce(self):
        response = self.client.get("/login")
        nonce = _nonce_from_header(response)
        nonces = _inline_script_nonces(response.text)
        self.assertTrue(nonces, "the login page must still have inline scripts")
        self.assertEqual(set(nonces), {nonce}, "every inline script must carry the response nonce")

    def test_a_signed_in_page_scripts_carry_that_nonce(self):
        client = self._signed_in(self.teacher_email)
        response = client.get("/teacher/dashboard")
        self.assertEqual(response.status_code, 200)
        nonce = _nonce_from_header(response)
        nonces = _inline_script_nonces(response.text)
        self.assertTrue(nonces)
        self.assertEqual(set(nonces), {nonce})

    def test_the_exam_page_scripts_carry_that_nonce(self):
        client = self._signed_in(self.student_email)
        response = client.get("/student/dashboard")
        nonce = _nonce_from_header(response)
        nonces = _inline_script_nonces(response.text)
        self.assertTrue(nonces)
        self.assertEqual(set(nonces), {nonce})

    def test_the_remaining_gaps_are_declared(self):
        csp = _csp(self.client.get("/login"))
        # Inline handler attributes are still permitted; the sweep to move them
        # to listeners is recorded as remaining work.
        self.assertIn("script-src-attr 'unsafe-inline'", csp)
        # MediaPipe is still imported from jsdelivr until it is vendored.
        self.assertIn("https://cdn.jsdelivr.net", csp)


class ProctoringLibrariesAreLocalTests(unittest.TestCase):
    def test_the_proctoring_page_loads_tensorflow_from_static(self):
        source = open("templates/student/exam_take.html").read()
        self.assertIn("/static/vendor/tfjs/tf.min.js", source)
        self.assertIn("/static/vendor/tfjs/coco-ssd.min.js", source)
        self.assertNotIn("cdn.jsdelivr.net/npm/@tensorflow/tfjs", source)
        self.assertNotIn("cdn.jsdelivr.net/npm/@tensorflow-models", source)

    def test_the_bundles_are_served(self):
        client = TestClient(main.app)
        for path in ("/static/vendor/tfjs/tf.min.js", "/static/vendor/tfjs/coco-ssd.min.js"):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertGreater(len(response.content), 5000, path)


if __name__ == "__main__":
    unittest.main()
