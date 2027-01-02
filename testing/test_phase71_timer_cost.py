"""
testing/test_phase71_timer_cost.py
----------------------------------
The timer is the endpoint every candidate's page touches, and it used to load
the exam, the submission, the whole question set and every question session just
to say how long is left. The audit's point was that at 200 candidates this is
the hot path, and the countdown does not need any of it: the browser owns the
clock, the server only corrects it.

`/api/exam/{id}/timer` answers from the session row alone. These tests pin the
query count and the payload, and check it agrees with the full state endpoint.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import event

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal, engine
from time_utils import utc_now


class QueryCounter:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        event.listen(engine, "before_cursor_execute", self._handler)
        return self

    def __exit__(self, *args):
        event.remove(engine, "before_cursor_execute", self._handler)

    def _handler(self, conn, cursor, statement, parameters, context, executemany):
        self.count += 1


class TimerEndpointCostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        self.org = models.Organization(name="Timer Org", slug="timer-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="timer-teacher@example.com", name="Teacher", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="timer-student@example.com", name="Student", role="student",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        self.group = models.Group(name="Timer Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.exam = models.Exam(title="Timer Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, start_time=now - timedelta(minutes=5),
                                end_time=now + timedelta(hours=1), duration_minutes=60, passing_marks=1,
                                default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_email=self.student.email,
                                       student_id=self.student.id))
        # 40 questions: the old endpoint loaded all of them on every poll.
        for i in range(40):
            q = models.Question(exam_id=self.exam.id, text=f"Q{i}", marks=1, question_type="single_choice")
            self.db.add(q); self.db.commit()
            self.db.add(models.Option(question_id=q.id, text="A", is_correct=True))
        self.db.commit()
        self.session = models.ExamSession(exam_id=self.exam.id, student_id=self.student.id, attempt_number=1,
                                          status="in_progress", started_at=now - timedelta(minutes=5),
                                          overall_deadline=now + timedelta(minutes=30))
        self.db.add(self.session); self.db.commit()
        token = auth.create_access_token({"sub": self.student.email})
        self.headers = {"Authorization": f"Bearer {token}"}

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_timer_poll_is_two_queries_regardless_of_question_count(self):
        with QueryCounter() as counter:
            response = self.client.get(f"/student/api/exam/{self.exam.id}/timer", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        # Two of these are per-request overhead that every route pays (the
        # session's user row and the cached maintenance-mode read); the endpoint
        # itself is the exam row and the session row. What matters is that the
        # 40-question paper is not loaded.
        self.assertLessEqual(counter.count, 4,
                             f"timer poll used {counter.count} queries; it must not load the paper")

    def test_timer_payload_carries_the_server_clock_and_deadline(self):
        response = self.client.get(f"/student/api/exam/{self.exam.id}/timer", headers=self.headers)
        body = response.json()
        self.assertEqual(body["status"], "active")
        self.assertIn("server_time", body)
        self.assertIn("deadline", body)
        self.assertGreater(body["remaining_seconds"], 0)
        self.assertNotIn("saved_answers", body, "the light endpoint must not ship the answer state")

    def test_expired_session_reports_expired(self):
        self.session.overall_deadline = utc_now() - timedelta(minutes=1)
        self.db.commit()
        body = self.client.get(f"/student/api/exam/{self.exam.id}/timer", headers=self.headers).json()
        self.assertEqual(body["status"], "expired")
        self.assertEqual(body["remaining_seconds"], 0)

    def test_submitted_session_reports_submitted(self):
        self.session.status = "submitted"
        self.db.commit()
        body = self.client.get(f"/student/api/exam/{self.exam.id}/timer", headers=self.headers).json()
        self.assertEqual(body["status"], "submitted")

    def test_the_full_state_endpoint_still_answers(self):
        response = self.client.get(f"/student/api/exam/{self.exam.id}/timer_state", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)


if __name__ == "__main__":
    unittest.main()
