"""
testing/test_phase28_audit_and_uploads.py
-----------------------------------------
1. Teacher-side changes are audited. Exam create, exam delete, cheat-flag review
   and group bulk import used to write no audit row at all, while the admin API
   wrote one per change.
2. The admin user bulk import rejects an oversized file, a non-CSV filename and
   an undecodable file with a 400, and a malformed row with a row error instead
   of a 500.
"""
import os
os.environ["TESTING"] = "1"

import io
import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import models, auth
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


def _exam_payload(group_id, title="Audited Exam"):
    now = utc_now()
    return {
        "title": title, "group_id": group_id, "duration_minutes": 30,
        "passing_marks": 1, "default_marks": 1, "timer_type": "overall",
        "start_time": (now + timedelta(minutes=1)).isoformat(),
        "end_time": (now + timedelta(minutes=31)).isoformat(),
        "questions": [{"text": "Q", "marks": 1,
                       "options": [{"text": "A", "is_correct": True},
                                   {"text": "B", "is_correct": False}]}],
    }


class TestTeacherAuditCoverage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Audit Org", slug="audit-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="audit-teacher@example.com", name="Audit Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.admin = models.User(email="audit-admin@example.com", name="Audit Admin", role="org_admin",
                                 organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="audit-student@example.com", name="Audit Student", role="student",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, self.admin, self.student]); self.db.commit()
        self.group = models.Group(name="Audit Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(self.group); self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_email=self.student.email,
                                       student_id=self.student.id))
        now = utc_now()
        self.exam = models.Exam(title="Flagged Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=org.id, start_time=now - timedelta(minutes=5),
                                end_time=now + timedelta(minutes=55), passing_marks=2, default_marks=2,
                                duration_minutes=60)
        self.db.add(self.exam); self.db.flush()
        q = models.Question(exam_id=self.exam.id, text="Q", marks=2); self.db.add(q); self.db.flush()
        self.db.add(models.Option(question_id=q.id, text="A", is_correct=True))
        self.flag = models.CheatFlag(exam_id=self.exam.id, student_id=self.student.id,
                                     description="tab", severity="medium")
        self.db.add(self.flag); self.db.commit()
        self.t = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.teacher.email})}"}
        self.a = {"Authorization": f"Bearer {auth.create_access_token({'sub': self.admin.email})}"}

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _audit(self, action):
        return self.db.query(models.AuditLog).filter_by(action=action).all()

    def test_exam_create_is_audited(self):
        response = self.client.post("/teacher/api/create_exam", json=_exam_payload(self.group.id), headers=self.t)
        self.assertEqual(response.status_code, 200, response.text)
        rows = self._audit("teacher.exam.create")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].actor_id, self.teacher.id)
        self.assertEqual(rows[0].organization_id, self.teacher.organization_id)

    def test_exam_delete_is_audited(self):
        exam_id = self.exam.id
        response = self.client.post(f"/teacher/exam/{exam_id}/delete", headers=self.t, follow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        rows = self._audit("teacher.exam.delete")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].entity_id, str(exam_id))

    def test_flag_review_is_audited(self):
        response = self.client.post(f"/teacher/exam/{self.exam.id}/flag/{self.flag.id}/review",
                                    data={"review_decision": "dismiss", "reviewer_notes": "ok"},
                                    headers=self.t, follow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        rows = self._audit("teacher.flag.review")
        self.assertEqual(len(rows), 1)
        self.assertIn("dismiss", rows[0].metadata_json or "")

    def test_bulk_import_is_audited(self):
        response = self.client.post(f"/teacher/api/group/{self.group.id}/bulk_import",
                                    data={"csv_text": "email,name\nnewbie@example.com,New Bie"},
                                    headers=self.t)
        self.assertEqual(response.status_code, 200, response.text)
        rows = self._audit("teacher.group.bulk_import")
        self.assertEqual(len(rows), 1)
        self.assertIn("imported", rows[0].metadata_json or "")


class TestAdminImportUploadLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Upload Org", slug="upload-org")
        self.db.add(org); self.db.commit()
        admin = models.User(email="upload-admin@example.com", name="Upload Admin", role="org_admin",
                            organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(admin); self.db.commit()
        self.a = {"Authorization": f"Bearer {auth.create_access_token({'sub': admin.email})}"}

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_oversized_file_is_rejected_with_400(self):
        big = b"email,name\n" + b"x" * (6 * 1024 * 1024)
        response = self.client.post("/api/v1/admin/users/bulk-import", headers=self.a,
                                    files={"file": ("big.csv", big, "text/csv")})
        self.assertEqual(response.status_code, 400)
        self.assertIn("limit", response.json()["detail"].lower())

    def test_non_csv_filename_is_rejected_with_400(self):
        response = self.client.post("/api/v1/admin/users/bulk-import", headers=self.a,
                                    files={"file": ("users.exe", b"email,name\na@b.com,AB", "application/octet-stream")})
        self.assertEqual(response.status_code, 400)
        self.assertIn(".csv", response.json()["detail"])

    def test_undecodable_file_is_rejected_with_400(self):
        response = self.client.post("/api/v1/admin/users/bulk-import", headers=self.a,
                                    files={"file": ("bad.csv", bytes(range(128, 256)) * 10, "text/csv")})
        self.assertEqual(response.status_code, 400)

    def test_row_without_a_name_gets_one_from_the_email(self):
        response = self.client.post("/api/v1/admin/users/bulk-import", headers=self.a,
                                    data={"csv_text": "email,name,role\n  Nameless.Person@Example.com  ,,teacher"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["successful_imports"], 1, body)
        user = self.db.query(models.User).filter_by(email="nameless.person@example.com").first()
        self.assertIsNotNone(user)
        self.assertEqual(user.name, "Nameless Person")

    def test_malformed_row_reports_an_error_instead_of_500(self):
        response = self.client.post("/api/v1/admin/users/bulk-import", headers=self.a,
                                    data={"csv_text": "email,name\nbrokenrowwithoutcolumns"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["successful_imports"], 0)
        self.assertEqual(body["failed_imports"], 1)


if __name__ == "__main__":
    unittest.main()
