"""
testing/test_phase43_exam_edit_with_answers.py
----------------------------------------------
Editing an assessment must not destroy answers.

Measured before the fix: a teacher editing an assessment that already had
answers, and dropping one question, deleted the StudentAnswer rows for that
question - three answers became two, with a 200 "success" and no warning. On a
graded attempt that erases the record the result was computed from.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class TestExamEditWithAnswers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Edit Guard Org", slug="edit-guard-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="guard-teacher@example.com", name="Guard Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="guard-student@example.com", name="Guard Student", role="student",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        group = models.Group(name="Guard Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        now = utc_now()
        self.exam = models.Exam(title="Guard Exam", group_id=group.id, creator_id=self.teacher.id,
                                organization_id=org.id, start_time=now - timedelta(minutes=5),
                                end_time=now + timedelta(hours=1), duration_minutes=60, passing_marks=1,
                                default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        self.questions = []
        for i in range(2):
            q = models.Question(exam_id=self.exam.id, text=f"Question {i+1}", marks=1, question_type="single_choice")
            self.db.add(q); self.db.commit()
            opts = []
            for text, correct in (("Right", True), ("Wrong", False)):
                o = models.Option(question_id=q.id, text=text, is_correct=correct)
                self.db.add(o); self.db.commit(); opts.append(o)
            self.questions.append((q, opts))
        self.session_row = models.ExamSession(exam_id=self.exam.id, student_id=self.student.id, attempt_number=1,
                                              status="submitted", started_at=now - timedelta(minutes=30),
                                              overall_deadline=now, submitted_at=now)
        self.db.add(self.session_row); self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})
        self.now = now

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _answer(self, question, options):
        self.db.add(models.StudentAnswer(exam_session_id=self.session_row.id, question_id=question.id,
                                         selected_option_id=options[0].id, is_correct=True, marks_awarded=1,
                                         evaluation_status="evaluated"))
        self.db.commit()

    def _payload(self, questions):
        return {
            "title": self.exam.title,
            "start_time": (self.now - timedelta(minutes=5)).isoformat(),
            "end_time": (self.now + timedelta(hours=1)).isoformat(),
            "duration_minutes": 60,
            "timer_type": "overall",
            "default_marks": 1,
            "default_negative_marks": 0,
            "passing_marks": 1,
            "questions": questions,
        }

    def _question_payload(self, index, text=None, marks=1, flip_key=False):
        q, opts = self.questions[index]
        return {
            "id": q.id, "text": text or q.text, "marks": marks, "negative_marks": 0, "time_limit_seconds": None,
            "options": [
                {"id": opts[0].id, "text": opts[0].text, "is_correct": (not flip_key)},
                {"id": opts[1].id, "text": opts[1].text, "is_correct": flip_key},
            ],
        }

    def _edit(self, questions):
        return self.client.post(f"/teacher/api/edit_exam/{self.exam.id}", json=self._payload(questions),
                                headers={"Authorization": f"Bearer {self.token}"})

    def _answer_count(self):
        self.db.expire_all()
        return self.db.query(models.StudentAnswer).filter_by(exam_session_id=self.session_row.id).count()

    def test_removing_an_answered_question_is_refused(self):
        self._answer(*self.questions[0])
        self._answer(*self.questions[1])
        response = self._edit([self._question_payload(0)])
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("cannot be removed", response.json()["detail"])
        self.assertEqual(self._answer_count(), 2)

    def test_changing_the_answer_key_is_refused(self):
        self._answer(*self.questions[0])
        response = self._edit([self._question_payload(0, flip_key=True), self._question_payload(1)])
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("answer key", response.json()["detail"])

    def test_editing_the_text_and_marks_is_allowed(self):
        self._answer(*self.questions[0])
        response = self._edit([self._question_payload(0, text="Question 1 (typo fixed)", marks=2),
                               self._question_payload(1)])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._answer_count(), 1)
        self.db.expire_all()
        self.assertEqual(self.db.query(models.Question).filter_by(id=self.questions[0][0].id).first().marks, 2)

    def _new_question_payload(self):
        return {"text": "A question added later", "marks": 1, "negative_marks": 0, "time_limit_seconds": None,
                "options": [{"text": "Right", "is_correct": True}, {"text": "Wrong", "is_correct": False}]}

    def test_adding_a_question_while_an_attempt_is_live_is_refused(self):
        # The attempt above is submitted; a candidate sitting it would otherwise be
        # graded out of a paper that grew after they started.
        response = self._edit([self._question_payload(0), self._question_payload(1), self._new_question_payload()])
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("cannot be added", response.json()["detail"])
        self.db.expire_all()
        self.assertEqual(self.db.query(models.Question).filter_by(exam_id=self.exam.id).count(), 2)

    def test_adding_a_question_before_any_attempt_is_allowed(self):
        self.db.query(models.ExamSession).filter_by(exam_id=self.exam.id).delete()
        self.db.commit()
        response = self._edit([self._question_payload(0), self._question_payload(1), self._new_question_payload()])
        self.assertEqual(response.status_code, 200, response.text)
        self.db.expire_all()
        self.assertEqual(self.db.query(models.Question).filter_by(exam_id=self.exam.id).count(), 3)

    def test_removing_a_question_with_no_answers_is_allowed(self):
        response = self._edit([self._question_payload(0)])
        self.assertEqual(response.status_code, 200, response.text)
        self.db.expire_all()
        self.assertEqual(self.db.query(models.Question).filter_by(exam_id=self.exam.id).count(), 1)


if __name__ == "__main__":
    unittest.main()
