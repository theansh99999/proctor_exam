"""
testing/test_phase77_csrf_and_limits.py
---------------------------------------
Two holes the audit found in the same area.

**Login CSRF.** The token for an unauthenticated form was signed over
`client_ip:user_agent`. Behind one proxy that string is identical for every
visitor, so a token the attacker minted validated for the victim: login CSRF,
where the victim ends up inside the attacker's account and everything they do
next is harvested. The token is now bound to a random `csrf_seed` cookie the
visitor's browser alone holds (double submit).

**Exam writes had no per-user limit.** One script could post 200 answers a
minute and flag ingest was unlimited. Both now have a per-user budget keyed by
the authenticated user, not by IP.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from unittest import mock

from fastapi.testclient import TestClient

import csrf as csrf_module
import main
from testing.test_db import init_test_db, cleanup_test_db


class CsrfDoubleSubmitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()
        cls.client = TestClient(main.app)

    def test_a_visitor_gets_a_random_seed_cookie(self):
        client = TestClient(main.app)
        response = client.get("/login")
        seed = response.cookies.get("csrf_seed")
        self.assertTrue(seed, "the login page must set a csrf_seed cookie")
        self.assertGreaterEqual(len(seed), 32)

    def test_two_visitors_get_different_seeds(self):
        a = TestClient(main.app).get("/login").cookies.get("csrf_seed")
        b = TestClient(main.app).get("/login").cookies.get("csrf_seed")
        self.assertNotEqual(a, b)

    def test_a_token_from_another_seed_is_refused(self):
        """The attack: the attacker mints a token for their own seed."""
        attacker = TestClient(main.app)
        attacker.get("/login")
        attacker_token = csrf_module.generate_csrf_token(
            type("R", (), {"cookies": {"csrf_seed": attacker.cookies.get("csrf_seed")},
                           "state": type("S", (), {"csrf_seed": attacker.cookies.get("csrf_seed")})(),
                           "client": None, "headers": {}})()
        )

        victim = TestClient(main.app)
        victim.get("/login")
        response = victim.post("/login", data={
            "email": "nobody@example.com", "password": "wrong-password",
            "csrf_token": attacker_token,
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 403,
                         "a token bound to another visitor's seed must not validate")

    def test_the_visitors_own_token_still_works(self):
        client = TestClient(main.app)
        client.get("/login")
        token = self._token_for(client)
        response = client.post("/login", data={
            "email": "nobody@example.com", "password": "wrong-password",
            "csrf_token": token,
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 200,
                         "the form must render its error, not a CSRF rejection")

    def test_ip_and_user_agent_alone_no_longer_identify_a_session(self):
        """Two different clients with the same IP and UA must not share a token."""
        a = TestClient(main.app)
        b = TestClient(main.app)
        a.get("/login")
        b.get("/login")
        token_a = self._token_for(a)
        response = b.post("/login", data={
            "email": "nobody@example.com", "password": "wrong-password",
            "csrf_token": token_a,
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 403)

    @staticmethod
    def _token_for(client):
        """Read the hidden token the login page rendered for this client."""
        html = client.get("/login").text
        marker = 'name="csrf_token" value="'
        start = html.index(marker) + len(marker)
        return html[start:html.index('"', start)]


class ExamWriteLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()

    def test_the_exam_write_routes_carry_a_per_user_limit(self):
        source = open("routers/student_r.py").read()
        self.assertIn('@limiter.limit("2/second", key_func=user_key)', source)
        self.assertIn('@limiter.limit("1/second", key_func=user_key)', source)
        proctoring = open("modules/proctoring/router.py").read()
        self.assertIn('@limiter.limit("2/second", key_func=user_key)', proctoring)

    def test_the_user_key_prefers_the_authenticated_user(self):
        import auth
        from limiter import user_key
        token = auth.create_access_token({"sub": "limit@example.com", "role": "student", "ver": 0})

        class FakeRequest:
            cookies = {"access_token": f"Bearer {token}"}
            headers = {}
            client = type("C", (), {"host": "10.0.0.1"})()
        self.assertEqual(user_key(FakeRequest()), "user:limit@example.com")

    def test_the_user_key_falls_back_to_the_client_address(self):
        from limiter import user_key

        class FakeRequest:
            cookies = {}
            headers = {}
            client = type("C", (), {"host": "10.0.0.9"})()
        self.assertEqual(user_key(FakeRequest()), "10.0.0.9")


if __name__ == "__main__":
    unittest.main()
