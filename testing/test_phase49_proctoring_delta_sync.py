"""
testing/test_phase49_proctoring_delta_sync.py
---------------------------------------------
The live snapshot sync only touches candidates that changed.

live-status re-synced every core session on every poll: at 10,000 candidates
that was 1.7 s per call, so the endpoint cost more than the page it served. The
sync now asks the database which snapshots are missing or out of date and reads
only those.

The trap this guards: the comparison must treat a null on the core row as "no
change" (a null never overwrites the snapshot), otherwise the snapshot's own
defaults - question index 1, proctoring status "normal" - differ from a core
null for ever and every row looks stale.
"""
import os
os.environ["TESTING"] = "1"

import unittest
from datetime import timedelta

import auth, models
from services.proctoring import store
from services.proctoring.models import ProctoringSession
from testing.test_db import init_test_db, TestingSessionLocal
from time_utils import utc_now


class TestDeltaSync(unittest.TestCase):
    def setUp(self):
        init_test_db()
        self.db = TestingSessionLocal()
        now = utc_now()
        org = models.Organization(name="Sync Org", slug="sync-org")
        self.db.add(org); self.db.commit()
        teacher = models.User(email="sync-t@example.com", name="Sync T", role="teacher",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        student = models.User(email="sync-s@example.com", name="Sync S", role="student",
                              organization_id=org.id, password_hash=auth.get_password_hash("Pass123!"))
        self.db.add_all([teacher, student]); self.db.commit()
        group = models.Group(name="Sync Group", teacher_id=teacher.id, organization_id=org.id)
        self.db.add(group); self.db.commit()
        self.exam = models.Exam(title="Sync Exam", group_id=group.id, creator_id=teacher.id,
                                organization_id=org.id, start_time=now - timedelta(minutes=10),
                                end_time=now + timedelta(hours=1), duration_minutes=60,
                                passing_marks=1, default_marks=1, timer_type="overall")
        self.db.add(self.exam); self.db.commit()
        self.sessions = []
        for i in range(3):
            row = models.ExamSession(exam_id=self.exam.id, student_id=student.id + i if i else student.id,
                                     attempt_number=1, status="in_progress",
                                     started_at=now - timedelta(minutes=5),
                                     overall_deadline=now + timedelta(minutes=55),
                                     integrity_score=90, risk_level="low")
            # one candidate per session so the (student, attempt) key stays unique
            if i:
                other = models.User(email=f"sync-s{i}@example.com", name=f"Sync S{i}", role="student",
                                    organization_id=org.id, password_hash="x")
                self.db.add(other); self.db.commit()
                row.student_id = other.id
            self.db.add(row)
            self.sessions.append(row)
        self.db.commit()
        self.student = student

    def tearDown(self):
        self.db.close()

    def _snapshots(self):
        return self.db.query(ProctoringSession).filter(ProctoringSession.exam_id == self.exam.id).all()

    def test_first_sync_creates_every_snapshot(self):
        rows = store.sync_sessions_from_core(self.db, self.exam.id)
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(self._snapshots()), 3)

    def test_second_sync_touches_nothing(self):
        store.sync_sessions_from_core(self.db, self.exam.id)
        again = store.sync_sessions_from_core(self.db, self.exam.id)
        self.assertEqual(again, [], "an unchanged exam must not be re-synced row by row")

    def test_a_changed_session_is_picked_up(self):
        store.sync_sessions_from_core(self.db, self.exam.id)
        core = self.sessions[0]
        core.status = "submitted"
        self.db.commit()
        rows = store.sync_sessions_from_core(self.db, self.exam.id)
        self.assertEqual(len(rows), 1, "only the changed candidate should be read")
        snapshot = (
            self.db.query(ProctoringSession)
            .filter(ProctoringSession.exam_id == self.exam.id,
                    ProctoringSession.student_id == core.student_id)
            .first()
        )
        self.db.refresh(snapshot)
        self.assertEqual(snapshot.status, "submitted")

    def test_null_on_the_core_row_does_not_keep_a_row_stale(self):
        store.sync_sessions_from_core(self.db, self.exam.id)
        # The seeded core rows carry a null question index and proctoring status
        # while the snapshot defaults are set; that must not look like a change.
        for _ in range(3):
            self.assertEqual(store.sync_sessions_from_core(self.db, self.exam.id), [])


if __name__ == "__main__":
    unittest.main()
