"""
testing/test_phase39_attempt_integrity.py
-----------------------------------------
Integrity is scored per attempt.

Seen in a real browser: a candidate on a fresh attempt showed "Integrity: 9%" on
the teacher's live monitor after a single tab switch, because the score was
computed from every flag the exam and student had ever produced. A second
attempt therefore started pre-poisoned, and the auto-submit thresholds read the
same history.
"""
import os
os.environ["TESTING"] = "1"

import asyncio
import unittest
from datetime import timedelta

import auth, models
from testing.test_db import init_test_db, cleanup_test_db, TestingSessionLocal
from modules.proctoring.service import ProctoringService, flags_for_attempt
from modules.proctoring.schemas import ProctoringEventIngest
from time_utils import utc_now


class TestAttemptScopedIntegrity(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        org = models.Organization(name="Integrity Org", slug="integrity-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="integ-teacher@example.com", name="Integrity Teacher", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.student = models.User(email="integ-student@example.com", name="Integrity Student", role="student",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([teacher, self.student]); self.db.commit()
        group = models.Group(name="Integrity Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.db.add(models.GroupMember(group_id=group.id, student_email=self.student.email, student_id=self.student.id))
        now = utc_now()
        self.exam = models.Exam(title="Integrity Exam", group_id=group.id, creator_id=teacher.id, organization_id=org.id,
                                start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=1),
                                passing_marks=1, default_marks=1, duration_minutes=60)
        self.db.add(self.exam); self.db.commit()
        question = models.Question(exam_id=self.exam.id, text="Q", marks=1, question_type="single_choice")
        self.db.add(question); self.db.commit()
        self.db.add(models.Option(question_id=question.id, text="A", is_correct=True))
        self.db.commit()

        # attempt 1, finished, with a pile of violations against it
        self.first = models.ExamSession(exam_id=self.exam.id, student_id=self.student.id, attempt_number=1,
                                        status="submitted", started_at=now - timedelta(minutes=90),
                                        overall_deadline=now - timedelta(minutes=30), submitted_at=now - timedelta(minutes=35))
        self.db.add(self.first); self.db.commit()
        for _ in range(6):
            self.db.add(models.CheatFlag(exam_id=self.exam.id, student_id=self.student.id,
                                         exam_session_id=self.first.id, event_type="tab_switch",
                                         severity="critical", description="attempt 1 violation",
                                         validation_status="valid", is_resolved=False, review_decision="unreviewed"))
        self.db.commit()
        # attempt 2, live
        self.second = models.ExamSession(exam_id=self.exam.id, student_id=self.student.id, attempt_number=2,
                                         status="in_progress", started_at=now,
                                         overall_deadline=now + timedelta(minutes=55))
        self.db.add(self.second); self.db.commit()

    def tearDown(self):
        self.db.close()
        cleanup_test_db()

    def test_the_flag_query_is_scoped_to_the_attempt(self):
        first = flags_for_attempt(self.db, self.exam.id, self.student.id, self.first.id)
        second = flags_for_attempt(self.db, self.exam.id, self.student.id, self.second.id)
        self.assertEqual(len(first), 6)
        self.assertEqual(len(second), 0)

    def test_a_new_attempt_is_not_scored_from_the_previous_one(self):
        asyncio.run(ProctoringService.ingest_event(
            self.db, self.student,
            ProctoringEventIngest(exam_id=self.exam.id, event_type="tab_switch", description="attempt 2 violation"),
        ))
        self.db.expire_all()
        second = self.db.query(models.ExamSession).filter_by(id=self.second.id).first()
        self.assertGreater(second.integrity_score, 50.0,
                           "a fresh attempt must not inherit the previous attempt's score")
        self.assertNotEqual(second.integrity_score, 9.0)


if __name__ == "__main__":
    unittest.main()
