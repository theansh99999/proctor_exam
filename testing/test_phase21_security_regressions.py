"""
testing/test_phase21_security_regressions.py
--------------------------------------------
Stored XSS through JSON embedded in a <script> block.

Group names, exam titles and question text are user-controlled. They used to be
embedded with json.dumps and |safe, which leaves "</script>" intact: a name
could close the script element and run markup for the next teacher who opened
the page. These tests pin the escaping and the fact that the JSON still parses
as data.
"""
import os
os.environ["TESTING"] = "1"

import json
import unittest
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from time_utils import utc_now
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal

PAYLOAD = "</script><script>alert('xss')</script>"


class TestScriptJsonEscaping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="XSS Org", slug="xss-org")
        self.db.add(self.org)
        self.db.commit()
        self.teacher = models.User(email="xss-teacher@example.com", name="XSS Teacher", role="teacher",
                                   organization_id=self.org.id,
                                   password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher)
        self.db.commit()
        self.group = models.Group(name=PAYLOAD, teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        now = utc_now()
        self.exam = models.Exam(title=PAYLOAD, group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, start_time=now, end_time=now,
                                passing_marks=1.0, default_marks=1.0, duration_minutes=60)
        self.db.add(self.exam)
        self.db.commit()
        self.question = models.Question(exam_id=self.exam.id, text=PAYLOAD, marks=1.0)
        self.db.add(self.question)
        self.db.flush()
        self.db.add(models.Option(question_id=self.question.id, text="A", is_correct=True))
        self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_announcement_island_does_not_allow_a_script_breakout(self):
        response = self.client.get("/teacher/announcements",
                                   headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertNotIn(PAYLOAD, response.text)
        self.assertIn("\\u003c/script\\u003e", response.text)

    def test_exam_settings_island_is_still_data(self):
        response = self.client.get(f"/teacher/exam/{self.exam.id}/settings",
                                   headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertNotIn(PAYLOAD, response.text)

        start = response.text.find("let questions = ")
        self.assertGreater(start, 0)
        raw = response.text[start + len("let questions = "):]
        raw = raw[:raw.find("];") + 1]
        parsed = json.loads(raw)
        self.assertIsInstance(parsed, list)
        self.assertEqual(parsed[0]["text"], PAYLOAD)


if __name__ == "__main__":
    unittest.main()
