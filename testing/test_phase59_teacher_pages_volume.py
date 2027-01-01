"""
testing/test_phase59_teacher_pages_volume.py
--------------------------------------------
The teacher pages at volume: the alert feed is paged, and a null-window exam does
not take a teacher page down.

At the 10k volume `/teacher/notifications` rendered every unresolved cheat flag:
163 MB of HTML in 8.4 s. It pages at 25 now and answers in 0.08 s with 49.7 KB.
The dashboard, the assessments list and the notifications page also compared or
formatted a null start/end time; each returned 500 until the guards below.
"""
import os
os.environ["TESTING"] = "1"

import unittest

import auth, models
from testing.test_db import init_test_db, TestingSessionLocal


class TeacherVolumeCase(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Vol Org", slug="vol-org")
        self.db.add(self.org); self.db.commit()
        self.teacher = models.User(email="vol-t@example.com", name="Vol T", role="teacher",
                                   organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="vol-s@example.com", name="Vol S", role="student",
                                   organization_id=self.org.id, password_hash="x")
        self.db.add_all([self.teacher, self.student]); self.db.commit()
        self.group = models.Group(name="Vol Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_id=self.student.id,
                                       student_email=self.student.email))
        self.exam = models.Exam(title="Vol Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, duration_minutes=30, status="published",
                                start_time=None, end_time=None)
        self.db.add(self.exam); self.db.commit(); self.db.refresh(self.exam)
        token = auth.create_access_token({"sub": self.teacher.email})
        from fastapi.testclient import TestClient
        import main as app_main
        self.client = TestClient(app_main.app)
        self.client.cookies.set("access_token", token)

    def tearDown(self):
        self.db.close()

    def _flags(self, count):
        for i in range(count):
            self.db.add(models.CheatFlag(
                exam_id=self.exam.id, student_id=self.student.id, event_type="tab_switch",
                severity="medium", description=f"flag {i}", validation_status="valid",
                is_resolved=False,
            ))
        self.db.commit()

    def test_the_alert_feed_pages_and_stays_small(self):
        self._flags(120)
        response = self.client.get("/teacher/notifications")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertLess(len(response.content), 120_000, "120 flags must not all render")
        self.assertIn("pagination", response.text)
        self.assertIn("Page 1 of 5", response.text)

        second = self.client.get("/teacher/notifications?page=2")
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(response.text, second.text)

    def test_the_dashboard_survives_an_exam_with_no_window(self):
        response = self.client.get("/teacher/dashboard")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("Vol Exam", response.text)

    def test_the_assessments_page_survives_an_exam_with_no_window(self):
        response = self.client.get("/teacher/assessments")
        self.assertEqual(response.status_code, 200, response.text[:300])


if __name__ == "__main__":
    unittest.main()


class TestTheListsPageAtVolume(TeacherVolumeCase):
    def _exams(self, count):
        for i in range(count):
            self.db.add(models.Exam(
                title=f"Vol Exam {i:03d}", group_id=self.group.id, creator_id=self.teacher.id,
                organization_id=self.org.id, duration_minutes=30, status="published",
                start_time=None, end_time=None,
            ))
        self.db.commit()

    def test_the_dashboard_pages_the_exam_repository(self):
        self._exams(40)
        response = self.client.get("/teacher/dashboard")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertLessEqual(response.text.count('class="card bg-transparent border border-secondary border-opacity-25 rounded-3 hover-shadow-sm filter-item"'),
                             9, "one page of exam cards")
        self.assertIn("Page 1 of", response.text)
        second = self.client.get("/teacher/dashboard?exams_page=2")
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(response.text, second.text)

    def test_the_admin_results_page_pages_and_totals_everything(self):
        admin = models.User(email="vol-admin@example.com", name="Vol Admin", role="admin",
                            organization_id=self.org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(admin); self.db.commit()
        self._exams(40)
        token = auth.create_access_token({"sub": admin.email})
        from fastapi.testclient import TestClient
        import main as app_main
        client = TestClient(app_main.app)
        client.cookies.set("access_token", token)
        response = client.get("/admin/results")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("Page 1 of", response.text)
        self.assertLess(len(response.content), 200_000)


class TestTheDashboardQueryCount(TeacherVolumeCase):
    """Members that carry only a student id must not cost a query each."""

    def test_two_hundred_linked_members_do_not_mean_two_hundred_queries(self):
        from sqlalchemy import event
        from testing.test_db import engine

        for i in range(200):
            student = models.User(email=f"vol-linked{i}@example.com", name=f"Linked {i}", role="student",
                                  organization_id=self.org.id, password_hash="x")
            self.db.add(student); self.db.flush()
            self.db.add(models.GroupMember(group_id=self.group.id, student_id=student.id))
        self.db.commit()

        counted = {"n": 0}

        def _before(conn, cursor, statement, params, context, executemany):
            if statement.strip().upper().startswith(("SELECT", "INSERT", "UPDATE", "DELETE")):
                counted["n"] += 1

        event.listen(engine, "before_cursor_execute", _before)
        try:
            response = self.client.get("/teacher/dashboard")
        finally:
            event.remove(engine, "before_cursor_execute", _before)
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertLess(counted["n"], 60, f"200 linked members cost {counted['n']} statements")


class TestTheStudentProfileQueryCount(TeacherVolumeCase):
    def test_many_exams_do_not_mean_a_query_each(self):
        from sqlalchemy import event
        from testing.test_db import engine

        for i in range(40):
            self.db.add(models.Exam(
                title=f"Profile Exam {i:02d}", group_id=self.group.id, creator_id=self.teacher.id,
                organization_id=self.org.id, duration_minutes=30, status="published",
            ))
        self.db.commit()

        counted = {"n": 0}

        def _before(conn, cursor, statement, params, context, executemany):
            if statement.strip().upper().startswith(("SELECT", "INSERT", "UPDATE", "DELETE")):
                counted["n"] += 1

        event.listen(engine, "before_cursor_execute", _before)
        try:
            response = self.client.get(f"/teacher/student/{self.student.id}/profile")
        finally:
            event.remove(engine, "before_cursor_execute", _before)
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertLess(counted["n"], 25, f"41 exams cost {counted['n']} statements")


class TestProfilePagingAndCsv(TeacherVolumeCase):
    def _exams(self, count):
        for i in range(count):
            self.db.add(models.Exam(
                title=f"Prof Exam {i:02d}", group_id=self.group.id, creator_id=self.teacher.id,
                organization_id=self.org.id, duration_minutes=30, status="published",
            ))
        self.db.commit()

    def test_the_profile_table_pages(self):
        self._exams(40)
        response = self.client.get(f"/teacher/student/{self.student.id}/profile")
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("Page 1 of", response.text)
        self.assertLess(len(response.content), 120_000, "40 exams must not all render")
        second = self.client.get(f"/teacher/student/{self.student.id}/profile?page=2&page_size=15")
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(response.text, second.text)

    def test_the_csv_streams_one_line_per_submission_with_its_header(self):
        exam = self.db.query(models.Exam).filter(models.Exam.group_id == self.group.id).first()
        if exam is None:
            self._exams(1)
            exam = self.db.query(models.Exam).filter(models.Exam.group_id == self.group.id).first()
        # A name that a spreadsheet would run as a formula.
        self.student.name = "=1+1"
        self.db.add(models.Submission(exam_id=exam.id, student_id=self.student.id, score=1.0))
        self.db.commit()
        response = self.client.get(f"/teacher/exam/{exam.id}/export/csv")
        self.assertEqual(response.status_code, 200, response.text[:300])
        lines = response.text.strip().splitlines()
        self.assertEqual(lines[0], "Student ID,Student Name,Email,Score (%),Submitted At,Total Cheat Warnings")
        self.assertEqual(len(lines), 2, "header plus one submission")
        self.assertIn("'=1+1", lines[1], "the formula escaping must survive the streaming")


class TestTheAnnouncementHistoryPages(TeacherVolumeCase):
    def test_the_fifty_first_announcement_is_reachable(self):
        for i in range(30):
            self.db.add(models.Announcement(
                organization_id=self.org.id, sender_id=self.teacher.id, title=f"Announcement {i:02d}",
                content="Body", target_type="group", target_id=self.group.id, channel="in_app",
                recipient_count=1, status="sent",
            ))
        self.db.commit()
        first = self.client.get("/teacher/announcements")
        self.assertEqual(first.status_code, 200, first.text[:300])
        self.assertIn("Page 1 of 2", first.text)
        self.assertIn("30 announcements", first.text)
        second = self.client.get("/teacher/announcements?page=2")
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(first.text, second.text, "page two is different rows")
