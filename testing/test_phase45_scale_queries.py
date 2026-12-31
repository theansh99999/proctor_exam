"""
testing/test_phase45_scale_queries.py
-------------------------------------
Query counts stay flat as a cohort grows.

Measured at 10,000 submissions / 100,000 flags (cycle 44):
- GET /teacher/exam/{id}/export/csv took 22.5 s: one CheatFlag count and one
  User lazy load per row.
- GET /api/v1/proctoring/assessments/{id}/live-status took 12.8 s: one SELECT
  plus one flush per core exam session, then one refresh per row.

Both now issue a fixed number of statements. These tests assert the invariance
directly, so a per-row query cannot come back without a failure here.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

from sqlalchemy import event

from fastapi.testclient import TestClient

import auth, models
from main import app
from testing.test_db import init_test_db, TestingSessionLocal, engine
from time_utils import utc_now


class QueryCounter:
    """Count statements issued while inside the context."""

    def __init__(self):
        self.statements = []

    def __enter__(self):
        self.statements = []
        event.listen(engine, "before_cursor_execute", self._record)
        return self

    def _record(self, conn, cursor, statement, parameters, context, executemany):
        self.statements.append(statement)

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._record)
        return False

    def selects(self):
        return [s for s in self.statements if s.strip().lower().startswith("select")]


class TestScaleQueryCounts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Scale Org", slug="scale-org")
        self.db.add(org); self.db.commit()
        self.teacher = models.User(email="scale-teacher@example.com", name="Scale Teacher", role="teacher",
                                   organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add(self.teacher); self.db.commit()
        self.group = models.Group(name="Scale Group", teacher_id=self.teacher.id, organization_id=org.id)
        self.db.add(self.group); self.db.commit()
        self.exam = models.Exam(title="Scale Exam", group_id=self.group.id, creator_id=self.teacher.id,
                                organization_id=org.id, start_time=now - timedelta(minutes=5),
                                end_time=now + timedelta(hours=1), duration_minutes=60,
                                passing_marks=1, default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        self.token = auth.create_access_token({"sub": self.teacher.email})
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def tearDown(self):
        self.db.close()

    def _add_candidates(self, count, start_at=0):
        now = utc_now()
        for i in range(start_at, start_at + count):
            student = models.User(email=f"scale{i}@example.com", name=f"Scale {i}", role="student",
                                  organization_id=self.teacher.organization_id,
                                  password_hash="x")
            self.db.add(student); self.db.commit()
            self.db.add(models.GroupMember(group_id=self.group.id, student_email=student.email,
                                           student_id=student.id))
            self.db.add(models.Submission(exam_id=self.exam.id, student_id=student.id, score=1.0,
                                          submitted_at=now))
            session_row = models.ExamSession(exam_id=self.exam.id, student_id=student.id, attempt_number=1,
                                             status="submitted", started_at=now - timedelta(minutes=30),
                                             overall_deadline=now, submitted_at=now, score=1.0,
                                             integrity_score=90, risk_level="low")
            self.db.add(session_row)
            self.db.commit()
            for _ in range(3):
                self.db.add(models.CheatFlag(exam_id=self.exam.id, student_id=student.id,
                                             exam_session_id=session_row.id, event_type="tab_switch",
                                             severity="medium", description="tab switched",
                                             validation_status="valid", is_resolved=False,
                                             review_decision="unreviewed", timestamp=now))
            self.db.commit()

    def _export_queries(self):
        with QueryCounter() as counter:
            response = self.client.get(f"/teacher/exam/{self.exam.id}/export/csv", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return counter

    def _live_status_queries(self):
        with QueryCounter() as counter:
            response = self.client.get(
                f"/api/v1/proctoring/assessments/{self.exam.id}/live-status", headers=self.headers
            )
        self.assertEqual(response.status_code, 200)
        return counter

    # ── CSV export ────────────────────────────────────────────────────────────
    def test_csv_export_query_count_does_not_grow_with_submissions(self):
        self._add_candidates(2)
        small = len(self._export_queries().statements)

        self._add_candidates(8, start_at=2)
        large = len(self._export_queries().statements)

        self.assertEqual(
            small, large,
            f"export issued {small} statements for 2 submissions but {large} for 10: "
            f"a per-row query is back",
        )

    def test_csv_export_still_reports_the_right_warning_counts(self):
        self._add_candidates(3)
        response = self.client.get(f"/teacher/exam/{self.exam.id}/export/csv", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        lines = [line for line in response.text.splitlines() if line.strip()]
        self.assertEqual(lines[0].split(",")[-1], "Total Cheat Warnings")
        for line in lines[1:]:
            self.assertEqual(line.split(",")[-1], "3", f"wrong warning count in row: {line}")
        self.assertEqual(len(lines) - 1, 3)

    # ── live-status ───────────────────────────────────────────────────────────
    def test_live_status_query_count_does_not_grow_with_candidates(self):
        # Warm up first: the policy row and the first snapshot are created once,
        # and those one-time statements would otherwise be counted as growth.
        self._live_status_queries()

        self._add_candidates(2)
        small = len(self._live_status_queries().selects())

        self._add_candidates(8, start_at=2)
        large = len(self._live_status_queries().selects())

        self.assertEqual(
            small, large,
            f"live-status issued {small} SELECTs for 2 candidates but {large} for 10: "
            f"a per-candidate query is back",
        )

    def test_live_status_lists_every_candidate_and_is_idempotent(self):
        self._add_candidates(4)
        first = self._live_status_queries()  # syncs the snapshot
        response = self.client.get(
            f"/api/v1/proctoring/assessments/{self.exam.id}/live-status", headers=self.headers
        )
        payload = response.json()
        self.assertEqual(payload["total_candidates"], 4)
        self.assertEqual(len(payload["active_candidates"]), 4)
        # A second call must not duplicate the mirror rows.
        self.assertEqual(
            self.db.query(models.ExamSession).filter(models.ExamSession.exam_id == self.exam.id).count(), 4
        )
        from services.proctoring.models import ProctoringSession
        self.assertEqual(
            self.db.query(ProctoringSession).filter(ProctoringSession.exam_id == self.exam.id).count(), 4
        )
        self.assertGreater(len(first.selects()), 0)


if __name__ == "__main__":
    unittest.main()
