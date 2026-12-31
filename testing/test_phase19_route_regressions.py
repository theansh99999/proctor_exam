"""
testing/test_phase19_route_regressions.py
-----------------------------------------
Regression tests for pages that returned 500 in the route sweep:

1. Teacher dashboard: exam start/end times come back naive from SQLite and aware
   from PostgreSQL. The status badges must render on both.
2. Flags page: the integrity score line used a Jinja test that does not exist
   ("is not None" instead of "is not none").
3. Blueprints API: the router passed filters the service did not accept.
4. Activity monitoring: the integration failure query joined through a
   relationship that does not exist, and looked for a status value the model
   never writes, so the panel always showed zero failures.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import datetime, timezone
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from time_utils import utc_now
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal


class TestRouteRegressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Regression Org", slug="regression-org")
        self.db.add(self.org)
        self.db.commit()

        def user(email, name, role):
            u = models.User(email=email, name=name, role=role, organization_id=self.org.id,
                            password_hash=auth.get_password_hash("Pass123!"), is_active=True)
            self.db.add(u)
            self.db.commit()
            return u

        self.head = user("reg-head@example.com", "Reg Head", "org_admin")
        self.teacher = user("reg-teacher@example.com", "Reg Teacher", "teacher")
        self.student = user("reg-student@example.com", "Reg Student", "student")

        self.group = models.Group(name="Reg Cohort", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_email=self.student.email,
                                       student_id=self.student.id))
        self.db.commit()

        now = utc_now()
        self.exam = models.Exam(
            title="Regression Exam", group_id=self.group.id, creator_id=self.teacher.id,
            organization_id=self.org.id, start_time=now, end_time=now,
            passing_marks=5.0, default_marks=2.0, duration_minutes=60,
        )
        self.db.add(self.exam)
        self.db.commit()
        question = models.Question(exam_id=self.exam.id, text="Q1", marks=2.0)
        self.db.add(question)
        self.db.commit()
        self.db.add(models.Option(question_id=question.id, text="A", is_correct=True))
        self.db.commit()

        self.session_row = models.ExamSession(
            exam_id=self.exam.id, student_id=self.student.id, attempt_number=1,
            status="in_progress", started_at=now, overall_deadline=now,
        )
        self.db.add(self.session_row)
        self.db.commit()
        self.db.add(models.CheatFlag(exam_id=self.exam.id, student_id=self.student.id,
                                      exam_session_id=self.session_row.id, description="Tab switched",
                                      event_type="tab_switch", severity="medium"))
        self.db.commit()

        self.teacher_token = auth.create_access_token({"sub": self.teacher.email})
        self.head_token = auth.create_access_token({"sub": self.head.email})
        self.student_token = auth.create_access_token({"sub": self.student.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_teacher_dashboard_renders_with_naive_timestamps(self):
        # SQLite hands back naive datetimes; the page must not compare them
        # directly against an aware "now".
        response = self.client.get("/teacher/dashboard",
                                   headers={"Authorization": f"Bearer {self.teacher_token}"})
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("Regression Exam", response.text)

    def test_flags_page_renders(self):
        response = self.client.get(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/flags",
            headers={"Authorization": f"Bearer {self.teacher_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn("Integrity Score", response.text)

    def test_blueprints_endpoint_accepts_its_filters(self):
        response = self.client.get(
            "/api/v1/assessments/blueprints?assessment_type=academic&include_archived=false",
            headers={"Authorization": f"Bearer {self.teacher_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertTrue(response.json()["success"])

    def test_activity_monitoring_renders_and_counts_failed_integrations(self):
        self.db.add(models.IntegrationLog(
            integration_name="servicenow", organization_id=self.org.id, operation="sync_results",
            status="failed", error_details="timeout", created_at=utc_now(),
        ))
        self.db.commit()

        page = self.client.get("/admin/activity", headers={"Authorization": f"Bearer {self.head_token}"})
        self.assertEqual(page.status_code, 200, page.text[:300])

        api = self.client.get("/api/v1/admin/activity", headers={"Authorization": f"Bearer {self.head_token}"})
        self.assertEqual(api.status_code, 200, api.text[:300])
        self.assertEqual(api.json()["integration_failures_summary"]["total_count"], 1)

    def test_teacher_cannot_read_activity_monitoring(self):
        response = self.client.get("/api/v1/admin/activity",
                                   headers={"Authorization": f"Bearer {self.teacher_token}"})
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
