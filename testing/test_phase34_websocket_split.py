"""
testing/test_phase34_websocket_split.py
---------------------------------------
Regression tests for the WebSocket half of the proctoring split.

The gap these cover: the monolith's canonical ingest route
(POST /api/v1/proctoring/events) and its live-status route called the
proctoring service in-process no matter what PROCTORING_MODE said. In remote
mode the deployed service therefore never saw an event, and a teacher connected
straight to its /ws/{teacher_id} route received nothing at all. The service also
had no lifespan, so its own process never subscribed to the bus or started it.

Covered here:
1. Both routes go through the proctoring client, forwarding the caller's token.
2. The remote client's async live-status call hits GET /live/{id} with the token.
3. The service app's lifespan attaches the hub to a running bus.
4. The Redis bus publishes with an origin id and ignores its own echo, so a
   two-replica deployment delivers exactly one copy to each socket.
"""
import os
os.environ["TESTING"] = "1"

import asyncio
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from services.proctoring.bus import InMemoryEventBus, RedisEventBus, get_bus, reset_bus
from services.proctoring.client import ProctoringClient, reset_proctoring_client
from services.proctoring.hub import reset_hub, service_ws_url
from time_utils import utc_now


class _RecordingClient(ProctoringClient):
    """Stands in for whichever client the mode would build, and records calls."""

    mode = "recording"

    def __init__(self):
        self.ingest_calls = []
        self.live_calls = []

    async def ingest_event(self, *, payload, db=None, candidate=None, token=None):
        self.ingest_calls.append({"payload": payload, "candidate": candidate, "token": token})
        return {"status": "logged", "flag_id": 1}

    def live_status(self, *, exam_id, db=None, viewer=None, token=None, page=1, page_size=100):
        raise AssertionError("live_status (sync) should not be used by an async route")

    async def live_status_async(self, *, exam_id, db=None, viewer=None, token=None, page=1, page_size=100):
        self.live_calls.append({"exam_id": exam_id, "viewer": viewer, "token": token,
                                "page": page, "page_size": page_size})
        return {"exam_id": exam_id, "source": "proctoring_service", "active_candidates": []}


class _SeededCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="WS Split Org", slug="ws-split-org")
        self.db.add(self.org)
        self.db.commit()
        self.examiner = models.User(
            email="ws-split-examiner@example.com", name="WS Split Examiner",
            password_hash=auth.get_password_hash("Pass123!"), role="examiner", organization_id=self.org.id,
        )
        self.candidate = models.User(
            email="ws-split-candidate@example.com", name="WS Split Candidate",
            password_hash=auth.get_password_hash("Pass123!"), role="candidate", organization_id=self.org.id,
        )
        self.db.add_all([self.examiner, self.candidate])
        self.db.commit()
        self.group = models.Group(name="WS Split Cohort", teacher_id=self.examiner.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.db.add(models.GroupMember(
            group_id=self.group.id, student_email=self.candidate.email, student_id=self.candidate.id
        ))
        self.db.commit()
        now = utc_now()
        self.exam = models.Exam(
            title="WS Split Exam", group_id=self.group.id, creator_id=self.examiner.id,
            organization_id=self.org.id, start_time=now, end_time=now.replace(year=now.year + 1),
            passing_marks=0.0, default_marks=1.0,
        )
        self.db.add(self.exam)
        self.db.commit()
        self.db.add(models.ExamSession(
            exam_id=self.exam.id, student_id=self.candidate.id, attempt_number=1,
            status="in_progress", started_at=now, overall_deadline=now.replace(year=now.year + 1),
        ))
        self.db.commit()
        self.examiner_token = auth.create_access_token({"sub": self.examiner.email})
        self.candidate_token = auth.create_access_token({"sub": self.candidate.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()
        reset_proctoring_client()


class TestMonolithRoutesUseTheServiceClient(_SeededCase):
    def test_ingest_forwards_through_the_client_with_the_caller_token(self):
        recorder = _RecordingClient()
        with patch("services.proctoring.client.get_proctoring_client", return_value=recorder):
            response = self.client.post(
                "/api/v1/proctoring/events",
                json={"exam_id": self.exam.id, "event_type": "tab_switch", "description": "Tab switched."},
                headers={"Authorization": f"Bearer {self.candidate_token}"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "logged")
        self.assertEqual(len(recorder.ingest_calls), 1)
        call = recorder.ingest_calls[0]
        self.assertEqual(call["payload"]["exam_id"], self.exam.id)
        self.assertEqual(call["payload"]["event_type"], "tab_switch")
        # The caller's own bearer token must travel with the forwarded call, so a
        # remote service authenticates the real student rather than the monolith.
        self.assertEqual(call["token"], self.candidate_token)

    def test_live_status_forwards_through_the_client_with_the_caller_token(self):
        recorder = _RecordingClient()
        with patch("services.proctoring.client.get_proctoring_client", return_value=recorder):
            response = self.client.get(
                f"/api/v1/proctoring/assessments/{self.exam.id}/live-status",
                headers={"Authorization": f"Bearer {self.examiner_token}"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["source"], "proctoring_service")
        self.assertEqual(len(recorder.live_calls), 1)
        self.assertEqual(recorder.live_calls[0]["exam_id"], self.exam.id)
        self.assertEqual(recorder.live_calls[0]["token"], self.examiner_token)


    def test_embedded_live_payload_keeps_the_monolith_shape(self):
        # The route now answers through the service snapshot; it must still carry
        # the keys the monolith payload had (student_name, session_id, policy).
        response = self.client.get(
            f"/api/v1/proctoring/assessments/{self.exam.id}/live-status",
            headers={"Authorization": f"Bearer {self.examiner_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["source"], "proctoring_service")
        candidate = body["active_candidates"][0]
        self.assertEqual(candidate["student_name"], self.candidate.name)
        self.assertEqual(candidate["student_email"], self.candidate.email)
        self.assertIn("session_id", candidate)
        self.assertIsNotNone(body["policy"])
        self.assertIn("webcam_required", body["policy"])


class TestSocketAcknowledgesSubscription(_SeededCase):
    """The socket says when it is registered, so a page knows the window is over."""

    def setUp(self):
        super().setUp()
        self._mode = os.environ.get("PROCTORING_MODE")
        os.environ["PROCTORING_MODE"] = "embedded"

    def tearDown(self):
        if self._mode is None:
            os.environ.pop("PROCTORING_MODE", None)
        else:
            os.environ["PROCTORING_MODE"] = self._mode
        super().tearDown()

    def test_first_frame_is_the_subscribed_ack(self):
        with self.client.websocket_connect(
            f"/ws/teacher/{self.examiner.id}?token={self.examiner_token}"
        ) as ws:
            frame = ws.receive_json()
        self.assertEqual(frame["type"], "subscribed")
        self.assertEqual(frame["teacher_id"], self.examiner.id)


class TestRemoteClientLiveStatus(unittest.TestCase):
    def setUp(self):
        reset_proctoring_client()

    def tearDown(self):
        reset_proctoring_client()

    def test_async_live_status_requests_the_service_live_route(self):
        from services.proctoring.client import RemoteProctoringClient

        captured = {}

        class FakeResponse:
            status_code = 200

            def json(self):
                return {"exam_id": 7, "source": "proctoring_service"}

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def request(self, method, url, headers=None, json=None):
                captured["method"] = method
                captured["url"] = url
                captured["headers"] = headers or {}
                return FakeResponse()

        with patch("services.proctoring.client.httpx.AsyncClient", FakeAsyncClient):
            result = asyncio.run(
                RemoteProctoringClient(base_url="http://proctor.example").live_status_async(
                    exam_id=7, token="tok-123"
                )
            )
        self.assertEqual(result["source"], "proctoring_service")
        self.assertEqual(captured["method"], "GET")
        self.assertEqual(captured["url"], "http://proctor.example/live/7?page=1&page_size=100")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer tok-123")

    def test_sync_live_status_refuses_a_running_event_loop(self):
        from services.proctoring.client import RemoteProctoringClient

        client = RemoteProctoringClient(base_url="http://proctor.example")

        async def call_it():
            client.live_status(exam_id=1, token="tok")

        with self.assertRaises(RuntimeError) as caught:
            asyncio.run(call_it())
        self.assertIn("live_status_async", str(caught.exception))


class TestMonolithTeacherSocketInRemoteMode(unittest.TestCase):
    """In remote mode the monolith holds no proctoring events: it must relay."""

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("PROCTORING_MODE", "PROCTORING_BASE_URL")}

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_service_ws_url_follows_the_base_url_scheme(self):
        os.environ["PROCTORING_BASE_URL"] = "http://proctor.internal:9000"
        self.assertEqual(service_ws_url(7, "abc"), "ws://proctor.internal:9000/ws/7?token=abc")
        os.environ["PROCTORING_BASE_URL"] = "https://proctor.internal"
        self.assertEqual(service_ws_url(7, "a+b/c"), "wss://proctor.internal/ws/7?token=a%2Bb%2Fc")

    def test_remote_mode_hands_the_teacher_socket_to_the_relay(self):
        os.environ["PROCTORING_MODE"] = "remote"
        calls = []

        async def fake_relay(websocket, teacher_id):
            calls.append(("relay", teacher_id))
            await websocket.accept()
            await websocket.close()

        with patch("routers.websocket_r.relay_teacher_socket", fake_relay):
            with TestClient(app).websocket_connect("/ws/teacher/5") as ws:
                ws.close()
        self.assertEqual(calls, [("relay", 5)])

    def test_embedded_mode_serves_the_socket_in_process(self):
        os.environ["PROCTORING_MODE"] = "embedded"
        calls = []

        async def fake_relay(websocket, teacher_id):
            calls.append(("relay", teacher_id))
            await websocket.accept()
            await websocket.close()

        async def fake_serve(websocket, teacher_id):
            calls.append(("serve", teacher_id))
            await websocket.accept()
            await websocket.close()

        with patch("routers.websocket_r.relay_teacher_socket", fake_relay), \
                patch("routers.websocket_r.serve_teacher_socket", fake_serve):
            with TestClient(app).websocket_connect("/ws/teacher/5") as ws:
                ws.close()
        self.assertEqual(calls, [("serve", 5)])


class TestServiceAppStartsItsBus(unittest.TestCase):
    def setUp(self):
        asyncio.run(reset_bus())
        reset_hub()

    def tearDown(self):
        asyncio.run(reset_bus())
        reset_hub()

    def test_lifespan_attaches_the_hub_to_a_running_bus(self):
        # Without the lifespan this is 0: the hub was never attached, so the
        # service's own /ws/{teacher_id} route had nothing to deliver.
        from services.proctoring.app import create_proctoring_app

        with TestClient(create_proctoring_app()) as client:
            body = client.get("/health").json()
        self.assertEqual(body["bus"]["subscribers"], 1)
        self.assertIn(body["bus"]["backend"], ("memory", "redis"))


class _FakePubSub:
    def __init__(self, messages):
        self._messages = messages

    async def subscribe(self, channel):
        return None

    async def listen(self):
        for message in self._messages:
            yield message
        await asyncio.sleep(0.2)

    async def close(self):
        return None


class _FakeRedis:
    def __init__(self, messages):
        self.pubsub_instance = _FakePubSub(messages)
        self.published = []

    def pubsub(self):
        return self.pubsub_instance

    async def publish(self, channel, payload):
        self.published.append((channel, payload))

    async def aclose(self):
        return None


class TestRedisBusCarriesEventsBetweenReplicas(unittest.TestCase):
    def setUp(self):
        asyncio.run(reset_bus())

    def tearDown(self):
        asyncio.run(reset_bus())

    def test_publish_tags_the_origin_and_skips_its_own_echo(self):
        async def scenario():
            bus = RedisEventBus("redis://localhost:6379/0", "proctoring:events")
            fake = _FakeRedis([
                {"type": "message", "data": '{"kind": "live_event", "teacher_id": 2, "payload": {"type": "cheat_alert"}, "origin": "another-replica"}'},
            ])
            bus._client = fake
            seen = []

            async def handler(message):
                seen.append(message)

            bus.subscribe(handler)
            await bus.start()
            await asyncio.sleep(0.1)
            await bus.publish({"kind": "live_event", "teacher_id": 1, "payload": {"type": "cheat_alert"}})
            await asyncio.sleep(0.3)
            await bus.close()
            return seen, fake.published

        seen, published = asyncio.run(scenario())
        # One local dispatch for its own publish, one for the other replica's message.
        self.assertEqual(len(seen), 2)
        # Order is a race between the local dispatch and the listener; both must
        # arrive, exactly once each.
        self.assertEqual(sorted(m["teacher_id"] for m in seen), [1, 2])
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0][0], "proctoring:events")
        self.assertIn('"origin"', published[0][1])

    def test_own_echo_from_the_broker_is_ignored(self):
        async def scenario():
            bus = RedisEventBus("redis://localhost:6379/0", "proctoring:events")
            own = '{"kind": "live_event", "teacher_id": 9, "payload": {"type": "cheat_alert"}, "origin": "%s"}' % bus.instance_id
            bus._client = _FakeRedis([{"type": "message", "data": own}])
            seen = []

            async def handler(message):
                seen.append(message)

            bus.subscribe(handler)
            await bus.start()
            await asyncio.sleep(0.3)
            await bus.close()
            return seen

        self.assertEqual(asyncio.run(scenario()), [])


if __name__ == "__main__":
    unittest.main()
