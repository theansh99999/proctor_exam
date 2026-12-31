"""
testing/test_phase23_concurrent_submit.py
-----------------------------------------
Two submits arriving together.

A candidate who double-clicks Submit, or a client that retries after a slow
response, sends two submissions at once. The unique constraint on
(exam_id, student_id) lets one through; the other used to hit an IntegrityError
and return 500. It must instead be treated as a repeat submit: one submission,
no server error.
"""
import os
os.environ["TESTING"] = "1"

import unittest

from fastapi.testclient import TestClient

import models, auth, database
from main import app
from time_utils import utc_now
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from datetime import timedelta


class TestConcurrentSubmit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Race Org", slug="race-org")
        self.db.add(self.org)
        self.db.commit()
        self.teacher = models.User(email="race-teacher@example.com", name="Race Teacher", role="teacher",
                                   organization_id=self.org.id,
                                   password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="race-student@example.com", name="Race Student", role="student",
                                   organization_id=self.org.id,
                                   password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.student])
        self.db.commit()
        self.group = models.Group(name="Race Cohort", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_email=self.student.email,
                                        student_id=self.student.id))
        now = utc_now()
        self.exam = models.Exam(title="Race Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, start_time=now - timedelta(minutes=5),
                                end_time=now + timedelta(minutes=55), passing_marks=2.0,
                                default_marks=2.0, duration_minutes=60)
        self.db.add(self.exam)
        self.db.commit()
        self.question = models.Question(exam_id=self.exam.id, text="Q1", marks=2.0)
        self.db.add(self.question)
        self.db.flush()
        self.db.add(models.Option(question_id=self.question.id, text="A", is_correct=True))
        self.db.add(models.ExamSession(exam_id=self.exam.id, student_id=self.student.id, attempt_number=1,
                                        status="in_progress", started_at=now,
                                        overall_deadline=now + timedelta(minutes=55)))
        self.db.commit()
        self.token = auth.create_access_token({"sub": self.student.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_repeat_submit_is_idempotent(self):
        headers = {"Authorization": f"Bearer {self.token}"}
        first = self.client.post(f"/student/submit_exam/{self.exam.id}", data={}, headers=headers,
                                 follow_redirects=False)
        second = self.client.post(f"/student/submit_exam/{self.exam.id}", data={}, headers=headers,
                                  follow_redirects=False)
        self.assertLess(first.status_code, 500)
        self.assertLess(second.status_code, 500)
        self.assertEqual(self.db.query(models.Submission).filter_by(
            exam_id=self.exam.id, student_id=self.student.id).count(), 1)

    def test_evaluating_the_same_attempt_twice_keeps_one_result(self):
        from modules.evaluation.service import EvaluationService
        session_row = self.db.query(models.ExamSession).filter_by(exam_id=self.exam.id).first()
        first = EvaluationService.evaluate_attempt(self.db, session_row)
        second = EvaluationService.evaluate_attempt(self.db, session_row)
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.db.query(models.ExamResult).filter_by(
            exam_session_id=session_row.id).count(), 1)

if __name__ == "__main__":
    unittest.main()
