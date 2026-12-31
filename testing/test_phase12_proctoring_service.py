"""
testing/test_phase12_proctoring_service.py
------------------------------------------
Automated tests for the proctoring service boundary:

1. Event bus: fan-out to every local subscriber, and one failing subscriber
   cannot break the others or the publish call.
2. Hub: a published live event reaches the local socket registry, so the
   existing teacher monitor keeps receiving alerts through the bus.
3. Store: sessions upsert by (exam, student, attempt); events are idempotent by
   legacy flag id; the live snapshot reports candidates and violation counts.
4. Contract endpoints: health, ingest as a candidate, live snapshot as an
   examiner, and cross-organization isolation.
5. Client selection: embedded by default, remote when PROCTORING_MODE=remote.
"""
import os
os.environ["TESTING"] = "1"

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import models, auth, database
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from services.proctoring import config as proctoring_config
from services.proctoring.bus import InMemoryEventBus, get_bus, reset_bus
from services.proctoring import store
from services.proctoring.hub import get_hub, publish_live_event, reset_hub
from services.proctoring.client import (
    EmbeddedProctoringClient,
    RemoteProctoringClient,
    get_proctoring_client,
    reset_proctoring_client,
)
from time_utils import utc_now, to_utc


class TestProctoringBus(unittest.TestCase):
    def setUp(self):
        asyncio.run(reset_bus())

    def tearDown(self):
        asyncio.run(reset_bus())

    def test_in_memory_bus_fans_out_to_every_subscriber(self):
        async def scenario():
            bus = InMemoryEventBus()
            seen_a, seen_b = [], []

            async def handler_a(message):
                seen_a.append(message)

            async def handler_b(message):
                seen_b.append(message)

            bus.subscribe(handler_a)
            bus.subscribe(handler_b)
            await bus.publish({"kind": "live_event", "teacher_id": 1, "payload": {"type": "cheat_alert"}})
            return seen_a, seen_b

        seen_a, seen_b = asyncio.run(scenario())
        self.assertEqual(len(seen_a), 1)
        self.assertEqual(len(seen_b), 1)
        self.assertEqual(seen_a[0]["payload"]["type"], "cheat_alert")

    def test_failing_subscriber_does_not_break_publish(self):
        async def scenario():
            bus = InMemoryEventBus()
            seen = []

            async def broken(message):
                raise RuntimeError("subscriber down")

            async def healthy(message):
                seen.append(message)

            bus.subscribe(broken)
            bus.subscribe(healthy)
            await bus.publish({"kind": "live_event"})
            return seen

        self.assertEqual(len(asyncio.run(scenario())), 1)

    def test_bus_backend_is_in_memory_during_tests(self):
        self.assertEqual(proctoring_config.bus_backend(), proctoring_config.BUS_MEMORY)
        self.assertEqual(get_bus().backend, proctoring_config.BUS_MEMORY)


class TestProctoringHub(unittest.TestCase):
    def setUp(self):
        asyncio.run(reset_bus())
        reset_hub()

    def tearDown(self):
        asyncio.run(reset_bus())
        reset_hub()

    def test_published_event_reaches_the_local_socket_registry(self):
        with patch("ws_manager.manager.send_personal_message", new_callable=AsyncMock) as mock_send:
            asyncio.run(publish_live_event({"type": "cheat_alert", "exam_id": 7}, teacher_id=42))
        mock_send.assert_called_once()
        payload, teacher_id = mock_send.call_args[0]
        self.assertEqual(teacher_id, 42)
        self.assertEqual(payload["type"], "cheat_alert")

    def test_hub_is_idempotent(self):
        hub_first = get_hub()
        hub_second = get_hub()
        self.assertIs(hub_first, hub_second)


class TestProctoringStore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_test_db()

    @classmethod
    def tearDownClass(cls):
        cleanup_test_db()

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_session_upsert_is_keyed_by_attempt(self):
        first = store.upsert_session(self.db, exam_id=1, student_id=2, attempt_number=1, status="in_progress")
        again = store.upsert_session(self.db, exam_id=1, student_id=2, attempt_number=1, integrity_score=88.0)
        second_attempt = store.upsert_session(self.db, exam_id=1, student_id=2, attempt_number=2)
        self.assertEqual(first.id, again.id)
        self.assertNotEqual(first.id, second_attempt.id)
        self.assertEqual(again.integrity_score, 88.0)

    def test_event_is_idempotent_by_legacy_flag_id(self):
        session_row = store.upsert_session(self.db, exam_id=1, student_id=2)
        kwargs = dict(
            exam_id=1,
            student_id=2,
            event_type="tab_switch",
            severity="medium",
            proctoring_session_id=session_row.id,
            legacy_flag_id=9001,
        )
        first = store.record_event(self.db, **kwargs)
        second = store.record_event(self.db, **kwargs)
        self.assertEqual(first.id, second.id)
        self.assertEqual(
            self.db.query(models.ExamSession).filter_by(id=session_row.exam_session_id).count(), 0
        )
        refreshed = self.db.query(store.ProctoringSession).filter_by(id=session_row.id).first()
        self.assertEqual(refreshed.event_count, 1)

    def test_live_snapshot_reports_candidates_and_violations(self):
        session_row = store.upsert_session(self.db, exam_id=5, student_id=9, status="in_progress")
        store.record_event(
            self.db,
            exam_id=5,
            student_id=9,
            event_type="multiple_faces",
            severity="high",
            proctoring_session_id=session_row.id,
        )
        snapshot = store.live_snapshot(self.db, 5)
        self.assertEqual(snapshot["total_candidates"], 1)
        self.assertEqual(snapshot["total_violations"], 1)
        self.assertEqual(snapshot["active_candidates"][0]["student_id"], 9)
        self.assertEqual(snapshot["recent_events"][0]["event_type"], "multiple_faces")


class TestProctoringServiceContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self._seed()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _seed(self):
        self.org = models.Organization(name="Service Org", slug="service-org")
        self.other_org = models.Organization(name="Other Org", slug="other-org")
        self.db.add_all([self.org, self.other_org])
        self.db.commit()

        self.examiner = models.User(
            email="svc-examiner@example.com", name="Service Examiner",
            password_hash=auth.get_password_hash("Pass123!"), role="examiner", organization_id=self.org.id,
        )
        self.outsider = models.User(
            email="svc-outsider@example.com", name="Other Examiner",
            password_hash=auth.get_password_hash("Pass123!"), role="examiner", organization_id=self.other_org.id,
        )
        self.candidate = models.User(
            email="svc-candidate@example.com", name="Service Candidate",
            password_hash=auth.get_password_hash("Pass123!"), role="candidate", organization_id=self.org.id,
        )
        self.db.add_all([self.examiner, self.outsider, self.candidate])
        self.db.commit()

        self.group = models.Group(name="Service Cohort", teacher_id=self.examiner.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.db.add(models.GroupMember(
            group_id=self.group.id, student_email=self.candidate.email, student_id=self.candidate.id
        ))
        self.db.commit()

        now = utc_now()
        self.exam = models.Exam(
            title="Service Boundary Exam", group_id=self.group.id, creator_id=self.examiner.id,
            organization_id=self.org.id, start_time=now, end_time=now.replace(year=now.year + 1),
            passing_marks=0.0, default_marks=1.0,
        )
        self.db.add(self.exam)
        self.db.commit()

        self.session = models.ExamSession(
            exam_id=self.exam.id, student_id=self.candidate.id, attempt_number=1,
            status="in_progress", started_at=now, overall_deadline=now.replace(year=now.year + 1),
        )
        self.db.add(self.session)
        self.db.commit()

        self.examiner_token = auth.create_access_token({"sub": self.examiner.email})
        self.outsider_token = auth.create_access_token({"sub": self.outsider.email})
        self.candidate_token = auth.create_access_token({"sub": self.candidate.email})

    def test_health_reports_bus_state(self):
        response = self.client.get("/proctoring/health")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["service"], "proctoring")
        self.assertIn(body["bus"]["backend"], ("memory", "redis"))

    def test_candidate_ingest_creates_a_service_owned_event(self):
        response = self.client.post(
            "/proctoring/events",
            json={"exam_id": self.exam.id, "event_type": "tab_switch", "description": "Tab switched."},
            headers={"Authorization": f"Bearer {self.candidate_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "logged")

        events = self.db.query(store.ProctoringEvent).filter_by(exam_id=self.exam.id).all()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "tab_switch")
        self.assertIsNotNone(events[0].legacy_flag_id)

    def test_examiner_reads_the_live_snapshot(self):
        response = self.client.get(
            f"/proctoring/live/{self.exam.id}",
            headers={"Authorization": f"Bearer {self.examiner_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["source"], "proctoring_service")
        self.assertEqual(body["total_candidates"], 1)
        self.assertEqual(body["active_candidates"][0]["student_id"], self.candidate.id)

    def test_other_organization_examiner_is_blocked(self):
        response = self.client.get(
            f"/proctoring/live/{self.exam.id}",
            headers={"Authorization": f"Bearer {self.outsider_token}"},
        )
        self.assertEqual(response.status_code, 403)

    def test_candidate_cannot_read_the_live_snapshot(self):
        response = self.client.get(
            f"/proctoring/live/{self.exam.id}",
            headers={"Authorization": f"Bearer {self.candidate_token}"},
        )
        self.assertEqual(response.status_code, 403)


class TestProctoringClientSelection(unittest.TestCase):
    def setUp(self):
        reset_proctoring_client()
        self._env = {key: os.environ.get(key) for key in ("PROCTORING_MODE", "PROCTORING_BASE_URL")}

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        reset_proctoring_client()

    def test_embedded_is_the_default(self):
        os.environ.pop("PROCTORING_MODE", None)
        self.assertIsInstance(get_proctoring_client(), EmbeddedProctoringClient)

    def test_remote_mode_selects_the_http_client(self):
        os.environ["PROCTORING_MODE"] = "remote"
        os.environ["PROCTORING_BASE_URL"] = "https://proctoring.example.com"
        client = get_proctoring_client()
        self.assertIsInstance(client, RemoteProctoringClient)
        self.assertEqual(client.base_url, "https://proctoring.example.com")

    def test_remote_client_forwards_the_caller_token(self):
        client = RemoteProctoringClient(base_url="https://proctoring.example.com")
        captured = {}

        class FakeResponse:
            status_code = 200

            @staticmethod
            def json():
                return {"status": "logged"}

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def request(self, method, url, headers=None, json=None):
                captured.update({"method": method, "url": url, "headers": headers, "json": json})
                return FakeResponse()

        with patch("services.proctoring.client.httpx.AsyncClient", FakeAsyncClient):
            result = asyncio.run(
                client.ingest_event(payload={"exam_id": 3, "event_type": "tab_switch"}, token="abc123")
            )
        self.assertEqual(result["status"], "logged")
        self.assertEqual(captured["url"], "https://proctoring.example.com/events")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer abc123")
        self.assertEqual(captured["json"]["exam_id"], 3)


if __name__ == "__main__":
    unittest.main()
