"""
testing/test_phase48_result_release.py
---------------------------------------
An unreleased result must not be visible anywhere a candidate can look.

Found in the browser end-to-end run: after submitting an attempt on an exam
whose results the examiner had not released, /student/my_report correctly said
"Results under evaluation", but the student dashboard showed the score, the
average and the charts for that attempt. The performance analytics service
already filtered unreleased results, so the dashboard was the odd one out.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, TestingSessionLocal
from time_utils import utc_now


class TestUnreleasedResultsStayHidden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Rel Org", slug="rel-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="rel-teacher@example.com", name="Rel Teacher", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        student = models.User(email="rel-student@example.com", name="Rel Student", role="student",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([teacher, student]); self.db.commit()
        group = models.Group(name="Rel Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.db.add(models.GroupMember(group_id=group.id, student_email=student.email, student_id=student.id))
        self.db.commit()
        self.exam = models.Exam(title="Rel Exam", group_id=group.id, creator_id=teacher.id,
                                organization_id=org.id, start_time=now - timedelta(hours=2),
                                end_time=now - timedelta(hours=1), duration_minutes=30,
                                passing_marks=5, default_marks=2, timer_type="overall",
                                results_released=False)
        self.db.add(self.exam); self.db.commit()
        for n in range(1, 6):
            self.db.add(models.Question(exam_id=self.exam.id, text=f"Q{n}", marks=2, question_type="single_choice"))
        self.db.commit()
        self.db.add(models.Submission(exam_id=self.exam.id, student_id=student.id, score=8.0,
                                      submitted_at=now - timedelta(minutes=30)))
        self.db.add(models.ExamSession(exam_id=self.exam.id, student_id=student.id, attempt_number=1,
                                       status="submitted", started_at=now - timedelta(hours=1),
                                       overall_deadline=now, submitted_at=now, score=8.0))
        self.db.commit()
        self.student = student
        self.headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': student.email})}"}

    def tearDown(self):
        self.db.close()

    def _dashboard(self):
        response = self.client.get("/student/dashboard", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_unreleased_score_is_not_on_the_dashboard(self):
        html = self._dashboard()
        self.assertIn("Under evaluation", html, "the attempt should be listed as awaiting release")
        self.assertNotIn("80.0%", html, "the percentage of an unreleased attempt leaked into the page")
        self.assertNotIn("Score: 8", html, "the score of an unreleased attempt leaked into the page")

    def test_unreleased_attempt_does_not_move_the_average(self):
        html = self._dashboard()
        # No released attempt exists, so the average must stay at zero.
        self.assertIn("Average Score", html)
        self.assertNotIn("80.0%", html)

    def test_report_page_keeps_saying_under_evaluation(self):
        response = self.client.get(f"/student/my_report/{self.exam.id}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Under Evaluation", response.text)

    def test_released_result_becomes_visible_everywhere(self):
        self.exam.results_released = True
        self.db.commit()
        html = self._dashboard()
        self.assertNotIn("Under evaluation", html)
        self.assertIn("80.0%", html)
        self.assertIn("Score: 8", html)
        report = self.client.get(f"/student/my_report/{self.exam.id}", headers=self.headers)
        self.assertNotIn("Under Evaluation", report.text)


if __name__ == "__main__":
    unittest.main()
