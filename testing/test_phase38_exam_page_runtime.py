"""
testing/test_phase38_exam_page_runtime.py
-----------------------------------------
Guards on the exam-taking page's script.

Measured in a real browser before the fix: the page's whole script was a
`<script type="module">` whose first line imported the MediaPipe face detector
from a CDN. With that CDN unreachable the module never executed, so the page had
no timer, no autosave and no submit - and because a module's functions are not
global, the inline onclick handlers could not see them either. A candidate could
sit at an inert page.

These tests fail if the page goes back to depending on a CDN at load time, or if
the retry queue for answers that never reached the server is removed.
"""
import os
os.environ["TESTING"] = "1"

import unittest

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class TestExamPageRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Page Org", slug="page-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="page-teacher@example.com", name="Page Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="page-student@example.com", name="Page Student", role="student",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        group = models.Group(name="Page Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.db.add(models.GroupMember(group_id=group.id, student_email=self.student.email, student_id=self.student.id))
        now = utc_now()
        exam = models.Exam(title="Page Exam", group_id=group.id, creator_id=self.teacher.id, organization_id=org.id,
                           start_time=now, end_time=now.replace(year=now.year + 1), passing_marks=1, default_marks=1,
                           duration_minutes=60)
        self.db.add(exam); self.db.commit()
        question = models.Question(exam_id=exam.id, text="Q1", marks=1, question_type="single_choice")
        self.db.add(question); self.db.commit()
        self.db.add(models.Option(question_id=question.id, text="A", is_correct=True))
        self.db.add(models.Option(question_id=question.id, text="B", is_correct=False))
        self.db.add(models.ExamSession(exam_id=exam.id, student_id=self.student.id, attempt_number=1,
                                       status="in_progress", started_at=now, overall_deadline=now.replace(year=now.year + 1)))
        self.db.commit()
        self.exam_id = exam.id
        self.token = auth.create_access_token({"sub": self.student.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _page(self):
        response = self.client.get(f"/student/take_exam/{self.exam_id}",
                                   headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.text

    def test_the_page_script_is_not_a_module(self):
        # A module's functions are invisible to inline onclick handlers.
        self.assertNotIn('<script type="module">', self._page())

    def test_no_static_cdn_import_at_load_time(self):
        page = self._page()
        self.assertNotIn('import { FaceDetector', page)
        self.assertIn("await import(", page)      # loaded on demand, inside a try/catch

    def test_the_face_detector_is_optional(self):
        page = self._page()
        self.assertIn("loadFaceDetectionLib", page)
        self.assertIn("continuing without it", page)

    def test_unsaved_answers_are_queued_and_retried(self):
        page = self._page()
        self.assertIn("pendingAnswers", page)
        self.assertIn("flushPendingAnswers", page)
        self.assertIn("addEventListener('online'", page)
        self.assertIn("localStorage", page)
        self.assertIn("Not saved - will retry", page)

    def test_the_exam_controls_are_on_the_page(self):
        page = self._page()
        for marker in ("timer_display", "autosave-indicator", "exam_form", "startBtn"):
            self.assertIn(marker, page)


if __name__ == "__main__":
    unittest.main()
