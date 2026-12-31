"""
testing/test_phase44_tenancy_sweep.py
-------------------------------------
Cross-organization access, swept over every route that takes an id.

Found this way, as an org_admin of one organization:
- GET /api/v1/assessments/{id}/proctoring-policy returned another org's policy
- GET /api/v1/proctoring/sessions/{id}/events returned another org's candidate
  events, including the candidate's name
- GET /api/v1/assessments/{id}/sections answered for another org's assessment
- POST /api/v1/evaluation/sessions/{id}/evaluate re-graded another org's attempt
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from time_utils import utc_now


class TestCrossOrgAccess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        self.ids = {}
        for tag in ("alpha", "beta"):
            org = models.Organization(name=f"{tag} Org", slug=f"{tag}-org")
            self.db.add(org); self.db.commit()
            admin = models.User(email=f"admin-{tag}@example.com", name=f"{tag} Admin", role="org_admin",
                                organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
            teacher = models.User(email=f"teacher-{tag}@example.com", name=f"{tag} Teacher", role="teacher",
                                  organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
            student = models.User(email=f"student-{tag}@example.com", name=f"{tag} Student", role="student",
                                  organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
            self.db.add_all([admin, teacher, student]); self.db.commit()
            group = models.Group(name=f"{tag} Group", teacher_id=teacher.id, organization_id=org.id)
            self.db.add(group); self.db.commit()
            self.db.add(models.GroupMember(group_id=group.id, student_email=student.email, student_id=student.id))
            exam = models.Exam(title=f"{tag} Exam", group_id=group.id, creator_id=teacher.id, organization_id=org.id,
                               start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
                               duration_minutes=60, passing_marks=1, default_marks=1, timer_type="overall")
            self.db.add(exam); self.db.commit()
            question = models.Question(exam_id=exam.id, text="Q", marks=1, question_type="single_choice")
            self.db.add(question); self.db.commit()
            option = models.Option(question_id=question.id, text="A", is_correct=True)
            self.db.add(option); self.db.commit()
            session_row = models.ExamSession(exam_id=exam.id, student_id=student.id, attempt_number=1,
                                             status="submitted", started_at=now - timedelta(minutes=30),
                                             overall_deadline=now, submitted_at=now)
            self.db.add(session_row); self.db.commit()
            self.db.add(models.StudentAnswer(exam_session_id=session_row.id, question_id=question.id,
                                             selected_option_id=option.id, is_correct=True, marks_awarded=1,
                                             evaluation_status="evaluated"))
            flag = models.CheatFlag(exam_id=exam.id, student_id=student.id, exam_session_id=session_row.id,
                                    event_type="tab_switch", severity="medium", description="tab",
                                    validation_status="valid", is_resolved=False, review_decision="unreviewed")
            self.db.add(flag); self.db.commit()
            self.ids[tag] = {"admin": admin, "exam": exam.id, "session": session_row.id, "group": group.id,
                             "student": student.id}
        self.token = auth.create_access_token({"sub": "admin-alpha@example.com"})
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def _get(self, path):
        return self.client.get(path, headers=self.headers)

    def test_another_orgs_proctoring_policy_is_refused(self):
        response = self._get(f"/api/v1/assessments/{self.ids['beta']['exam']}/proctoring-policy")
        self.assertEqual(response.status_code, 403, response.text)

    def test_another_orgs_proctoring_events_are_refused(self):
        response = self._get(f"/api/v1/proctoring/sessions/{self.ids['beta']['session']}/events")
        self.assertEqual(response.status_code, 403, response.text)
        self.assertNotIn("beta Student", response.text)

    def test_another_orgs_sections_are_refused(self):
        response = self._get(f"/api/v1/assessments/{self.ids['beta']['exam']}/sections")
        self.assertEqual(response.status_code, 403, response.text)

    def test_another_orgs_attempt_cannot_be_re_evaluated(self):
        response = self.client.post(f"/api/v1/evaluation/sessions/{self.ids['beta']['session']}/evaluate",
                                    headers=self.headers, json={})
        self.assertEqual(response.status_code, 403, response.text)

    def test_the_same_org_still_works(self):
        response = self._get(f"/api/v1/assessments/{self.ids['alpha']['exam']}/proctoring-policy")
        self.assertEqual(response.status_code, 200, response.text)


if __name__ == "__main__":
    unittest.main()
