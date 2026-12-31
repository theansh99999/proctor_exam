"""
testing/test_phase32_auto_finalization.py
-----------------------------------------
The background worker has to finish attempts that ran out of time, whichever way
they ran out.

1. A session whose own deadline passed is finalized.
2. A session with **no** deadline, on an exam that has ended, is finalized.
   (This was missed: the worker only looked at the deadline, so these attempts
   stayed `in_progress` for ever and the candidate never got a result.)
3. A session whose deadline sits beyond the exam end is finalized once the exam
   ends.
4. A session on an exam that is still open is left alone.
5. Running the worker twice does not produce a second submission or result.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

import models, auth
from modules.background.worker import BackgroundWorker
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class TestAutoFinalization(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Auto Org", slug="auto-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="auto-teacher@example.com", name="Auto Teacher", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="Auto Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.now = utc_now()
        self.worker = BackgroundWorker(check_interval_seconds=1)

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _exam(self, title, start_minutes, end_minutes):
        exam = models.Exam(title=title, group_id=self.group.id, creator_id=self.teacher.id,
                           organization_id=self.org.id,
                           start_time=self.now + timedelta(minutes=start_minutes),
                           end_time=self.now + timedelta(minutes=end_minutes),
                           passing_marks=2, default_marks=2, duration_minutes=60)
        self.db.add(exam); self.db.flush()
        question = models.Question(exam_id=exam.id, text="Q", marks=2)
        self.db.add(question); self.db.flush()
        self.db.add(models.Option(question_id=question.id, text="A", is_correct=True))
        self.db.commit()
        return exam

    def _session(self, exam, tag, deadline_minutes=None):
        student = models.User(email=f"{tag}@auto.test", name=tag, role="student",
                              organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(student); self.db.flush()
        self.db.add(models.GroupMember(group_id=self.group.id, student_email=student.email,
                                       student_id=student.id))
        deadline = None if deadline_minutes is None else self.now + timedelta(minutes=deadline_minutes)
        session = models.ExamSession(exam_id=exam.id, student_id=student.id, attempt_number=1,
                                     status="in_progress", started_at=self.now - timedelta(minutes=100),
                                     overall_deadline=deadline)
        self.db.add(session); self.db.commit()
        return session, student

    def _state(self, session, student):
        self.db.expire_all()
        session = self.db.query(models.ExamSession).filter_by(id=session.id).first()
        submission = self.db.query(models.Submission).filter_by(
            exam_id=session.exam_id, student_id=student.id).all()
        result = self.db.query(models.ExamResult).filter_by(exam_session_id=session.id).all()
        return session.status, len(submission), len(result)

    def test_deadline_passed_is_finalized(self):
        exam = self._exam("Deadline", -60, 60)
        session, student = self._session(exam, "deadline", deadline_minutes=-30)
        self.assertEqual(self.worker.process_expired_session_finalization(self.db), 1)
        status, submissions, results = self._state(session, student)
        self.assertEqual(status, "completed")
        self.assertEqual((submissions, results), (1, 1))

    def test_exam_ended_without_a_deadline_is_finalized(self):
        exam = self._exam("Ended no deadline", -180, -10)
        session, student = self._session(exam, "nodeadline", deadline_minutes=None)
        self.assertEqual(self.worker.process_expired_session_finalization(self.db), 1)
        status, submissions, results = self._state(session, student)
        self.assertEqual(status, "completed")
        self.assertEqual((submissions, results), (1, 1))

    def test_exam_ended_with_a_later_deadline_is_finalized(self):
        exam = self._exam("Ended later deadline", -180, -10)
        session, student = self._session(exam, "laterdeadline", deadline_minutes=120)
        self.assertEqual(self.worker.process_expired_session_finalization(self.db), 1)
        status, _, _ = self._state(session, student)
        self.assertEqual(status, "completed")

    def test_open_exam_is_left_alone(self):
        exam = self._exam("Still open", -10, 50)
        session, student = self._session(exam, "open", deadline_minutes=40)
        self.assertEqual(self.worker.process_expired_session_finalization(self.db), 0)
        status, submissions, _ = self._state(session, student)
        self.assertEqual(status, "in_progress")
        self.assertEqual(submissions, 0)

    def test_running_twice_does_not_duplicate_the_submission(self):
        exam = self._exam("Twice", -180, -10)
        session, student = self._session(exam, "twice", deadline_minutes=None)
        self.worker.process_expired_session_finalization(self.db)
        self.worker.process_expired_session_finalization(self.db)
        status, submissions, results = self._state(session, student)
        self.assertEqual(status, "completed")
        self.assertEqual((submissions, results), (1, 1))


if __name__ == "__main__":
    unittest.main()
