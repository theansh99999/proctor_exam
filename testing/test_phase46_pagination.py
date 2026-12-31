"""
testing/test_phase46_pagination.py
-----------------------------------
Every list that can hold a cohort is paged by the server.

At 10,000 candidates the submissions page sent 61 MB of HTML, the dashboard
sent its whole student roster, and the proctoring live-status answered with
every candidate. The browser used to hide all but a few rows, so the change is
invisible in the UI: same rows per page, same pager, but the document only
carries one page.

These tests assert the payload is bounded as the cohort grows, and that page,
page_size and the search filter still line up with each other.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import auth, models
from main import app
from modules.admin.service import AdminService
from testing.test_db import init_test_db, TestingSessionLocal
from time_utils import utc_now


class TestSubmissionsPagePagination(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Page Org", slug="page-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="page-teacher@example.com", name="Page Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        group = models.Group(name="Page Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.exam = models.Exam(title="Page Exam", group_id=group.id, creator_id=self.teacher.id,
                                organization_id=org.id, start_time=now - timedelta(hours=1),
                                end_time=now + timedelta(hours=1), duration_minutes=60,
                                passing_marks=1, default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        for i in range(1, 61):
            student = models.User(email=f"cand{i:04d}@example.com", name=f"Cand{i:04d}", role="student",
                                  organization_id=org.id, password_hash="x")
            self.db.add(student); self.db.commit()
            self.db.add(models.GroupMember(group_id=group.id, student_email=student.email,
                                           student_id=student.id))
            self.db.add(models.Submission(exam_id=self.exam.id, student_id=student.id, score=1.0,
                                          submitted_at=now))
            self.db.commit()
        self.headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.teacher.email})}"}

    def tearDown(self):
        self.db.close()

    def _page(self, query=""):
        response = self.client.get(f"/teacher/exam/{self.exam.id}/submissions{query}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_one_page_of_rows_reaches_the_document(self):
        html = self._page("?page=1&page_size=10")
        self.assertIn("Cand0001", html)
        self.assertNotIn("Cand0055", html, "a row from page 6 is in the page-1 document")
        self.assertIn('All <span class="badge bg-secondary ms-1">60</span>', html,
                      "the tab badge must show the cohort size, not the page size")
        # The summary cards and the header line must also count the cohort.
        self.assertIn("60 submissions", html)
        self.assertIn('<h2 class="fw-bold text-primary display-5 mb-0">60</h2>', html)

    def test_page_param_moves_through_the_cohort(self):
        html = self._page("?page=6&page_size=10")
        self.assertIn("Cand0055", html)
        self.assertNotIn("Cand0001", html)

    def test_page_size_is_honoured_and_clamped(self):
        small = self._page("?page=1&page_size=5")
        large = self._page("?page=1&page_size=50")
        self.assertNotIn("Cand0006", small)
        self.assertIn("Cand0006", large)
        self.assertGreater(len(large), len(small))

    def test_page_beyond_the_end_clamps_instead_of_erroring(self):
        html = self._page("?page=999&page_size=10")
        self.assertIn("Cand0060", html)

    def test_per_question_analysis_names_are_capped(self):
        # The per-option breakdown used to print every candidate's name for
        # every question: 11.58 MB of HTML at 10,000 submissions. The count
        # stays exact, the name list is a sample.
        for n in range(1, 6):
            question = models.Question(exam_id=self.exam.id, text=f"Q{n}", marks=1,
                                       question_type="single_choice")
            self.db.add(question); self.db.commit()
            option = models.Option(question_id=question.id, text="Right", is_correct=True)
            self.db.add(option); self.db.commit()
            for submission in self.db.query(models.Submission).filter(
                models.Submission.exam_id == self.exam.id
            ).all():
                self.db.add(models.StudentAnswer(question_id=question.id, submission_id=submission.id,
                                                 selected_option_id=option.id, is_correct=True))
            self.db.commit()
        html = self._page("?page=1&page_size=10")
        self.assertIn("+35 more", html, "the sample should say how many names it left out")
        self.assertLess(len(html), 400_000,
                        f"the page is {len(html)} bytes: the analysis is not bounded")

    def test_payload_stays_bounded_as_the_cohort_grows(self):
        for i in range(61, 161):
            student = models.User(email=f"cand{i:04d}@example.com", name=f"Cand{i:04d}", role="student",
                                  organization_id=self.teacher.organization_id, password_hash="x")
            self.db.add(student); self.db.commit()
            self.db.add(models.Submission(exam_id=self.exam.id, student_id=student.id, score=1.0,
                                          submitted_at=utc_now()))
            self.db.commit()
        small = self._page("?page=1&page_size=10")
        self.assertLess(len(small), 200_000,
                        f"page 1 of a 160-candidate exam is {len(small)} bytes: rows are not bounded")


class TestFlagsPagePagination(unittest.TestCase):
    """A candidate with thousands of proctoring events must not ship them all."""

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Flag Org", slug="flag-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="flag-t@example.com", name="Flag T", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        student = models.User(email="flag-s@example.com", name="Flag S", role="student",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([teacher, student]); self.db.commit()
        group = models.Group(name="Flag Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.exam = models.Exam(title="Flag Exam", group_id=group.id, creator_id=teacher.id,
                                organization_id=org.id, start_time=now - timedelta(hours=2),
                                end_time=now - timedelta(hours=1), duration_minutes=60,
                                passing_marks=1, default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        session_row = models.ExamSession(exam_id=self.exam.id, student_id=student.id, attempt_number=1,
                                         status="submitted", started_at=now - timedelta(hours=2),
                                         overall_deadline=now, submitted_at=now)
        self.db.add(session_row); self.db.commit()
        for i in range(120):
            self.db.add(models.CheatFlag(exam_id=self.exam.id, student_id=student.id,
                                         exam_session_id=session_row.id, event_type="tab_switch",
                                         severity="medium", description=f"event {i}",
                                         validation_status="valid", is_resolved=False,
                                         review_decision="unreviewed", timestamp=now))
        self.db.commit()
        self.student = student
        self.headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': teacher.email})}"}

    def tearDown(self):
        self.db.close()

    def _page(self, query=""):
        response = self.client.get(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/flags{query}", headers=self.headers
        )
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_one_page_of_events_and_the_real_total(self):
        html = self._page()
        self.assertIn("120 Total Events", html, "the badge must show the cohort total")
        self.assertNotIn("event 119", html, "page 1 should not carry the whole history")

    def test_page_param_moves_through_the_events(self):
        html = self._page("?page=3&page_size=50")
        self.assertIn("event 119", html)


class TestDashboardStudentsPagination(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Dash Org", slug="dash-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="dash-teacher@example.com", name="Dash Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        group = models.Group(name="Dash Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        for i in range(1, 31):
            student = models.User(email=f"stud{i:03d}@example.com", name=f"Stud{i:03d}", role="student",
                                  organization_id=org.id, password_hash="x")
            self.db.add(student); self.db.commit()
            self.db.add(models.GroupMember(group_id=group.id, student_email=student.email,
                                           student_id=student.id))
            self.db.commit()
        self.headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.teacher.email})}"}

    def tearDown(self):
        self.db.close()

    def _cards(self, query=""):
        response = self.client.get(f"/teacher/dashboard{query}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        html = response.text
        # Count the cards inside the students list only: other sections link to
        # profile pages too.
        start = html.find('id="students-list"')
        end = html.find('id="students-list-pagination"')
        self.assertGreater(start, 0)
        self.assertGreater(end, start)
        return html[start:end].count("/teacher/student/"), html

    def test_only_one_page_of_student_cards_is_rendered(self):
        cards, html = self._cards()
        self.assertEqual(cards, 5, "the dashboard must render one page of students, not the roster")
        self.assertIn("students-list-pagination", html)

    def test_students_page_param_moves_through_the_roster(self):
        first_cards, first = self._cards("?students_page=1")
        last_cards, last = self._cards("?students_page=6")
        self.assertEqual(first_cards, 5)
        self.assertEqual(last_cards, 5)
        self.assertNotEqual(first, last)
        self.assertIn("Stud030", first)    # newest first: id desc
        self.assertNotIn("Stud001", first)
        self.assertIn("Stud001", last)     # page 6 is the oldest five
        self.assertNotIn("Stud030", last)

    def test_students_search_is_applied_by_the_server(self):
        cards, html = self._cards("?students_q=Stud017")
        self.assertEqual(cards, 1)
        self.assertIn("Stud017", html)
        self.assertNotIn("Stud016", html)

    def test_page_size_param_is_honoured(self):
        cards, _ = self._cards("?students_page=1&students_page_size=10")
        self.assertEqual(cards, 10)

    def test_member_created_from_an_email_only_still_appears(self):
        # The roster joins on student_id now. A member row with no student_id
        # (invited by email) must still be listed.
        group = self.db.query(models.Group).first()
        student = models.User(email="invited@example.com", name="Invited Person", role="student",
                              organization_id=self.teacher.organization_id, password_hash="x")
        self.db.add(student); self.db.commit()
        self.db.add(models.GroupMember(group_id=group.id, student_email="invited@example.com",
                                       student_id=None))
        self.db.commit()
        cards, html = self._cards("?students_q=Invited")
        self.assertEqual(cards, 1)
        self.assertIn("Invited Person", html)


class TestLiveStatusPagination(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Live Org", slug="live-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="live-teacher@example.com", name="Live Teacher", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(teacher); self.db.commit()
        group = models.Group(name="Live Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.exam = models.Exam(title="Live Exam", group_id=group.id, creator_id=teacher.id,
                                organization_id=org.id, start_time=now - timedelta(minutes=10),
                                end_time=now + timedelta(hours=1), duration_minutes=60,
                                passing_marks=1, default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        for i in range(1, 31):
            student = models.User(email=f"live{i:03d}@example.com", name=f"Live{i:03d}", role="student",
                                  organization_id=org.id, password_hash="x")
            self.db.add(student); self.db.commit()
            self.db.add(models.ExamSession(exam_id=self.exam.id, student_id=student.id, attempt_number=1,
                                           status="in_progress", started_at=now - timedelta(minutes=5),
                                           overall_deadline=now + timedelta(minutes=55),
                                           integrity_score=90, risk_level="low"))
            self.db.commit()
        self.headers = {"Authorization": f"Bearer {auth.create_access_token({'sub': teacher.email})}"}

    def tearDown(self):
        self.db.close()

    def _payload(self, query=""):
        response = self.client.get(
            f"/api/v1/proctoring/assessments/{self.exam.id}/live-status{query}", headers=self.headers
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_page_size_bounds_the_candidate_list(self):
        payload = self._payload("?page=1&page_size=10")
        self.assertEqual(len(payload["active_candidates"]), 10)
        self.assertEqual(payload["total_candidates"], 30)
        self.assertEqual(payload["total_pages"], 3)
        self.assertTrue(payload["has_more"])

    def test_last_page_has_no_more(self):
        payload = self._payload("?page=3&page_size=10")
        self.assertEqual(len(payload["active_candidates"]), 10)
        self.assertFalse(payload["has_more"])

    def test_default_page_is_bounded_for_a_large_cohort(self):
        payload = self._payload()
        self.assertEqual(payload["total_candidates"], 30)
        self.assertEqual(len(payload["active_candidates"]), 30)
        self.assertEqual(payload["page_size"], 100)
        self.assertLessEqual(payload["page_size"], 500)

    def test_page_beyond_the_end_clamps(self):
        payload = self._payload("?page=99&page_size=10")
        self.assertEqual(payload["page"], 3)
        self.assertEqual(len(payload["active_candidates"]), 10)


class TestAdminListsPagination(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Admin Org", slug="admin-org")
        self.db.add(org); self.db.commit()
        self.super_admin = models.User(email="super@example.com", name="Super", role="super_admin",
                                       organization_id=org.id, password_hash="x")
        self.db.add(self.super_admin); self.db.commit()
        for i in range(1, 26):
            self.db.add(models.User(email=f"member{i:03d}@example.com", name=f"Member{i:03d}",
                                    role="student", organization_id=org.id, password_hash="x"))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_user_list_page_size_is_honoured(self):
        users, total_count, total_pages = AdminService.list_users_paginated(
            db=self.db, current_user=self.super_admin, page=1, page_size=5
        )
        self.assertEqual(len(users), 5)
        self.assertEqual(total_count, 26)
        self.assertEqual(total_pages, 6)

    def test_user_list_second_page_does_not_repeat_the_first(self):
        first, _, _ = AdminService.list_users_paginated(
            db=self.db, current_user=self.super_admin, page=1, page_size=5
        )
        second, _, _ = AdminService.list_users_paginated(
            db=self.db, current_user=self.super_admin, page=2, page_size=5
        )
        self.assertFalse({u["id"] for u in first} & {u["id"] for u in second})

    def test_organization_list_page_size_is_honoured(self):
        for i in range(1, 11):
            self.db.add(models.Organization(name=f"Org {i:02d}", slug=f"org-{i:02d}"))
        self.db.commit()
        orgs, total_count, total_pages = AdminService.list_organizations_paginated(
            db=self.db, current_user=self.super_admin, page=1, page_size=4
        )
        self.assertEqual(len(orgs), 4)
        self.assertEqual(total_count, 11)
        self.assertEqual(total_pages, 3)


if __name__ == "__main__":
    unittest.main()
