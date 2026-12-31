"""
testing/test_phase15_org_head_results.py
----------------------------------------
The organization head's results view (/admin/results).

What it must do:
1. An organization head sees every teacher's assessments in their own
   organization, with candidate, pass and fail counts.
2. Another organization's assessments never appear.
3. A teacher-level user (teacher or HR) is refused: this is the head's view.
4. The teacher filter narrows the table to one teacher.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from time_utils import utc_now
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TestOrgHeadResults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()

        self.org = models.Organization(name="Head Org", slug="head-org")
        self.other_org = models.Organization(name="Other Org", slug="other-org-2")
        self.db.add_all([self.org, self.other_org])
        self.db.commit()

        def make_user(email, name, role, org_id):
            user = models.User(
                email=email, name=name, role=role, organization_id=org_id,
                password_hash=auth.get_password_hash("Pass123!"),
            )
            self.db.add(user)
            self.db.commit()
            return user

        self.head = make_user("head2@example.com", "Org Head", "org_admin", self.org.id)
        self.teacher = make_user("teacher2@example.com", "Teacher One", "teacher", self.org.id)
        self.hr = make_user("hr2@example.com", "HR Person", "hr", self.org.id)
        self.student = make_user("student2@example.com", "Candidate One", "student", self.org.id)
        self.outsider = make_user("teacher3@example.com", "Outside Teacher", "teacher", self.other_org.id)

        self.group = models.Group(name="Cohort A", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.other_group = models.Group(name="Cohort B", teacher_id=self.outsider.id, organization_id=self.other_org.id)
        self.db.add_all([self.group, self.other_group])
        self.db.commit()

        now = utc_now()
        self.exam = models.Exam(
            title="Head Visible Exam", group_id=self.group.id, creator_id=self.teacher.id,
            organization_id=self.org.id, start_time=now, end_time=now, passing_marks=5.0, default_marks=1.0,
        )
        self.hidden_exam = models.Exam(
            title="Other Org Exam", group_id=self.other_group.id, creator_id=self.outsider.id,
            organization_id=self.other_org.id, start_time=now, end_time=now, passing_marks=5.0, default_marks=1.0,
        )
        self.db.add_all([self.exam, self.hidden_exam])
        self.db.commit()

        self.db.add(models.Submission(exam_id=self.exam.id, student_id=self.student.id, score=8.0))
        self.db.commit()

        self.head_token = auth.create_access_token({"sub": self.head.email})
        self.teacher_token = auth.create_access_token({"sub": self.teacher.email})
        self.hr_token = auth.create_access_token({"sub": self.hr.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_head_sees_their_organization_results(self):
        response = self.client.get("/admin/results", headers={"Authorization": f"Bearer {self.head_token}"})
        self.assertEqual(response.status_code, 200, response.text[:200])
        body = response.text
        self.assertIn("Head Visible Exam", body)
        self.assertIn("Teacher One", body)
        self.assertNotIn("Other Org Exam", body)
        self.assertIn("Assessment Results", body)

    def test_pass_and_fail_counts_use_the_exam_pass_mark(self):
        response = self.client.get("/admin/results", headers={"Authorization": f"Bearer {self.head_token}"})
        body = response.text
        # One candidate scored 8 against a pass mark of 5.
        self.assertIn("bg-success-subtle text-success\">1<", body)
        self.assertIn("bg-danger-subtle text-danger\">0<", body)

    def test_teacher_level_roles_are_refused(self):
        for token in (self.teacher_token, self.hr_token):
            response = self.client.get("/admin/results", headers={"Authorization": f"Bearer {token}"})
            self.assertEqual(response.status_code, 403)

    def test_teacher_filter_narrows_the_table(self):
        response = self.client.get(
            f"/admin/results?teacher_id={self.outsider.id}",
            headers={"Authorization": f"Bearer {self.head_token}"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Head Visible Exam", response.text)


if __name__ == "__main__":
    unittest.main()
