"""
testing/test_phase64_force_end.py
---------------------------------
A teacher can end a candidate's attempt, and it behaves.

There was no such action: a candidate whose connection died mid-exam could only
wait for the deadline. `POST /teacher/exam/{id}/student/{id}/end_attempt`
finalizes the in-progress session through the same path an auto-submit uses -
one submission, graded as it stands - writes an audit row, and answers the
candidate with a message that says the examiner ended it.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

import auth, models
from testing.test_db import init_test_db, TestingSessionLocal
from time_utils import utc_now


class ForceEndCase(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        self.org = models.Organization(name="End Org", slug="end-org")
        self.other_org = models.Organization(name="Other Org", slug="other-org")
        self.db.add_all([self.org, self.other_org]); self.db.commit()
        self.teacher = self._user("end-t@example.com", "teacher", self.org)
        self.stranger = self._user("end-stranger@example.com", "teacher", self.other_org)
        self.student = self._user("end-s@example.com", "student", self.org)
        self.outsider = self._user("end-outsider@example.com", "student", self.other_org)
        self.group = models.Group(name="End Group", teacher_id=self.teacher.id, organization_id=self.org.id)
        self.db.add(self.group); self.db.commit()
        self.db.add(models.GroupMember(group_id=self.group.id, student_id=self.student.id,
                                       student_email=self.student.email))
        now = utc_now()
        self.exam = models.Exam(title="End Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=self.org.id, duration_minutes=30, status="active",
                                start_time=now - timedelta(minutes=5), end_time=now + timedelta(minutes=25),
                                default_marks=1.0, passing_marks=1.0)
        self.db.add(self.exam); self.db.commit(); self.db.refresh(self.exam)
        self.question = models.Question(exam_id=self.exam.id, text="Q?", marks=1.0, question_type="mcq")
        self.db.add(self.question); self.db.flush()
        self.right = models.Option(question_id=self.question.id, text="Right", is_correct=True)
        self.db.add(self.right); self.db.add(models.Option(question_id=self.question.id, text="Wrong", is_correct=False))
        self.db.commit()
        from fastapi.testclient import TestClient
        import main as app_main
        self.client = TestClient(app_main.app)

    def tearDown(self):
        self.db.close()

    def _user(self, email, role, org):
        user = models.User(email=email, name=email.split("@")[0], role=role, organization_id=org.id,
                           password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(user); self.db.commit(); self.db.refresh(user)
        return user

    def _as(self, user):
        token = auth.create_access_token({"sub": user.email})
        self.client.cookies.set("access_token", token)
        # The bearer header makes the JSON calls skip the CSRF middleware the
        # same way the real page's patched fetch does with its token.
        self.client.headers.update({"Authorization": f"Bearer {token}"})
        return self.client

    def _start_attempt(self, student=None):
        student = student or self.student
        session = models.ExamSession(exam_id=self.exam.id, student_id=student.id, attempt_number=1,
                                     status="in_progress", started_at=utc_now(),
                                     overall_deadline=utc_now() + timedelta(minutes=25))
        self.db.add(session); self.db.commit(); self.db.refresh(session)
        return session

    def test_ending_an_attempt_finalizes_it_once_and_grades_it(self):
        session = self._start_attempt()
        # Answers live on the per-question session; that is what finalizing reads.
        self.db.add(models.QuestionSession(exam_session_id=session.id, question_id=self.question.id,
                                           selected_option_id=self.right.id))
        self.db.commit()
        response = self._as(self.teacher).post(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/end_attempt", follow_redirects=False)
        self.assertEqual(response.status_code, 302, response.text[:200])

        self.db.expire_all()
        submissions = self.db.query(models.Submission).filter_by(
            exam_id=self.exam.id, student_id=self.student.id).all()
        self.assertEqual(len(submissions), 1, "exactly one submission")
        self.assertEqual(submissions[0].score, 1.0, "graded as it stood")
        refreshed = self.db.query(models.ExamSession).filter_by(id=session.id).first()
        self.assertEqual(refreshed.status, "completed")
        self.assertEqual(refreshed.submission_type, "force_end")

        audit = self.db.query(models.AuditLog).filter_by(action="exam.attempt.force_end").all()
        self.assertEqual(len(audit), 1, "one audit row for the ending")

    def test_ending_twice_does_not_create_a_second_submission(self):
        self._start_attempt()
        self._as(self.teacher).post(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/end_attempt", follow_redirects=False)
        second = self._as(self.teacher).post(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/end_attempt", follow_redirects=False)
        self.assertEqual(second.status_code, 302)
        self.db.expire_all()
        self.assertEqual(
            self.db.query(models.Submission).filter_by(exam_id=self.exam.id, student_id=self.student.id).count(), 1)

    def test_the_candidate_is_told_the_examiner_ended_it(self):
        self._start_attempt()
        self._as(self.teacher).post(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/end_attempt", follow_redirects=False)
        # The candidate's page tries to save one more answer.
        response = self._as(self.student).post(
            f"/student/api/exam/{self.exam.id}/save_question_answer",
            json={"question_id": self.question.id, "selected_option_id": self.right.id})
        self.assertEqual(response.status_code, 400)
        self.assertIn("examiner ended", response.json()["detail"])

    def test_the_report_renders_afterwards(self):
        self._start_attempt()
        self._as(self.teacher).post(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/end_attempt", follow_redirects=False)
        report = self._as(self.teacher).get(f"/teacher/exam/{self.exam.id}/student/{self.student.id}/report")
        self.assertEqual(report.status_code, 200, report.text[:300])

    def test_another_organizations_teacher_cannot_end_it(self):
        self._start_attempt()
        response = self._as(self.stranger).post(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/end_attempt", follow_redirects=False)
        self.assertEqual(response.status_code, 403)
        self.db.expire_all()
        session = self.db.query(models.ExamSession).filter_by(exam_id=self.exam.id).first()
        self.assertEqual(session.status, "in_progress", "the attempt is untouched")

    def test_a_candidate_outside_the_exam_cannot_be_ended(self):
        # No session, no membership: not this teacher's candidate to end.

        response = self._as(self.teacher).post(
            f"/teacher/exam/{self.exam.id}/student/{self.outsider.id}/end_attempt", follow_redirects=False)
        self.assertEqual(response.status_code, 404)

    def test_a_sitting_candidate_who_left_the_group_can_still_be_ended(self):
        # Seen live: the monitor listed an in-progress attempt whose student was
        # no longer in the exam's group, and "End attempt" answered
        # "Candidate not found for this assessment". A candidate who is sitting
        # the exam must always be endable; the ownership check already stops
        # another teacher from touching the exam.
        self.db.query(models.GroupMember).filter(
            models.GroupMember.student_id == self.student.id).delete()
        self.db.commit()
        self._start_attempt()

        response = self._as(self.teacher).post(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/end_attempt", follow_redirects=False)

        self.assertEqual(response.status_code, 302)
        self.assertIn("Attempt+ended", response.headers.get("location", ""))
        self.db.expire_all()
        subs = self.db.query(models.Submission).filter(
            models.Submission.exam_id == self.exam.id,
            models.Submission.student_id == self.student.id).all()
        self.assertEqual(1, len(subs))

    def test_ending_an_attempt_that_does_not_exist_says_so(self):
        response = self._as(self.teacher).post(
            f"/teacher/exam/{self.exam.id}/student/{self.student.id}/end_attempt", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("No+attempt+in+progress", response.headers.get("location", ""))


if __name__ == "__main__":
    unittest.main()
