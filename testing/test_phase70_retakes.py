"""
testing/test_phase70_retakes.py
-------------------------------
`exam_sessions` has always allowed several attempts; `submissions` did not. Its
unique key was (exam_id, student_id), so a second attempt either overwrote the
first result or raised IntegrityError, depending on which path the candidate
came through. Attempt policies allow retakes, so this was a data-integrity
problem exactly where evidence matters (a disputed exam).

The fix adds `attempt_number` to submissions, moves the unique key to
(exam_id, student_id, attempt_number), and writes the attempt number through
finalization. These tests sit on the real finalization path.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

import auth, models
from core.submissions import latest_submission, submission_for_attempt
from routers.student_r import finalize_exam_session
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class RetakeSubmissionTests(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        self.org = models.Organization(name="Retake Org", slug="retake-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="retake-teacher@example.com", name="Teacher", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="retake-student@example.com", name="Student", role="student",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        self.group = models.Group(name="Retake Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.exam = models.Exam(title="Retake Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, start_time=now - timedelta(minutes=10),
                                end_time=now + timedelta(hours=2), duration_minutes=60, passing_marks=1,
                                default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        self.question = models.Question(exam_id=self.exam.id, text="2+2?", marks=1, question_type="single_choice")
        self.db.add(self.question); self.db.commit()
        self.right = models.Option(question_id=self.question.id, text="4", is_correct=True)
        self.wrong = models.Option(question_id=self.question.id, text="5", is_correct=False)
        self.db.add_all([self.right, self.wrong]); self.db.commit()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _attempt(self, number, option):
        now = utc_now()
        session = models.ExamSession(
            exam_id=self.exam.id, student_id=self.student.id, attempt_number=number,
            status="in_progress", started_at=now - timedelta(minutes=5),
            overall_deadline=now + timedelta(minutes=30),
        )
        self.db.add(session); self.db.commit()
        self.db.add(models.QuestionSession(
            exam_session_id=session.id, question_id=self.question.id,
            selected_option_id=option.id, is_locked=False,
        ))
        self.db.commit()
        self.db.refresh(session)
        return session

    def test_a_retake_is_stored_next_to_the_first_attempt(self):
        first = self._attempt(1, self.right)
        finalize_exam_session(self.db, first, self.exam, self.student, submission_type="manual")
        self.db.commit()

        second = self._attempt(2, self.wrong)
        finalize_exam_session(self.db, second, self.exam, self.student, submission_type="manual")
        self.db.commit()

        rows = self.db.query(models.Submission).filter_by(
            exam_id=self.exam.id, student_id=self.student.id
        ).order_by(models.Submission.attempt_number).all()
        self.assertEqual([r.attempt_number for r in rows], [1, 2],
                         "both attempts must exist as separate rows")

        first_row = submission_for_attempt(self.db, self.exam.id, self.student.id, 1)
        self.assertEqual(first_row.score, 1.0, "the first attempt must not be overwritten")
        self.assertEqual(latest_submission(self.db, self.exam.id, self.student.id).attempt_number, 2)

    def test_finalizing_the_same_attempt_twice_writes_one_row(self):
        session = self._attempt(1, self.right)
        finalize_exam_session(self.db, session, self.exam, self.student, submission_type="manual")
        self.db.commit()
        finalize_exam_session(self.db, session, self.exam, self.student, submission_type="manual")
        self.db.commit()

        count = self.db.query(models.Submission).filter_by(
            exam_id=self.exam.id, student_id=self.student.id
        ).count()
        self.assertEqual(count, 1)

    def test_latest_submission_returns_the_highest_attempt(self):
        for number, option in ((1, self.wrong), (2, self.right)):
            session = self._attempt(number, option)
            finalize_exam_session(self.db, session, self.exam, self.student, submission_type="manual")
            self.db.commit()

        latest = latest_submission(self.db, self.exam.id, self.student.id)
        self.assertEqual(latest.attempt_number, 2)
        self.assertEqual(latest.score, 1.0)

    def test_the_database_allows_two_attempts_but_not_a_duplicate_of_one(self):
        for number in (1, 2):
            self.db.add(models.Submission(exam_id=self.exam.id, student_id=self.student.id,
                                          attempt_number=number, score=1.0))
        self.db.commit()

        self.db.add(models.Submission(exam_id=self.exam.id, student_id=self.student.id,
                                      attempt_number=2, score=0.0))
        with self.assertRaises(Exception):
            self.db.commit()
        self.db.rollback()


if __name__ == "__main__":
    unittest.main()
