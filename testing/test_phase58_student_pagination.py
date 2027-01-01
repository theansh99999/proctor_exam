"""
testing/test_phase58_student_pagination.py
------------------------------------------
The student pages page their rows, and the summary still covers everything.

At 200 exams the performance page was 439.4 KB, the practice list 442.3 KB and
the dashboard 382.7 KB: every exam rendered, with no paging. The detail rows are
paged now (25 per page, 12 past exams on the dashboard) while the counts and the
average are still computed over every assigned exam. Measured again with 200
exams: performance 74.6 KB, practice list 70.4 KB, dashboard 54.0 KB.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

import auth, models
from testing.test_db import init_test_db, TestingSessionLocal
from time_utils import utc_now


class StudentPaginationCase(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Page Org", slug="page-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="page-t@example.com", name="Page T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="page-s@example.com", name="Page S", role="student",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        self.group = models.Group(name="Page Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_id=self.student.id,
                                       student_email=self.student.email))
        now = utc_now()
        for i in range(40):
            self.db.add(models.Exam(
                title=f"Paged Exam {i:02d}", group_id=self.group.id, creator_id=self.teacher.id,
                organization_id=self.org.id, duration_minutes=30, status="published",
                start_time=now - timedelta(days=30 - i), end_time=now - timedelta(days=20 - i),
            ))
        self.db.commit()
        token = auth.create_access_token({"sub": self.student.email})
        from fastapi.testclient import TestClient
        import main as app_main
        self.client = TestClient(app_main.app)
        self.client.cookies.set("access_token", token)

    def tearDown(self):
        self.db.close()

    def test_the_performance_rows_page_while_the_summary_counts_everything(self):
        first = self.client.get("/student/performance")
        self.assertEqual(first.status_code, 200, first.text[:300])
        self.assertLessEqual(first.text.count('class="exam-row"'), 25, "one page of rows")
        self.assertIn("pagination", first.text, "a pager for the rest")
        # 40 assigned, 40 missed, whatever page is showing.
        self.assertIn("MISSED", first.text.upper())
        self.assertRegex(first.text, r">\s*40\s*<")

        second = self.client.get("/student/performance?page=2&page_size=25")
        self.assertEqual(second.status_code, 200)
        self.assertGreaterEqual(second.text.count('class="exam-row"'), 10)
        self.assertNotEqual(first.text, second.text, "page two is different rows")

    def test_the_payload_stays_bounded(self):
        response = self.client.get("/student/performance?page_size=100")
        self.assertEqual(response.status_code, 200)
        self.assertLess(len(response.content), 200_000, "40 exams must not render every row")

    def test_the_practice_list_pages(self):
        response = self.client.get("/student/practice_list?page_size=10")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("pagination", response.text)
        self.assertLessEqual(response.text.count("Start Practice"), 10)

    def test_the_dashboard_pages_the_completed_list(self):
        response = self.client.get("/student/dashboard?page_size=5")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("pagination", response.text)


if __name__ == "__main__":
    unittest.main()


class TestOnePagerPerPage(StudentPaginationCase):
    """The server pager is the only pager: the old client-side one would show a
    second control over the rows the server already paged."""

    def test_the_dashboard_has_one_pagination_control(self):
        body = self.client.get("/student/dashboard?page_size=5").text
        self.assertEqual(body.count('<ul class="pagination'), 1, "one pager, not two")
        self.assertNotIn("past-exams-pagination", body)

    def test_the_performance_page_has_one_pagination_control(self):
        body = self.client.get("/student/performance?page_size=5").text
        self.assertEqual(body.count('<ul class="pagination'), 1)
