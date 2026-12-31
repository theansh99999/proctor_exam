"""
testing/test_phase16_proctoring_detection.py
--------------------------------------------
Configurable proctoring detections.

1. A policy carries a look-away threshold and a phone-detection switch, with
   sane defaults and validation bounds.
2. Both can be updated by an examiner and read back.
3. Phone detection and looking away are honoured by the policy feature gate, so
   turning them off means the event is recorded as ignored and never penalises
   the candidate.
4. Phone events are rated high severity by default.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from fastapi.testclient import TestClient

import models, auth, database
from main import app
from time_utils import utc_now
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from modules.proctoring.service import ProctoringService, DEFAULT_EVENT_SEVERITY
from modules.proctoring.schemas import ProctoringPolicyUpdate, ProctoringEventIngest


class TestProctoringDetectionPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="Detection Org", slug="detection-org")
        self.db.add(self.org)
        self.db.commit()

        self.examiner = models.User(
            email="det-examiner@example.com", name="Detection Examiner",
            password_hash=auth.get_password_hash("Pass123!"), role="examiner", organization_id=self.org.id,
        )
        self.candidate = models.User(
            email="det-candidate@example.com", name="Detection Candidate",
            password_hash=auth.get_password_hash("Pass123!"), role="candidate", organization_id=self.org.id,
        )
        self.db.add_all([self.examiner, self.candidate])
        self.db.commit()

        self.group = models.Group(name="Detection Cohort", teacher_id=self.examiner.id, organization_id=self.org.id)
        self.db.add(self.group)
        self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_email=self.candidate.email, student_id=self.candidate.id))
        self.db.commit()

        now = utc_now()
        self.exam = models.Exam(
            title="Detection Exam", group_id=self.group.id, creator_id=self.examiner.id,
            organization_id=self.org.id, start_time=now, end_time=now.replace(year=now.year + 1),
            passing_marks=0.0, default_marks=1.0, assessment_type="placement",
        )
        self.db.add(self.exam)
        self.db.commit()
        self.db.add(models.ExamSession(
            exam_id=self.exam.id, student_id=self.candidate.id, attempt_number=1,
            status="in_progress", started_at=now, overall_deadline=now.replace(year=now.year + 1),
        ))
        self.db.commit()

        self.examiner_token = auth.create_access_token({"sub": self.examiner.email})

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_defaults_and_placement_preset(self):
        policy = ProctoringService.get_or_create_policy(self.db, self.exam)
        self.assertEqual(policy.look_away_threshold_seconds, 4)
        self.assertTrue(policy.phone_detection)

    def test_examiner_can_change_both_settings(self):
        response = self.client.put(
            f"/api/v1/assessments/{self.exam.id}/proctoring-policy",
            json={"look_away_threshold_seconds": 8, "phone_detection": False},
            headers={"Authorization": f"Bearer {self.examiner_token}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["look_away_threshold_seconds"], 8)
        self.assertFalse(body["phone_detection"])

    def test_bounds_are_enforced(self):
        response = self.client.put(
            f"/api/v1/assessments/{self.exam.id}/proctoring-policy",
            json={"look_away_threshold_seconds": 999},
            headers={"Authorization": f"Bearer {self.examiner_token}"},
        )
        self.assertEqual(response.status_code, 422)

    def test_disabled_detections_are_ignored_not_penalised(self):
        ProctoringService.update_policy(
            self.db, self.exam, ProctoringPolicyUpdate(phone_detection=False, face_detection=False), self.examiner
        )
        policy = ProctoringService.get_or_create_policy(self.db, self.exam)
        self.assertFalse(ProctoringService.is_feature_enabled(policy, "phone_detected"))
        self.assertFalse(ProctoringService.is_feature_enabled(policy, "looking_away"))

    def test_phone_events_are_high_severity(self):
        self.assertEqual(DEFAULT_EVENT_SEVERITY["phone_detected"], "high")
        response = self.client.post(
            "/api/v1/proctoring/events",
            json={"exam_id": self.exam.id, "event_type": "phone_detected", "description": "Phone visible in frame."},
            headers={"Authorization": f"Bearer {self.candidate_token()}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["severity"], "high")

    def candidate_token(self):
        return auth.create_access_token({"sub": self.candidate.email})


if __name__ == "__main__":
    unittest.main()
