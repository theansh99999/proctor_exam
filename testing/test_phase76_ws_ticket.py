"""
testing/test_phase76_ws_ticket.py
---------------------------------
A browser cannot put an Authorization header on a WebSocket, so the handshake
used to accept the session token in the query string (`?token=`). That writes a
full-privilege bearer token into Render's access log, the proxy log and browser
history.

The replacement is a ticket: minted over an authenticated HTTP call, valid for
60 seconds, single use, and only good for a socket. These tests pin the whole
lifecycle, plus the fact that the raw token in the URL is refused in production.
"""
import os
os.environ["TESTING"] = "1"

import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import auth, models
import main
from core import ws_ticket
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TicketLifecycleTests(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.user = models.User(
            email=f"ws-{time.time_ns()}@example.com", name="WS", role="teacher",
            password_hash=auth.get_password_hash("Pass123!"), token_version=0, is_active=True,
        )
        self.db.add(self.user); self.db.commit()

    def tearDown(self):
        self.db.query(models.User).filter(models.User.id == self.user.id).delete()
        self.db.commit()
        self.db.close()

    def test_a_ticket_redeems_once(self):
        ticket = ws_ticket.issue_ticket(self.user)
        claims = ws_ticket.redeem_ticket(ticket)
        self.assertIsNotNone(claims)
        self.assertEqual(claims["sub"], self.user.email)
        self.assertEqual(claims["purpose"], "ws")

        self.assertIsNone(ws_ticket.redeem_ticket(ticket), "a ticket must not work twice")

    def test_a_garbage_ticket_is_refused(self):
        self.assertIsNone(ws_ticket.redeem_ticket("not-a-ticket"))
        self.assertIsNone(ws_ticket.redeem_ticket(""))

    def test_an_expired_ticket_is_refused(self):
        with mock.patch.object(ws_ticket, "TICKET_TTL_SECONDS", -1):
            ticket = ws_ticket.issue_ticket(self.user)
        self.assertIsNone(ws_ticket.redeem_ticket(ticket))

    def test_a_session_token_is_not_a_ticket(self):
        token = auth.create_access_token({"sub": self.user.email, "role": self.user.role, "ver": 0})
        self.assertIsNone(ws_ticket.redeem_ticket(token), "only purpose=ws tokens may open a socket")

    def test_the_endpoint_requires_authentication_and_returns_a_ticket(self):
        client = TestClient(main.app)
        self.assertEqual(client.post("/api/ws-ticket").status_code, 401)

        token = auth.create_access_token({"sub": self.user.email, "role": self.user.role, "ver": 0})
        response = client.post("/api/ws-ticket", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn("ticket", body)
        self.assertEqual(body["expires_in"], ws_ticket.TICKET_TTL_SECONDS)
        self.assertIsNotNone(ws_ticket.redeem_ticket(body["ticket"]))


class SocketHandshakeTests(unittest.TestCase):
    def _socket(self, query="", cookies=None):
        class FakeSocket:
            def __init__(self):
                self.query_params = dict(q.split("=", 1) for q in query.split("&") if "=" in q)
                self.cookies = cookies or {}
                self.headers = {}
        return FakeSocket()

    def test_the_raw_token_in_the_url_is_refused_by_default(self):
        from services.proctoring.hub import _ws_claims
        with mock.patch.dict(os.environ, {"WS_ALLOW_QUERY_TOKEN": ""}, clear=False):
            self.assertIsNone(_ws_claims(self._socket("token=abc.def.ghi")))

    def test_the_raw_token_is_accepted_only_when_explicitly_allowed(self):
        from services.proctoring import hub
        token = auth.create_access_token({"sub": "someone@example.com", "role": "teacher", "ver": 0})
        with mock.patch.dict(os.environ, {"WS_ALLOW_QUERY_TOKEN": "true"}, clear=False):
            claims = hub._ws_claims(self._socket(f"token={token}"))
        self.assertEqual(claims["sub"], "someone@example.com")

    def test_a_ticket_opens_the_socket(self):
        from services.proctoring import hub
        user = mock.Mock(email="ticket@example.com", role="teacher", token_version=0)
        ticket = ws_ticket.issue_ticket(user)
        claims = hub._ws_claims(self._socket(f"ticket={ticket}"))
        self.assertEqual(claims["sub"], "ticket@example.com")

    def test_the_service_hop_carries_a_ticket_not_a_token(self):
        from services.proctoring import hub
        user = mock.Mock(email="hop@example.com", role="teacher", token_version=0)
        url = hub.service_ws_url(7, user=user)
        self.assertIn("ticket=", url)
        self.assertNotIn("token=", url)


if __name__ == "__main__":
    unittest.main()
