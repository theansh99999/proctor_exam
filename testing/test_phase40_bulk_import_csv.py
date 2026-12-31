"""
testing/test_phase40_bulk_import_csv.py
---------------------------------------
The CSV a teacher actually has.

Measured against a real server before the fix: Excel's "CSV UTF-8" export (which
starts with a BOM) was rejected outright, a cp1252 file lost its accented letters
silently ("Jose Munoz"), and a semicolon-delimited file - what Excel writes on
many Windows locales - was rejected with a header error that did not explain why.
"""
import os
os.environ["TESTING"] = "1"

import unittest

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TestBulkImportCsv(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Csv Org", slug="csv-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="csv-import-teacher@example.com", name="CSV Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        other = models.User(email="csv-import-other@example.com", name="Other Teacher", role="teacher",
                            organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([self.teacher, other]); self.db.commit()
        self.group = models.Group(name="CSV Import Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(self.group); self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _upload(self, blob, filename="students.csv"):
        return self.client.post(
            f"/teacher/api/group/{self.group.id}/bulk_import",
            headers={"Authorization": f"Bearer {self.token}"},
            files={"file": (filename, blob, "text/csv")},
        )

    def _students(self):
        self.db.expire_all()
        return {u.email: u.name for u in self.db.query(models.User).filter(models.User.role == "student").all()}

    def test_excel_utf8_export_with_a_bom_is_accepted(self):
        response = self._upload(b"\xef\xbb\xbfemail,name\nbom@example.com,Bom One\n")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["imported"], 1)
        self.assertIn("bom@example.com", self._students())

    def test_cp1252_accents_are_preserved(self):
        response = self._upload("email,name\ncp@example.com,Jos\xe9 Mu\xf1oz\n".encode("cp1252"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._students().get("cp@example.com"), "Jos\u00e9 Mu\u00f1oz")

    def test_semicolon_delimited_file_is_accepted(self):
        response = self._upload(b"email;name\nsemi@example.com;Semi One\n")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["imported"], 1)

    def test_single_column_file_says_why(self):
        response = self._upload(b"email\nsomeone@example.com\nnot-an-email-row\n")
        # A one-column file is still a valid header with email: it imports the
        # good row and reports the bad one rather than failing the whole file.
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["imported"], 1)
        self.assertEqual(body["failed"], 1)
        self.assertEqual(body["errors"][0]["row"], 3)

    def test_a_file_without_an_email_header_is_rejected_clearly(self):
        response = self._upload(b"student,full name\nx@example.com,Some Body\n")
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.json()["detail"])

    def test_rows_are_reported_with_numbers_and_reasons(self):
        response = self._upload(
            b"email,name\nnot-an-email,Bad\ncsv-import-other@example.com,Teacher\n"
            b"ok@example.com,Ok One\nok@example.com,Duplicate\n"
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["imported"], 1)
        self.assertEqual(body["already_members"], 1)
        self.assertEqual(body["failed"], 2)
        reasons = {e["row"]: e["reason"] for e in body["errors"]}
        self.assertEqual(reasons[2], "Invalid or missing email address.")
        self.assertIn("non-student", reasons[3])


if __name__ == "__main__":
    unittest.main()
