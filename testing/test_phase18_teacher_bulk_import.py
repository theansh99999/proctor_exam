"""
testing/test_phase18_teacher_bulk_import.py
-------------------------------------------
Bulk student import at teacher level.

The organization admin could already import users; a teacher could only add one
student at a time. This pins down the teacher-scoped version:

1. A teacher imports several students into their own group from CSV.
2. Students that already exist are reused, and an existing membership is not
   duplicated.
3. A bad row is reported and does not stop the good rows.
4. Another teacher cannot import into a group they do not own.
5. The group page offers the control.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TestTeacherBulkImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Import Org", slug="import-org")
        self.db.add(self.org)
        self.db.commit()

        def user(email, name, role):
            u = models.User(email=email, name=name, role=role, organization_id=self.org.id,
                            password_hash=auth.get_password_hash("Pass123!"))
            self.db.add(u)
            self.db.commit()
            return u

        self.teacher = user("bulk-teacher@example.com", "Bulk Teacher", "teacher")
        self.other_teacher = user("bulk-other@example.com", "Other Teacher", "teacher")
        self.existing = user("existing-student@example.com", "Existing Student", "student")

        self.group = models.Group(name="Bulk Cohort", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.other_group = models.Group(name="Other Cohort", teacher_id=self.other_teacher.id, organization_id=self.org.id)
        self.db.add_all([self.group, self.other_group])
        self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_id=self.existing.id,
                                       student_email=self.existing.email))
        self.db.commit()

        self.teacher_token = auth.create_access_token({"sub": self.teacher.email})
        self.other_token = auth.create_access_token({"sub": self.other_teacher.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _import(self, token, csv_text, group_id=None):
        return self.client.post(
            f"/teacher/api/group/{group_id or self.group.id}/bulk_import",
            data={"csv_text": csv_text},
            headers={"Authorization": f"Bearer {token}"},
        )

    def test_teacher_imports_students_from_csv(self):
        response = self._import(
            self.teacher_token,
            "email,name\nasha@example.com,Asha Patel\nravi@example.com,Ravi Kumar\n",
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["imported"], 2)
        self.assertEqual(body["failed"], 0)

        members = self.db.query(models.GroupMember).filter_by(group_id=self.group.id).all()
        emails = {m.student_email for m in members}
        self.assertIn("asha@example.com", emails)
        self.assertIn("ravi@example.com", emails)

        created = self.db.query(models.User).filter_by(email="asha@example.com").first()
        self.assertIsNotNone(created)
        self.assertEqual(created.role, "student")

    def test_existing_student_and_membership_are_not_duplicated(self):
        response = self._import(
            self.teacher_token,
            "email\nExisting-Student@example.com\nnew-student@example.com\n",
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["imported"], 1)
        self.assertEqual(body["already_members"], 1)
        existing_memberships = self.db.query(models.GroupMember).filter_by(
            group_id=self.group.id, student_email="existing-student@example.com"
        ).count()
        self.assertEqual(existing_memberships, 1)

    def test_bad_row_is_reported_without_stopping_the_rest(self):
        response = self._import(
            self.teacher_token,
            "email\nnot-an-email\ngood@example.com\n",
        )
        body = response.json()
        self.assertEqual(body["imported"], 1)
        self.assertEqual(body["failed"], 1)
        self.assertEqual(len(body["errors"]), 1)
        self.assertEqual(body["errors"][0]["row"], 2)

    def test_another_teacher_cannot_import_into_this_group(self):
        response = self._import(self.other_token, "email\nintruder@example.com\n")
        self.assertEqual(response.status_code, 403)

    def test_group_page_offers_the_bulk_control(self):
        response = self.client.get(
            f"/teacher/group/{self.group.id}",
            headers={"Authorization": f"Bearer {self.teacher_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertIn("Bulk add students", response.text)
        self.assertIn(f"/teacher/api/group/{self.group.id}/bulk_import", response.text)


if __name__ == "__main__":
    unittest.main()
