"""
testing/test_phase35_csv_export_safety.py
-----------------------------------------
Regression tests for CSV exports.

A candidate controls their own name, and a name that starts with =, +, - or @ is
a formula to Excel, LibreOffice and Google Sheets. Before this, both the teacher
exam export and the analytics results export wrote such a name verbatim, so
opening the export could run it. The teacher export also crashed-to-500 shape on
a submission with no submitted_at and printed an unlabelled timestamp.
"""
import os
os.environ["TESTING"] = "1"

import unittest

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from core.csv_safe import csv_cell
from modules.analytics.service import AnalyticsService
from time_utils import utc_now

FORMULA = '=HYPERLINK("http://evil.example","click")'


class TestCsvCell(unittest.TestCase):
    def test_formula_prefixes_are_neutralised(self):
        for value in ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1"):
            self.assertEqual(csv_cell(value), "'" + value)

    def test_ordinary_text_and_numbers_are_untouched(self):
        self.assertEqual(csv_cell("Ansh Kumar"), "Ansh Kumar")
        self.assertEqual(csv_cell("Comma, Name"), "Comma, Name")
        self.assertEqual(csv_cell(1.5), 1.5)
        self.assertEqual(csv_cell(7), 7)
        self.assertEqual(csv_cell(None), "")


class TestTeacherExamExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="CSV Org", slug="csv-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="csv-teacher@example.com", name="CSV Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        group = models.Group(name="CSV Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        now = utc_now()
        self.exam = models.Exam(title="CSV Exam", group_id=group.id, creator_id=self.teacher.id, organization_id=org.id,
                                start_time=now, end_time=now.replace(year=now.year + 1), passing_marks=2, default_marks=2)
        self.db.add(self.exam); self.db.commit()
        self.student = models.User(email="csv-student@example.com", name=FORMULA, role="student",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.student); self.db.commit()
        self.db.add(models.Submission(exam_id=self.exam.id, student_id=self.student.id, score=1.0, submitted_at=now))
        # A record that exists but was never submitted: no timestamp at all.
        self.never = models.User(email="csv-never@example.com", name="Never Submitted", role="student",
                                 organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.never); self.db.commit()
        self.db.add(models.Submission(exam_id=self.exam.id, student_id=self.never.id, score=0, submitted_at=None))
        # A released result row, so the analytics export has data to write.
        session_row = models.ExamSession(exam_id=self.exam.id, student_id=self.student.id, attempt_number=1,
                                         status="submitted", started_at=now, overall_deadline=now, submitted_at=now)
        self.db.add(session_row)
        self.db.commit()
        self.db.add(models.ExamResult(exam_id=self.exam.id, student_id=self.student.id, exam_session_id=session_row.id,
                                      attempt_number=1, marks_obtained=1.0, total_marks=2.0, percentage=50.0,
                                      pass_fail_status="pass", manual_grading_status="complete", is_released=True,
                                      submission_timestamp=now))
        self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_formula_name_is_neutralised_in_the_export(self):
        response = self.client.get(f"/teacher/exam/{self.exam.id}/export/csv",
                                   headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.text
        self.assertIn("\"'=HYPERLINK", body)
        self.assertNotIn(',"=HYPERLINK', body)

    def test_timestamp_is_labelled_utc(self):
        response = self.client.get(f"/teacher/exam/{self.exam.id}/export/csv",
                                   headers={"Authorization": f"Bearer {self.token}"})
        self.assertIn("UTC", response.text)

    def test_analytics_results_export_neutralises_names_and_titles(self):
        self.exam.title = "=1+1"
        self.db.commit()
        body = AnalyticsService.generate_assessment_results_csv(
            db=self.db, exam_id=self.exam.id, current_user=self.teacher
        )
        self.assertIn("'=1+1", body)
        self.assertNotIn(',"=1+1', body)


if __name__ == "__main__":
    unittest.main()
