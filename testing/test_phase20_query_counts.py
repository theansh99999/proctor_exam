"""
testing/test_phase20_query_counts.py
------------------------------------
Query-count guards for the two heaviest teacher pages.

Both pages used to issue one or two queries per row: the submissions page lazily
loaded each candidate and counted their flags row by row, and the dashboard
counted group members and violations per exam. These tests fail if the query
count starts growing with the number of rows again.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from sqlalchemy import event
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from time_utils import utc_now
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal, engine


class QueryCounter:
    def __init__(self):
        self.count = 0
        self._listening = False

    def __enter__(self):
        self.count = 0
        event.listen(engine, "before_cursor_execute", self._handler)
        self._listening = True
        return self

    def __exit__(self, *args):
        if self._listening:
            event.remove(engine, "before_cursor_execute", self._handler)
            self._listening = False

    def _handler(self, conn, cursor, statement, parameters, context, executemany):
        self.count += 1


class TestQueryCounts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Query Org", slug="query-org")
        self.db.add(self.org)
        self.db.commit()
        self.teacher = models.User(email="qc-teacher@example.com", name="QC Teacher", role="teacher",
                                   organization_id=self.org.id,
                                   password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher)
        self.db.commit()
        self.group = models.Group(name="QC Cohort", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.now = utc_now()
        self.exam = models.Exam(title="QC Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, start_time=self.now, end_time=self.now,
                                passing_marks=5.0, default_marks=2.0, duration_minutes=60)
        self.db.add(self.exam)
        self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _add_students(self, count):
        offset = self.db.query(models.Submission).filter_by(exam_id=self.exam.id).count()
        for i in range(offset, offset + count):
            student = models.User(email=f"qc{i}@example.com", name=f"QC Student {i}", role="student",
                                  organization_id=self.org.id,
                                  password_hash=auth.get_password_hash("Pass123!"))
            self.db.add(student)
            self.db.flush()
            self.db.add(models.GroupMember(group_id=self.group.id, student_email=student.email,
                                            student_id=student.id))
            self.db.add(models.Submission(exam_id=self.exam.id, student_id=student.id, score=6.0))
            self.db.add(models.CheatFlag(exam_id=self.exam.id, student_id=student.id,
                                          description="Tab switched", event_type="tab_switch",
                                          severity="medium"))
        self.db.commit()

    def test_submissions_page_query_count_does_not_grow_with_rows(self):
        self._add_students(5)
        with QueryCounter() as small:
            response = self.client.get(f"/teacher/exam/{self.exam.id}/submissions",
                                       headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200)

        self._add_students(25)
        with QueryCounter() as large:
            response = self.client.get(f"/teacher/exam/{self.exam.id}/submissions",
                                       headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200)

        # Six times the rows must not mean six times the queries.
        self.assertLessEqual(large.count, small.count + 6,
                             f"query count grew from {small.count} to {large.count}")

    def test_dashboard_query_count_does_not_grow_with_exams_or_members(self):
        self._add_students(5)
        with QueryCounter() as small:
            response = self.client.get("/teacher/dashboard",
                                       headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200, response.text[:200])

        self._add_students(25)
        for i in range(8):
            exam = models.Exam(title=f"Extra Exam {i}", group_id=self.group.id, creator_id=self.teacher.id,
                               organization_id=self.org.id, start_time=self.now, end_time=self.now,
                               passing_marks=5.0, default_marks=2.0, duration_minutes=60)
            self.db.add(exam)
        self.db.commit()

        with QueryCounter() as large:
            response = self.client.get("/teacher/dashboard",
                                       headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200, response.text[:200])

        self.assertLessEqual(large.count, small.count + 6,
                             f"query count grew from {small.count} to {large.count}")


if __name__ == "__main__":
    unittest.main()
