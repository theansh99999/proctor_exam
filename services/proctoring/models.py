"""
services/proctoring/models.py
-----------------------------
The tables the proctoring service owns.

proctoring_sessions - one row per candidate attempt, holding the live view the
teacher monitor needs (status, integrity score, risk level, counters).
proctoring_events   - one row per proctoring event, including the ones the
policy filtered out, so an examiner can see everything that happened.

There are deliberately no foreign keys to core tables: the service reads the
candidate and exam identity as plain integers so the tables can move to their
own database later without a rewrite. Nothing here is ever deleted.
"""
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from database import Base


class ProctoringSession(Base):
    __tablename__ = "proctoring_sessions"

    __table_args__ = (
        UniqueConstraint("exam_id", "student_id", "attempt_number", name="uq_proctoring_session_attempt"),
        Index("ix_proctoring_sessions_exam_status", "exam_id", "status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, nullable=False, index=True)
    student_id = Column(Integer, nullable=False, index=True)
    attempt_number = Column(Integer, default=1, nullable=False)

    # Link back to the core exam_sessions row while both tables live in the
    # same database. Plain integer, no FK, so the service can be split later.
    exam_session_id = Column(Integer, nullable=True, index=True)

    status = Column(String, default="in_progress", index=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    overall_deadline = Column(DateTime(timezone=True), nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    current_question_index = Column(Integer, default=1)

    integrity_score = Column(Float, default=100.0)
    risk_level = Column(String, default="low", index=True)
    proctoring_status = Column(String, default="normal", index=True)

    event_count = Column(Integer, default=0)
    valid_event_count = Column(Integer, default=0)
    last_event_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=True)


class ProctoringEvent(Base):
    __tablename__ = "proctoring_events"

    __table_args__ = (
        Index("ix_proctoring_events_exam_time", "exam_id", "occurred_at"),
        Index("ix_proctoring_events_student_time", "student_id", "occurred_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, nullable=False, index=True)
    student_id = Column(Integer, nullable=False, index=True)
    exam_session_id = Column(Integer, nullable=True, index=True)
    proctoring_session_id = Column(Integer, nullable=True, index=True)

    event_type = Column(String, nullable=False, index=True)
    severity = Column(String, default="medium", index=True)
    description = Column(String, nullable=True)
    event_metadata = Column(Text, nullable=True)  # JSON string, same shape as cheat_flags

    validation_status = Column(String, default="valid", index=True)
    is_resolved = Column(Boolean, default=False)

    review_decision = Column(String, nullable=True, index=True)
    reviewer_notes = Column(Text, nullable=True)
    reviewed_by = Column(Integer, nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    occurred_at = Column(DateTime(timezone=True), nullable=True, index=True)
    recorded_at = Column(DateTime(timezone=True), nullable=True)

    # Idempotency link to the core cheat_flags row this event mirrors.
    legacy_flag_id = Column(Integer, nullable=True, unique=True, index=True)

    source = Column(String, default="api")
