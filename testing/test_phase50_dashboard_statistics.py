"""
testing/test_phase50_dashboard_statistics.py
--------------------------------------------
The teacher dashboard computes its statistics in SQL, and they stay right.

The page used to load every submission of every exam (with the candidate
attached) and reduce them in Python: 10,000 ORM rows for six numbers and a
top-three list. It now asks the database for one grouped aggregate per
(candidate, exam). These tests pin the numbers the page shows, so the rewrite
cannot quietly change what a teacher sees.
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


class TestDashboardStatistics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Stat Org", slug="stat-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="stat-t@example.com", name="Stat Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        group = models.Group(name="Stat Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.students = []
        for i, name in enumerate(["Ada", "Bob", "Cy", "Dee", "Eve"], start=1):
            student = models.User(email=f"stat{i}@example.com", name=name, role="student",
                                  organization_id=org.id, password_hash="x")
            self.db.add(student); self.db.commit()
            self.db.add(models.GroupMember(group_id=group.id, student_email=student.email,
                                           student_id=student.id))
            self.db.commit()
            self.students.append(student)
        # Two exams, ten marks each. Scores 10/8/6/4/2 and 9/7/5/3/1.
        for k, scores in enumerate(([10.0, 8.0, 6.0, 4.0, 2.0], [9.0, 7.0, 5.0, 3.0, 1.0])):
            exam = models.Exam(title=f"Stat Exam {k + 1}", group_id=group.id, creator_id=self.teacher.id,
                               organization_id=org.id, start_time=now - timedelta(hours=3),
                               end_time=now - timedelta(hours=1), duration_minutes=60,
                               passing_marks=5, default_marks=2, timer_type="overall")
            self.db.add(exam); self.db.flush()
            for n in range(1, 6):
                self.db.add(models.Question(exam_id=exam.id, text=f"Q{n}", marks=2,
                                            question_type="single_choice"))
            self.db.commit()
            for student, score in zip(self.students, scores):
                self.db.add(models.Submission(exam_id=exam.id, student_id=student.id, score=score,
                                              submitted_at=now - timedelta(minutes=30)))
            self.db.commit()
        self.headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.teacher.email})}"}

    def tearDown(self):
        self.db.close()

    def _html(self):
        response = self.client.get("/teacher/dashboard", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_average_score_is_the_mean_of_every_attempt(self):
        # Percentages: 100, 80, 60, 40, 20 and 90, 70, 50, 30, 10 -> mean 55.0
        self.assertIn("55.0%", self._html())

    def test_pass_and_fail_counts_use_raw_marks(self):
        html = self._html()
        # Passing at 5 marks: exam 1 passes 10, 8, 6 (3); exam 2 passes 9, 7, 5 (3).
        self.assertIn("const passCount = 6;", html)
        self.assertIn("const failCount = 4;", html)

    def test_top_and_bottom_performers_keep_their_names(self):
        html = self._html()
        self.assertIn("Ada", html, "the best candidate should be listed by name")
        self.assertIn("Eve", html, "the weakest candidate should be listed by name")

    def test_dashboard_issues_no_per_submission_query(self):
        # The statistics come from grouped aggregates; a per-submission query
        # would show up as a query count that grows with the cohort.
        from sqlalchemy import event
        from testing.test_db import engine

        statements = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            self._html()
        finally:
            event.remove(engine, "before_cursor_execute", record)
        # A row-by-row read looks like "SELECT submissions.<col> ... FROM
        # submissions"; counts and grouped aggregates are the good shape.
        submissions_queries = [
            s for s in statements
            if "FROM submissions" in s
            and "GROUP BY" not in s.upper()
            and not s.strip().lower().startswith("select count(")
        ]
        self.assertEqual(submissions_queries, [],
                         f"the dashboard still selects submissions row by row: {submissions_queries[:2]}")


if __name__ == "__main__":
    unittest.main()
