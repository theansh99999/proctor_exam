from fastapi import APIRouter, Request, Depends, Form, File, UploadFile, BackgroundTasks, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, joinedload
from typing import Optional
import models, database, auth, email_service

from time_utils import utc_now, to_utc
from core.templates import templates
from modules.assessments.service import AssessmentService
from modules.assessments.schemas import AssessmentOut
from modules.questions.service import QuestionBankService
from core.submissions import latest_submission
from core.config import APP_BASE_URL
from core.rbac import normalize_role, PlatformRole, can_access_org

router = APIRouter(prefix="/teacher", tags=["Teacher Dashboard"])

def _my_groups(db, user):
    """The groups this teacher owns."""
    return db.query(models.Group).filter(models.Group.teacher_id == user.id).all()


def _my_group_ids(db, user):
    return [g.id for g in _my_groups(db, user)]


def _owned_group(db, group_id, user):
    """The group if this teacher owns it, else None."""
    return db.query(models.Group).filter(
        models.Group.id == group_id, models.Group.teacher_id == user.id
    ).first()


def _owned_exam(db, exam_id, user, allow_creator=False):
    """The exam if this teacher owns it, else None.

    Ownership means the exam's group belongs to the teacher; an exam with no
    group falls back to its creator. This is the one place that rule lives - it
    used to be copied into eight handlers, and one copy missing a condition is
    how the cross-tenant bugs in cycles 11 and 15 happened.
    """
    exam = db.query(models.Exam).filter(models.Exam.id == exam_id).first()
    if exam is None:
        return None
    if allow_creator and exam.creator_id == user.id:
        return exam
    if exam.group is not None and exam.group.teacher_id == user.id:
        return exam
    return None


def _require_owned_exam(db, exam_id, user, status_code=403, detail="Not authorized", allow_creator=False):
    """The exam, or an HTTPException with the status each caller already used."""
    exam = _owned_exam(db, exam_id, user, allow_creator=allow_creator)
    if exam is None:
        raise HTTPException(status_code=status_code, detail=detail)
    return exam


def _notify_assigned_candidates(db, exam, members):
    """In-app "you have an assessment" notification for every member of the group.

    Mirrors the announcement path (one notification per recipient) and passes an
    idempotency key per recipient so a retried request, or the same exam being
    announced twice, cannot produce duplicate rows.
    """
    from modules.notifications.service import NotificationService

    when = to_utc(exam.start_time)
    window = when.strftime("%d %b %Y, %H:%M UTC") if when else "soon"
    sent = 0
    for member in members:
        recipient = None
        if getattr(member, "student_id", None):
            recipient = db.query(models.User).filter_by(id=member.student_id).first()
        if recipient is None and getattr(member, "student_email", None):
            recipient = db.query(models.User).filter_by(email=member.student_email).first()
        if recipient is None:
            continue
        NotificationService.send_notification(
            db,
            recipient_id=recipient.id,
            category="candidate",
            event_type="assessment_assigned",
            title=f"New assessment: {exam.title}",
            message=f"{exam.title} opens {window} and runs for {exam.duration_minutes} minutes.",
            organization_id=exam.organization_id,
            channels=["in_app"],
            action_url=f"/student/instructions/{exam.id}",
            idempotency_key=f"assessment-assigned:{exam.id}:{recipient.id}",
            event_metadata={"exam_id": exam.id, "category": "candidate",
                            "event_type": "assessment_assigned"},
        )
        sent += 1
    return sent


def _audit(db, current_user, action, entity_type, entity_id=None, request=None, metadata=None):
    """Record a teacher action in the audit log.

    Teacher-side changes used to leave no trace at all while the admin API wrote
    one row per change. Failures are swallowed: an audit write must never break
    the action the teacher asked for.
    """
    try:
        from modules.admin.service import AdminService
        ip_address = None
        if request is not None and getattr(request, "client", None):
            ip_address = request.client.host
        AdminService.log_audit(
            db=db,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            actor_id=current_user.id,
            org_id=current_user.organization_id,
            ip_address=ip_address,
            metadata=metadata,
        )
    except Exception:
        import logging
        logging.getLogger("examproctor.audit").warning(
            "Could not write audit entry %s for teacher %s", action, getattr(current_user, "id", None)
        )





# ── Helper Function for Score Calculation ──────────────────────────────────────

def _servicenow_export_state(db: Session, exam, provider_name: str = "servicenow") -> dict:
    """What the ServiceNow export of this assessment looks like right now.

    The export is API-only, so a teacher had no way to see that it failed or to
    retry it. This reads the sync records behind it: nothing exported yet, all
    exported, some exported (a partial run), or nothing exported because the
    provider refused.
    """
    result_ids = [
        row[0] for row in db.query(models.ExamResult.id).filter(models.ExamResult.exam_id == exam.id).all()
    ]
    records = db.query(models.SyncRecord).filter(
        models.SyncRecord.integration_name == provider_name,
        or_(
            and_(models.SyncRecord.entity_type == "assessment", models.SyncRecord.entity_id == exam.id),
            and_(models.SyncRecord.entity_type == "result",
                 models.SyncRecord.entity_id.in_(result_ids or [0])),
        ),
    ).all()

    synced = [r for r in records if r.status == "synced"]
    failed = [r for r in records if r.status == "failed"]
    if not records:
        state = "never_synced"
    elif failed and synced:
        state = "partial"
    elif failed:
        state = "failed"
    else:
        state = "synced"

    last_error = None
    for record in failed:
        if record.last_error:
            last_error = record.last_error
            break

    return {
        "state": state,
        "synced": len(synced),
        "failed": len(failed),
        "total": len(records),
        "failed_ids": [r.id for r in failed],
        "last_error": (last_error or "")[:300],
    }


def _student_in_exam_scope(db, exam, student) -> bool:
    """Is this candidate one of the exam's candidates?

    The teacher already owns the exam; this stops a teacher ending an attempt for
    a candidate who was never assigned to it.
    """
    group_ids = []
    if getattr(exam, "group_id", None):
        group_ids.append(exam.group_id)
    for assignment in db.query(models.AssessmentAssignment).filter(
        models.AssessmentAssignment.assessment_id == exam.id,
        models.AssessmentAssignment.group_id.isnot(None),
    ).all():
        group_ids.append(assignment.group_id)

    if group_ids:
        member = db.query(models.GroupMember).filter(
            models.GroupMember.group_id.in_(group_ids),
            or_(
                models.GroupMember.student_id == student.id,
                models.GroupMember.student_email == student.email,
            ),
        ).first()
        if member is not None:
            return True

    direct = db.query(models.AssessmentAssignment).filter(
        models.AssessmentAssignment.assessment_id == exam.id,
        models.AssessmentAssignment.candidate_id == student.id,
    ).first()
    if direct is not None:
        return True

    # A candidate who already has a session or a submission for this exam is in
    # scope by definition.
    has_session = db.query(models.ExamSession).filter(
        models.ExamSession.exam_id == exam.id,
        models.ExamSession.student_id == student.id,
    ).first()
    return has_session is not None


def is_open_now(exam, now) -> bool:
    """Is the exam open at `now`? A missing bound is not a closed exam."""
    from time_utils import to_utc

    st = to_utc(exam.start_time)
    et = to_utc(exam.end_time)
    if st is not None and now < st:
        return False
    if et is not None and now > et:
        return False
    return True


def _page_window(page: int, total_pages: int, span: int = 2):
    """Page numbers to render, with None standing for an ellipsis.

    Bounded on purpose: a 1,000-page cohort must not put 1,000 links in the page.
    """
    if total_pages <= 1:
        return []
    wanted = {1, total_pages}
    wanted.update(range(max(1, page - span), min(total_pages, page + span) + 1))
    numbers = sorted(n for n in wanted if 1 <= n <= total_pages)
    window = []
    previous = 0
    for n in numbers:
        if previous and n - previous > 1:
            window.append(None)
        window.append(n)
        previous = n
    return window


def calculate_exam_max_marks(questions: list, default_marks: float) -> float:

    """

    Calculate maximum possible marks for an exam given questions.



    Args:

        questions: List of Question objects

        default_marks: Default marks per question if not specified



    Returns:

        Total maximum marks possible (minimum 1 if no marks found)

    """

    max_m = sum((q.marks if q.marks is not None else default_marks) for q in questions)

    return max_m if max_m > 0 else 1



@router.get("/dashboard", response_class=HTMLResponse)

def dashboard(request: Request, students_page: int = 1, students_page_size: int = Query(5, ge=1, le=200), students_q: str = "", exams_page: int = 1, exams_page_size: int = Query(9, ge=1, le=200), db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    groups = _my_groups(db, current_user)

    group_ids = [g.id for g in groups]



    # Pre-calculate student counts for each group in one grouped query instead
    # of one count per group.

    member_counts = dict(
        db.query(models.GroupMember.group_id, func.count(models.GroupMember.id))
        .filter(models.GroupMember.group_id.in_([g.id for g in groups] or [0]))
        .group_by(models.GroupMember.group_id)
        .all()
    )

    for g in groups:

        g.student_count = member_counts.get(g.id, 0)

    group_ids = [g.id for g in groups]

    exams = db.query(models.Exam).filter(models.Exam.group_id.in_(group_ids)).all() if group_ids else []



    # Calculate Stats

    now = utc_now()

    active_count = len([e for e in exams if is_open_now(e, now)])



    # Counted in the database. GroupMember.email falls back to the student
    # relationship when the email column is empty, so building a set of emails in
    # Python was one query per member: 10,002 statements and 3.9 s on this page
    # for a 10,000-member group whose rows carry only a student id.
    if group_ids:

        total_students = int(
            db.query(
                func.count(func.distinct(func.coalesce(models.GroupMember.student_email, models.User.email)))
            )
            .outerjoin(models.User, models.User.id == models.GroupMember.student_id)
            .filter(models.GroupMember.group_id.in_(group_ids))
            .scalar()
            or 0
        )

    else:

        total_students = 0



    # BATCH LOAD: Fetch all questions for all exams in 1 query instead of N queries

    exam_ids = [e.id for e in exams]

    all_questions = db.query(models.Question).filter(models.Question.exam_id.in_(exam_ids)).all() if exam_ids else []



    # Group questions by exam_id

    questions_by_exam = {}

    for q in all_questions:

        if q.exam_id not in questions_by_exam:

            questions_by_exam[q.exam_id] = []

        questions_by_exam[q.exam_id].append(q)



    # Calculate max marks per exam (using helper function)

    exam_max_map = {}

    for e in exams:

        questions = questions_by_exam.get(e.id, [])

        exam_max_map[e.id] = calculate_exam_max_marks(questions, e.default_marks)



    exam_ids = [e.id for e in exams]

    # The statistics are aggregates, so ask the database for them: one grouped
    # query instead of loading every submission (with its candidate) into
    # Python. At 10,000 submissions this page used to pull 10,000 ORM rows.
    score_rows = (
        db.query(
            models.Submission.exam_id,
            models.Submission.student_id,
            func.count(models.Submission.id),
            func.sum(models.Submission.score),
        )
        .filter(models.Submission.exam_id.in_(exam_ids))
        .group_by(models.Submission.exam_id, models.Submission.student_id)
        .all()
        if exam_ids else []
    )

    total_submissions = sum(row[2] for row in score_rows)

    total_percentage = sum(
        (float(row[3] or 0) / (exam_max_map.get(row[0]) or 1)) * 100 * row[2] for row in score_rows
    )

    avg_score = round(total_percentage / total_submissions, 2) if total_submissions else 0



    # Active Exams Detailed Tracking

    active_exams_data = []

    # Counts for the live exams in two grouped queries rather than two per exam.
    active_exam_ids = [e.id for e in exams if is_open_now(e, now)]
    active_group_ids = list({e.group_id for e in exams if e.id in active_exam_ids and e.group_id})
    active_assigned = dict(
        db.query(models.GroupMember.group_id, func.count(models.GroupMember.id))
        .filter(models.GroupMember.group_id.in_(active_group_ids or [0]))
        .group_by(models.GroupMember.group_id)
        .all()
    )
    active_violations = dict(
        db.query(models.CheatFlag.exam_id, func.count(models.CheatFlag.id))
        .filter(models.CheatFlag.exam_id.in_(active_exam_ids or [0]))
        .group_by(models.CheatFlag.exam_id)
        .all()
    )

    for e in exams:

        if is_open_now(e, now):

            assigned_count = active_assigned.get(e.group_id, 0)

            violation_count = active_violations.get(e.id, 0)



            active_exams_data.append({

                "exam": e,

                "assigned_count": assigned_count,

                "violation_count": violation_count

            })



    # Analytics Data. passing_marks is RAW MARKS (not percentage), so the
    # comparison happens in SQL against the exam row.

    pass_count = (
        db.query(func.count(models.Submission.id))
        .join(models.Exam, models.Exam.id == models.Submission.exam_id)
        .filter(
            models.Submission.exam_id.in_(exam_ids),
            models.Submission.score >= func.coalesce(models.Exam.passing_marks, 0),
        )
        .scalar()
        if exam_ids else 0
    ) or 0

    fail_count = total_submissions - pass_count



    exam_labels = []

    exam_averages = []

    scores_by_exam = {}

    for exam_id, _student_id, count, total in score_rows:

        entry = scores_by_exam.setdefault(exam_id, [0, 0.0])

        entry[0] += count

        entry[1] += float(total or 0)

    for e in exams:

        entry = scores_by_exam.get(e.id)

        if entry and entry[0]:

            trunc_title = e.title[:15] + "..." if len(e.title) > 15 else e.title

            exam_labels.append(trunc_title)

            avg_pct = (entry[1] / (exam_max_map.get(e.id) or 1)) * 100 / entry[0]

            exam_averages.append(round(avg_pct, 2))



    # Student Performance Insights: aggregate per candidate, then read the names
    # of the six that are actually shown.

    per_student = {}

    for exam_id, student_id, count, total in score_rows:

        pct = (float(total or 0) / (exam_max_map.get(exam_id) or 1)) * 100 / count

        entry = per_student.setdefault(student_id, [0, 0.0])

        entry[0] += count

        entry[1] += pct * count

    student_averages = [
        {"student_id": student_id, "avg": round(total / count, 2) if count else 0}
        for student_id, (count, total) in per_student.items()
    ]

    student_averages.sort(key=lambda x: x["avg"], reverse=True)

    top_performers = student_averages[:3]

    low_scorers = list(reversed(student_averages[-3:])) if len(student_averages) > 3 else []

    shown_ids = [row["student_id"] for row in top_performers + low_scorers]

    names = {
        user.id: user.name
        for user in db.query(models.User).filter(models.User.id.in_(shown_ids or [0])).all()
    } if shown_ids else {}

    for row in top_performers + low_scorers:

        row["name"] = names.get(row["student_id"], "Unknown candidate")



    # ---------------------------

    # Global Alerts & Notifications

    # ---------------------------

    recent_alerts = []



    # Recent Cheat Flags

    if group_ids:

        recent_flags = db.query(models.CheatFlag).join(models.Exam).filter(models.Exam.group_id.in_(group_ids), models.CheatFlag.is_resolved.is_(False)).order_by(models.CheatFlag.timestamp.desc()).limit(5).all()

        for f in recent_flags:

            f_time = to_utc(f.timestamp)

            recent_alerts.append({

                "type": "flag",

                "bg_color": "bg-danger",

                "message": f"{f.student.name} triggered violation in '{f.exam.title}': {f.description}",

                "time": f_time.strftime('%I:%M %p Today' if f_time.date() == now.date() else '%b %d, %I:%M %p'),

                "timestamp": f_time

            })



    recent_alerts.sort(key=lambda x: x["timestamp"], reverse=True)

    # Only this teacher's own students: the query used to return every student on
    # the platform, across every organization (and made the page large for no
    # reason). Membership of one of the teacher's groups is the same rule the
    # student profile page enforces.
    # One page of students, not the whole roster: the browser used to receive
    # every student and hide all but five. The page size matches what the list
    # showed before (itemsPerPage in the template), so the list looks the same.
    students_page_size = max(1, min(int(students_page_size or 5), 100))

    students_q = (students_q or "").strip()

    if group_ids:

        # Join on the foreign key, not on the email string: the string join over
        # a 10,000-member group took 1.7 s. Rows created from an email only
        # (student_id still null) fall back to the email match.
        students_query = (
            db.query(models.User)
            .join(models.GroupMember, or_(
                models.GroupMember.student_id == models.User.id,
                and_(
                    models.GroupMember.student_id.is_(None),
                    models.GroupMember.student_email == models.User.email,
                ),
            ))
            .filter(
                models.User.role == "student",
                models.User.organization_id == current_user.organization_id,
                models.GroupMember.group_id.in_(group_ids),
            )
        )

        if students_q:

            pattern = f"%{students_q}%"

            students_query = students_query.filter(
                or_(models.User.name.ilike(pattern), models.User.email.ilike(pattern))
            )

        students_total = students_query.distinct().count()

        students_total_pages = max(1, (students_total + students_page_size - 1) // students_page_size)

        students_page = max(1, min(int(students_page or 1), students_total_pages))

        all_students = (
            students_query.distinct()
            .order_by(models.User.id.desc())
            .offset((students_page - 1) * students_page_size)
            .limit(students_page_size)
            .all()
        )

    else:

        students_total = 0

        students_total_pages = 1

        students_page = 1

        all_students = []



    # The exam repository is the list that grows with the program: it is paged,
    # while every count above it still covers all of the teacher's exams.
    total_exams = len(exams)

    exams_page_size = max(1, min(int(exams_page_size or 9), 100))

    exams_total_pages = max(1, (total_exams + exams_page_size - 1) // exams_page_size)

    exams_page = max(1, min(int(exams_page or 1), exams_total_pages))

    exams_page_rows = exams[(exams_page - 1) * exams_page_size: exams_page * exams_page_size]

    return templates.TemplateResponse(request=request, name="teacher/dashboard.html", context={

        "user": current_user,

        "groups": groups,

        "exams": exams_page_rows,

        "exams_page": exams_page,

        "exams_page_size": exams_page_size,

        "exams_total_pages": exams_total_pages,

        "exams_page_window": _page_window(exams_page, exams_total_pages),

        "total_exams": total_exams,

        "total_students": total_students,

        "active_count": active_count,

        "avg_score": avg_score,

        "now": now,

        "active_exams_data": active_exams_data,

        "pass_count": pass_count,

        "fail_count": fail_count,

        "exam_labels": exam_labels,

        "exam_averages": exam_averages,

        "top_performers": top_performers,

        "low_scorers": low_scorers,

        "recent_alerts": recent_alerts,

        "all_students": all_students,

        "students_page": students_page,

        "students_page_size": students_page_size,

        "students_total": students_total,

        "students_total_pages": students_total_pages,

        "students_page_window": _page_window(students_page, students_total_pages),

        "students_q": students_q

    })



@router.get("/assessments", response_class=HTMLResponse)

def view_assessments(

    request: Request,

    search: Optional[str] = None,

    assessment_type: Optional[str] = None,

    status: Optional[str] = None,

    sort_by: str = "start_time",

    sort_order: str = "desc",

    page: int = 1,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    limit = 10

    # A hand-typed or scripted ?page=0 used to reach SQL as a negative OFFSET,
    # which Postgres rejects with a 500.
    page = max(1, int(page or 1))

    skip = (page - 1) * limit

    exams, total_count = AssessmentService.list_assessments(

        db, current_user,

        search=search,

        assessment_type=assessment_type,

        status_filter=status,

        sort_by=sort_by,

        sort_order=sort_order,

        skip=skip,

        limit=limit

    )



    overview = AssessmentService.get_examiner_overview_counts(db, current_user)



    exam_cards = []

    for e in exams:

        detail = AssessmentService.get_assignment_details(db, e.id, current_user)

        exam_cards.append({

            "exam": e,

            "out": AssessmentOut.from_model(e, candidate_count=detail.total_candidate_count, group_count=len(detail.assigned_groups)),

            "assigned_candidates": detail.total_candidate_count,

            "assigned_groups": len(detail.assigned_groups)

        })



    total_pages = (total_count + limit - 1) // limit if total_count > 0 else 1



    return templates.TemplateResponse(

        request=request,

        name="teacher/assessments.html",

        context={

            "user": current_user,

            "assessments": exam_cards,

            "overview": overview,

            "search": search or "",

            "assessment_type": assessment_type or "",

            "status": status or "",

            "sort_by": sort_by,

            "sort_order": sort_order,

            "current_page": page,

            "total_pages": total_pages,

            "total_count": total_count

        }

    )



@router.get("/question-bank", response_class=HTMLResponse)

def view_question_bank(

    request: Request,

    search: Optional[str] = None,

    question_type: Optional[str] = None,

    difficulty: Optional[str] = None,

    category: Optional[str] = None,

    status: Optional[str] = None,

    page: int = 1,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    limit = 15

    page = max(1, int(page or 1))

    skip = (page - 1) * limit

    questions, total_count = QuestionBankService.list_questions(

        db=db,

        current_user=current_user,

        search=search,

        assessment_category=category,

        difficulty=difficulty,

        question_type=question_type,

        status_filter=status,

        skip=skip,

        limit=limit

    )



    overview = QuestionBankService.get_overview_counts(db, current_user)

    total_pages = (total_count + limit - 1) // limit if total_count > 0 else 1



    return templates.TemplateResponse(

        request=request,

        name="teacher/question_bank.html",

        context={

            "user": current_user,

            "questions": questions,

            "total_count": overview["total"],

            "published_count": overview["published"],

            "draft_count": overview["draft"],

            "reviewed_count": overview["reviewed"],

            "archived_count": overview["archived"],

            "search": search or "",

            "question_type": question_type or "",

            "difficulty": difficulty or "",

            "category": category or "",

            "status": status or "",

            "current_page": page,

            "total_pages": total_pages

        }

    )



@router.post("/create_group")

def create_group(name: str = Form(...), db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    new_group = models.Group(name=name, teacher_id=current_user.id, organization_id=current_user.organization_id)

    db.add(new_group)

    db.commit()

    _audit(db, current_user, "teacher.group.create", "group", new_group.id, metadata={"name": new_group.name})

    return RedirectResponse(url="/teacher/dashboard", status_code=302)



@router.get("/notifications", response_class=HTMLResponse)

def view_notifications(request: Request, page: int = 1, page_size: int = Query(25, ge=1, le=200), db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    now = utc_now()

    groups = _my_groups(db, current_user)

    group_ids = [g.id for g in groups]



    alerts = []



    # Unresolved Flags

    # The alert list is paged: a teacher with 10,000 unresolved flags was
    # rendering all of them - 163 MB of HTML in one response.
    flags = []

    flag_total = 0

    page_size = max(1, min(int(page_size or 25), 100))

    if group_ids:

        flag_query = db.query(models.CheatFlag).join(models.Exam).filter(
            models.Exam.group_id.in_(group_ids), models.CheatFlag.is_resolved.is_(False)
        )

        flag_total = flag_query.count()

        total_pages = max(1, (flag_total + page_size - 1) // page_size)

        page = max(1, min(int(page or 1), total_pages))

        flags = flag_query.order_by(models.CheatFlag.timestamp.desc()).offset(
            (page - 1) * page_size
        ).limit(page_size).all()

    else:

        total_pages = 1

    for f in flags:

        f_time = to_utc(f.timestamp)

        alerts.append({

            "id": f.id,

            "type": "flag",

            "bg_color": "bg-danger",

            "message": f"{f.student.name} triggered violation in '{f.exam.title}': {f.description}",

            "time": f_time.strftime('%I:%M %p Today' if f_time.date() == now.date() else '%b %d, %I:%M %p'),

            "timestamp": f_time

        })



    alerts.sort(key=lambda x: x["timestamp"], reverse=True)

    return templates.TemplateResponse(request=request, name="teacher/notifications.html", context={
        "user": current_user,
        "alerts": alerts,
        "alert_total": flag_total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "page_window": _page_window(page, total_pages),
    })



@router.post("/notifications/clear")

def clear_notifications(db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    groups = _my_groups(db, current_user)

    group_ids = [g.id for g in groups]



    if group_ids:

        # Resolve all flags

        db.query(models.CheatFlag).filter(

            models.CheatFlag.exam_id.in_(

                db.query(models.Exam.id).filter(models.Exam.group_id.in_(group_ids))

            ),

            models.CheatFlag.is_resolved.is_(False)

        ).update({"is_resolved": True}, synchronize_session=False)



        db.commit()

    return RedirectResponse(url="/teacher/notifications", status_code=302)



@router.post("/group/{group_id}/delete")

def delete_group(group_id: int, db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    group = _owned_group(db, group_id, current_user)

    if not group:

        raise HTTPException(status_code=404, detail="Group not found or not authorized")

    deleted_group = {"id": group.id, "name": group.name}

    db.delete(group)

    db.commit()

    _audit(db, current_user, "teacher.group.delete", "group", deleted_group["id"],

           metadata={"name": deleted_group["name"]})

    return RedirectResponse(url="/teacher/dashboard", status_code=302)



@router.post("/exam/{exam_id}/delete")

def delete_exam(exam_id: int, db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    exam = _require_owned_exam(db, exam_id, current_user, status_code=404,

                              detail="Exam not found or not authorized")

    deleted_exam_id = exam.id

    deleted_exam_title = exam.title

    db.delete(exam)

    db.commit()

    _audit(db, current_user, "teacher.exam.delete", "exam", deleted_exam_id,

           metadata={"title": deleted_exam_title})

    return RedirectResponse(url="/teacher/dashboard", status_code=302)



@router.post("/student/create")

def create_student(

    name: str = Form(...),

    email: str = Form(...),

    password: str = Form(...),

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    existing = db.query(models.User).filter(models.User.email == email).first()

    if existing:

        return RedirectResponse(url="/teacher/dashboard?error=Email+already+exists", status_code=302)



    if len(password) < 8:

        return RedirectResponse(url="/teacher/dashboard?error=Password+must+be+at+least+8+characters", status_code=302)



    new_student = models.User(

        email=email,

        name=name,

        password_hash=auth.get_password_hash(password),

        role="student",  # Always force student role

        # A student created here belongs to the teacher's organization. Without
        # this the account landed in no organization at all, so it disappeared
        # from every org-scoped list and page.
        organization_id=current_user.organization_id,

    )

    db.add(new_student)

    db.commit()

    _audit(db, current_user, "teacher.student.create", "user", new_student.id, metadata={"email": new_student.email})

    return RedirectResponse(url="/teacher/dashboard", status_code=302)



@router.post("/student/{student_id}/update")

def update_student(

    student_id: int,

    name: str = Form(...),

    email: str = Form(...),

    password: str = Form(""),

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    student = db.query(models.User).filter(models.User.id == student_id, models.User.role == "student").first()

    if not student:

        raise HTTPException(status_code=404, detail="Student not found")



    # ── Ownership check: student must be in one of this teacher's groups ──────

    teacher_groups = _my_groups(db, current_user)

    teacher_group_ids = [g.id for g in teacher_groups]

    is_own_student = False

    if teacher_group_ids:

        membership = db.query(models.GroupMember).filter(

            models.GroupMember.student_email == student.email,

            models.GroupMember.group_id.in_(teacher_group_ids)

        ).first()

        is_own_student = membership is not None

    if not is_own_student:

        raise HTTPException(status_code=403, detail="Not authorized to update this student")



    student.name = name

    student.email = email

    if password.strip():

        if len(password.strip()) < 8:

            raise HTTPException(status_code=400, detail="Password must be at least 8 characters")

        student.password_hash = auth.get_password_hash(password)



    db.commit()

    _audit(db, current_user, "teacher.student.update", "user", student.id,

           metadata={"email": student.email, "password_changed": bool(password.strip())})

    return RedirectResponse(url="/teacher/dashboard", status_code=302)



@router.post("/student/{student_id}/delete")

def delete_student(

    student_id: int,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    student = db.query(models.User).filter(models.User.id == student_id, models.User.role == "student").first()

    if not student:

        raise HTTPException(status_code=404, detail="Student not found")



    # ── Ownership check: student must be in one of this teacher's groups ──────

    teacher_groups = _my_groups(db, current_user)

    teacher_group_ids = [g.id for g in teacher_groups]

    is_own_student = False

    if teacher_group_ids:

        membership = db.query(models.GroupMember).filter(

            models.GroupMember.student_email == student.email,

            models.GroupMember.group_id.in_(teacher_group_ids)

        ).first()

        is_own_student = membership is not None

    if not is_own_student:

        raise HTTPException(status_code=403, detail="Not authorized to delete this student")



    db.query(models.CheatFlag).filter(models.CheatFlag.student_id == student_id).delete()



    subs = db.query(models.Submission).filter(models.Submission.student_id == student_id).all()

    for s in subs:

        db.query(models.StudentAnswer).filter(models.StudentAnswer.submission_id == s.id).delete()

        db.delete(s)



    db.query(models.GroupMember).filter(models.GroupMember.student_email == student.email).delete()



    deleted_student = {"id": student.id, "email": student.email}

    db.delete(student)

    db.commit()

    _audit(db, current_user, "teacher.student.delete", "user", deleted_student["id"],

           metadata={"email": deleted_student["email"]})

    return RedirectResponse(url="/teacher/dashboard", status_code=302)





@router.get("/student/{student_id}/profile", response_class=HTMLResponse)

def view_student_profile(

    request: Request,

    student_id: int,

    page: int = 1,

    page_size: int = Query(15, ge=1, le=200),

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    student = db.query(models.User).filter(models.User.id == student_id, models.User.role == "student").first()

    if not student:

        raise HTTPException(status_code=404, detail="Student not found")



    teacher_groups = _my_groups(db, current_user)

    teacher_group_ids = [g.id for g in teacher_groups] if teacher_groups else []

    # A teacher may only open a student they actually teach: same organization and
    # a member of one of this teacher's groups. Without this the page rendered any
    # student in the database to any teacher (cross-tenant read).
    if student.organization_id != current_user.organization_id or not teacher_group_ids:

        raise HTTPException(status_code=404, detail="Student not found")

    teaches_this_student = db.query(models.GroupMember).filter(

        models.GroupMember.student_email == student.email,

        models.GroupMember.group_id.in_(teacher_group_ids)

    ).first()

    if not teaches_this_student:

        raise HTTPException(status_code=404, detail="Student not found")



    student_group_ids = []

    if teacher_group_ids:

        memberships = db.query(models.GroupMember).filter(

            models.GroupMember.student_email == student.email,

            models.GroupMember.group_id.in_(teacher_group_ids)

        ).all()

        student_group_ids = [m.group_id for m in memberships]



    assigned_exams = []

    if student_group_ids:

        assigned_exams = db.query(models.Exam).filter(models.Exam.group_id.in_(student_group_ids)).order_by(models.Exam.start_time.desc()).all()



    submissions = []

    if assigned_exams:

        exam_ids = [e.id for e in assigned_exams]

        submissions = db.query(models.Submission).filter(

            models.Submission.student_id == student_id,

            models.Submission.exam_id.in_(exam_ids)

        ).order_by(models.Submission.attempt_number.asc()).all()



    # Ascending attempt order means the latest attempt wins the key.
    sub_map = {s.exam_id: s for s in submissions}

    # One query for every exam's questions and one for every answer, instead of
    # two per exam: a student with 200 exams cost 209 statements on this page.
    all_questions = (
        db.query(models.Question).options(joinedload(models.Question.options))
        .filter(models.Question.exam_id.in_([e.id for e in assigned_exams] or [0]))
        .all()
    )
    questions_by_exam = {}
    for q in all_questions:
        questions_by_exam.setdefault(q.exam_id, []).append(q)

    submission_ids = [s.id for s in submissions]
    all_answers = (
        db.query(models.StudentAnswer)
        .filter(models.StudentAnswer.submission_id.in_(submission_ids or [0]))
        .all()
    )
    answers_by_submission = {}
    for ans in all_answers:
        answers_by_submission.setdefault(ans.submission_id, []).append(ans)

    now = utc_now()



    exam_details = []

    tests_taken = 0

    tests_missed = 0

    tests_pending = 0

    total_score = 0

    total_possible_score = 0



    for exam in assigned_exams:

        sub = sub_map.get(exam.id)

        questions = questions_by_exam.get(exam.id, [])

        exam_max_marks = calculate_exam_max_marks(questions, exam.default_marks)  # Using helper function



        # Build a marks-per-question lookup

        q_marks_map = {q.id: (q.marks if q.marks is not None else exam.default_marks) for q in questions}



        status = "pending"

        obtained_marks = 0.0

        if sub:

            status = "taken"

            tests_taken += 1

            # Recalculate actual obtained marks from StudentAnswer records

            answers = answers_by_submission.get(sub.id, [])

            for ans in answers:

                if ans.is_correct:

                    obtained_marks += q_marks_map.get(ans.question_id, exam.default_marks)

                elif ans.selected_option_id is not None:

                    neg = questions[0].negative_marks if questions else None

                    neg_marks = neg if neg is not None else exam.default_negative_marks

                    obtained_marks -= neg_marks

            obtained_marks = max(obtained_marks, 0.0)  # floor at 0

            total_score += obtained_marks

            total_possible_score += exam_max_marks

        elif exam.end_time and now > to_utc(exam.end_time):

            status = "missed"

            tests_missed += 1

        else:

            tests_pending += 1



        exam_details.append({

            "exam": exam,

            "submission": sub,

            "status": status,

            "max_marks": round(exam_max_marks, 2),

            "questions_count": len(questions),

            "obtained_marks": round(obtained_marks, 2)

        })



    # The per-exam table is paged; the counts above it still cover every exam the
    # student is assigned, so the summary does not move with the page.
    page_size = max(1, min(int(page_size or 15), 100))

    total_pages = max(1, (len(exam_details) + page_size - 1) // page_size)

    page = max(1, min(int(page or 1), total_pages))

    page_rows = exam_details[(page - 1) * page_size: page * page_size]

    return templates.TemplateResponse(request=request, name="teacher/student_profile.html", context={

        "user": current_user,

        "student": student,

        "exam_details": page_rows,

        "page": page,

        "page_size": page_size,

        "total_pages": total_pages,

        "page_window": _page_window(page, total_pages),

        "exam_details_total": len(exam_details),

        "tests_assigned": len(assigned_exams),

        "tests_taken": tests_taken,

        "tests_missed": tests_missed,

        "tests_pending": tests_pending,

        "total_score": round(total_score, 2),

        "total_possible_score": round(total_possible_score, 2)

    })



@router.get("/group/{group_id}", response_class=HTMLResponse)

def view_group(group_id: int, request: Request, page: int = 1, page_size: int = Query(25, ge=1, le=200), db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    group = _owned_group(db, group_id, current_user)

    if not group:

        return RedirectResponse(url="/teacher/dashboard", status_code=302)

    # One page of members: a large cohort used to arrive as the whole roster.
    page_size = max(1, min(int(page_size or 25), 200))

    total_members = db.query(models.GroupMember).filter(models.GroupMember.group_id == group_id).count()

    total_pages = max(1, (total_members + page_size - 1) // page_size)

    page = max(1, min(int(page or 1), total_pages))

    members = (
        db.query(models.GroupMember)
        .filter(models.GroupMember.group_id == group_id)
        .order_by(models.GroupMember.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return templates.TemplateResponse(request=request, name="teacher/group.html", context={
        "group": group,
        "members": members,
        "user": current_user,
        "total_members": total_members,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "page_window": _page_window(page, total_pages),
    })



@router.post("/group/{group_id}/add_member")

def add_member(group_id: int, student_email: str = Form(...), db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    # Verify group ownership

    group = _owned_group(db, group_id, current_user)

    if group:

        clean_email = student_email.strip().lower()

        student = db.query(models.User).filter(models.User.email == clean_email).first()

        if not student:

            # Create user record so relational foreign key is strictly satisfied

            student = models.User(

                email=clean_email,

                name=clean_email.split("@")[0].capitalize(),

                role="student",

                password_hash=auth.get_password_hash("Student@123")

            )

            db.add(student)

            db.commit()

            db.refresh(student)



        # Avoid duplicate

        existing = db.query(models.GroupMember).filter(

            models.GroupMember.group_id == group_id,

            ((models.GroupMember.student_id == student.id) | (models.GroupMember.student_email == clean_email))

        ).first()

        if not existing:

            member = models.GroupMember(group_id=group_id, student_id=student.id, student_email=clean_email)

            db.add(member)

            db.commit()

            _audit(db, current_user, "teacher.group.member_add", "group", group_id, metadata={"email": clean_email})

    return RedirectResponse(url=f"/teacher/group/{group_id}", status_code=302)



def _decode_upload(raw: bytes) -> str:
    """
    Decode a CSV the way a teacher's spreadsheet saved it.

    Excel's "CSV UTF-8" starts with a BOM, and its plain CSV on a Windows locale
    is cp1252. Decoding those as UTF-8 with errors ignored silently dropped
    accented letters ("Jose Munoz" arrived without them), so try the encodings in
    order and only fall back to replacement as a last resort.
    """
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _sniff_delimiter(content: str) -> str:
    """Comma unless the header row is clearly delimited by something else."""
    import csv as _csv

    lines = content.splitlines()
    first_line = lines[0] if lines else ""
    try:
        return _csv.Sniffer().sniff(first_line, delimiters=",;\t|").delimiter
    except Exception:
        counts = {d: first_line.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] else ","


@router.post("/api/group/{group_id}/bulk_import")

async def bulk_import_students(
    group_id: int,
    csv_text: str = Form(""),
    file: UploadFile | None = File(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    """
    Import many students into one group from CSV.

    Expected headers: email, name (optional), password (optional). Rows without a
    name get one derived from the email; rows without a password get the same
    default the single-student form uses. Every imported student is added to the
    group. Nothing is deleted: an existing account is reused and an existing
    membership is left alone.
    """
    group = _owned_group(db, group_id, current_user)
    if not group:
        raise HTTPException(status_code=403, detail="Not authorized or group not found")

    content = (csv_text or "").strip()
    if not content and file is not None:
        raw = await file.read()
        content = _decode_upload(raw).strip()
    if not content:
        raise HTTPException(status_code=400, detail="Paste CSV rows or choose a CSV file.")

    from modules.groups.bulk_import import (
        INLINE_ROW_LIMIT, import_rows, parse_rows,
    )

    rows, header_error = parse_rows(content)
    if header_error:
        raise HTTPException(status_code=400, detail=header_error)

    # A small file runs here, in the request: it is faster than a round trip
    # through the worker and the page already shows the result. A large one
    # becomes a job - a row costs about 200 ms of password hashing, so a
    # 2,000-row cohort would otherwise hold a request open for seven minutes.
    if len(rows) > INLINE_ROW_LIMIT:
        job = models.BulkImportJob(
            group_id=group_id,
            teacher_id=current_user.id,
            organization_id=current_user.organization_id,
            status="queued",
            total_rows=len(rows),
            csv_text=content,
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        _audit(db, current_user, "teacher.group.bulk_import.queued", "group", group_id,
               metadata={"job_id": job.id, "rows": len(rows)})
        # 202: the work is accepted and running in the worker, not done. The
        # Location header is the poll URL the page already uses.
        poll_url = f"/teacher/api/group/{group_id}/bulk_import/{job.id}"
        return JSONResponse(
            status_code=202,
            content={
                "status": "queued",
                "job_id": job.id,
                "total_rows": len(rows),
                "poll_url": poll_url,
            },
            headers={"Location": poll_url},
        )

    outcome = import_rows(db, group, current_user, rows)

    _audit(db, current_user, "teacher.group.bulk_import", "group", group_id,

           metadata={"imported": outcome.imported, "already_members": outcome.already_members,
                     "failed": len(outcome.errors)})

    return outcome.as_result()


@router.get("/api/group/{group_id}/bulk_import/{job_id}")

def bulk_import_status(
    group_id: int,
    job_id: int,
    consume_credentials: int = 1,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    """Progress and result of one bulk import job.

    The generated passwords are handed to the page once: the first finished read
    that asks for them clears them, so a job link does not become a password
    list that lives for ever.
    """
    group = _owned_group(db, group_id, current_user)
    if not group:
        raise HTTPException(status_code=403, detail="Not authorized or group not found")

    job = db.query(models.BulkImportJob).filter_by(id=job_id, group_id=group_id).first()
    if job is None:
        raise HTTPException(status_code=404, detail="Import job not found")

    payload = {
        "job_id": job.id,
        "status": job.status,
        "total_rows": job.total_rows or 0,
        "processed_rows": job.processed_rows or 0,
        "imported": job.imported or 0,
        "already_members": job.already_members or 0,
        "failed": job.failed or 0,
        "error_message": job.error_message,
    }
    if job.status in ("done", "failed"):
        payload["errors"] = json.loads(job.errors or "[]")
        credentials = json.loads(job.new_credentials or "[]")
        if credentials and job.credentials_seen_at is None and consume_credentials:
            job.credentials_seen_at = utc_now()
            db.commit()
            payload["new_credentials"] = credentials
        else:
            payload["new_credentials"] = []
        payload["credentials_delivered"] = job.credentials_seen_at is not None
    return payload


@router.post("/group/{group_id}/member/{member_id}/delete")

def remove_member(group_id: int, member_id: int, db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    group = _owned_group(db, group_id, current_user)

    if not group:

        raise HTTPException(status_code=403, detail="Not authorized or group not found")

    member = db.query(models.GroupMember).filter(models.GroupMember.id == member_id, models.GroupMember.group_id == group_id).first()

    if member:

        removed_email = member.student_email or member.email

        db.delete(member)

        db.commit()

        _audit(db, current_user, "teacher.group.member_remove", "group", group_id,

               metadata={"email": removed_email})

    return RedirectResponse(url=f"/teacher/group/{group_id}", status_code=302)



@router.get("/exam-editor", response_class=HTMLResponse)

def exam_editor(request: Request, db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    groups = _my_groups(db, current_user)

    return templates.TemplateResponse(request=request, name="teacher/exam_editor.html", context={"groups": groups, "user": current_user})



from pydantic import BaseModel, field_validator

from typing import List, Optional



class OptionCreate(BaseModel):

    text: str

    is_correct: bool



class QuestionCreate(BaseModel):

    text: str

    options: List[OptionCreate]

    marks: Optional[float] = None

    negative_marks: Optional[float] = None

    time_limit_seconds: Optional[int] = None



class ExamCreateAPI(BaseModel):

    title: str

    group_id: int

    start_time: str

    end_time: str

    duration_minutes: int

    timer_type: str = "overall"

    default_marks: float = 1.0

    default_negative_marks: float = 0.0

    passing_marks: float = 0.0

    questions: List[QuestionCreate]



    @field_validator('passing_marks')

    @classmethod

    def validate_passing_marks_range(cls, v):

        """Validate that passing_marks is not negative and is reasonable"""

        if v < 0:

            raise ValueError(f"passing_marks cannot be negative, got {v}")

        if v > 10000:  # Sanity check - no exam will have 10000 marks

            raise ValueError(f"passing_marks seems too high ({v}), maximum 10000 allowed")

        return v



    def calculate_max_marks(self) -> float:

        """Calculate total possible marks for this exam"""

        total = 0.0

        for question in self.questions:

            marks = question.marks if question.marks is not None else self.default_marks

            total += marks

        return total



class OptionEdit(BaseModel):

    id: Optional[int] = None

    text: str

    is_correct: bool



class QuestionEdit(BaseModel):

    id: Optional[int] = None

    text: str

    options: List[OptionEdit]

    marks: Optional[float] = None

    negative_marks: Optional[float] = None

    time_limit_seconds: Optional[int] = None



class ExamEditAPI(BaseModel):

    title: str

    start_time: str

    end_time: str

    duration_minutes: int

    timer_type: str = "overall"

    default_marks: float = 1.0

    default_negative_marks: float = 0.0

    passing_marks: float = 0.0

    questions: List[QuestionEdit]



    @field_validator('passing_marks')

    @classmethod

    def validate_passing_marks_range(cls, v):

        """Validate that passing_marks is not negative and is reasonable"""

        if v < 0:

            raise ValueError(f"passing_marks cannot be negative, got {v}")

        if v > 10000:  # Sanity check - no exam will have 10000 marks

            raise ValueError(f"passing_marks seems too high ({v}), maximum 10000 allowed")

        return v



    def calculate_max_marks(self) -> float:

        """Calculate total possible marks for this exam"""

        total = 0.0

        for question in self.questions:

            marks = question.marks if question.marks is not None else self.default_marks

            total += marks

        return total





@router.post("/api/create_exam")

def api_create_exam(exam_data: ExamCreateAPI, background_tasks: BackgroundTasks, db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    if not exam_data.questions:

        raise HTTPException(status_code=400, detail="At least 1 question must be added")



    if exam_data.timer_type not in ["overall", "per_question"]:

        raise HTTPException(status_code=400, detail="Invalid timer_type. Must be 'overall' or 'per_question'")

    # A title with no bound breaks layouts, and a zero or negative duration
    # creates an exam that expires before it starts.
    title = (exam_data.title or "").strip()

    if not title:

        raise HTTPException(status_code=400, detail="Exam title is required")

    if len(title) > 200:

        raise HTTPException(status_code=400, detail="Exam title must be 200 characters or fewer")

    if exam_data.duration_minutes is not None and exam_data.duration_minutes <= 0 and exam_data.timer_type == "overall":

        raise HTTPException(status_code=400, detail="Duration must be at least 1 minute for an overall timer")

    if exam_data.start_time and exam_data.end_time and exam_data.end_time <= exam_data.start_time:

        raise HTTPException(status_code=400, detail="Exam end time must be after the start time")



    if exam_data.timer_type == "per_question":

        for idx, q in enumerate(exam_data.questions, 1):

            if q.time_limit_seconds is None or q.time_limit_seconds <= 0:

                raise HTTPException(status_code=400, detail=f"Question {idx} must have a positive time_limit_seconds for per_question timer")



    # Validate that passing_marks <= total possible marks

    max_marks = exam_data.calculate_max_marks()

    if exam_data.passing_marks > max_marks:

        raise HTTPException(

            status_code=400,

            detail=f"passing_marks ({exam_data.passing_marks}) cannot exceed total possible marks ({max_marks})"

        )



    # The exam is attached to a group: that group has to belong to this teacher,
    # or a teacher could plant an exam inside another organization's group.
    group = _owned_group(db, exam_data.group_id, current_user)

    if not group or group.organization_id != current_user.organization_id:

        raise HTTPException(status_code=403, detail="Not authorized for this group")

    # parse datetime using UTC

    st = to_utc(exam_data.start_time)

    et = to_utc(exam_data.end_time)

    if not st or not et:

        raise HTTPException(status_code=400, detail="Invalid start_time or end_time format")

    if st >= et:

        raise HTTPException(status_code=400, detail="start_time must be strictly before end_time")



    new_exam = models.Exam(

        title=exam_data.title,

        group_id=exam_data.group_id,

        creator_id=current_user.id,

        organization_id=current_user.organization_id,

        start_time=st,

        end_time=et,

        duration_minutes=exam_data.duration_minutes,

        timer_type=exam_data.timer_type,

        default_marks=exam_data.default_marks,

        default_negative_marks=exam_data.default_negative_marks,

        passing_marks=exam_data.passing_marks

    )

    db.add(new_exam)

    db.commit()

    db.refresh(new_exam)



    for q_data in exam_data.questions:

        q = models.Question(

            exam_id=new_exam.id,

            text=q_data.text,

            marks=q_data.marks,

            negative_marks=q_data.negative_marks,

            time_limit_seconds=q_data.time_limit_seconds

        )

        db.add(q)

        db.commit()

        db.refresh(q)

        for o_data in q_data.options:

            o = models.Option(question_id=q.id, text=o_data.text, is_correct=o_data.is_correct)

            db.add(o)

    db.commit()



    members = db.query(models.GroupMember).filter(models.GroupMember.group_id == exam_data.group_id).all()



    # Fetch group info for the email

    group = db.query(models.Group).filter(models.Group.id == exam_data.group_id).first()

    group_name = group.name if group else "Your Group"



    # Queued, not run on this request's threadpool: the worker sends the cohort
    # in chunks and resumes from a cursor if it is interrupted.
    from modules.notifications import fanout as _fanout

    _fanout.enqueue_assignment_email(

        db,

        new_exam,

        current_user,

        emails=[m.student_email for m in members if getattr(m, "student_email", None)],

        exam_title=new_exam.title,

        group_name=group_name,

        teacher_name=current_user.name,

        start_time=new_exam.start_time.isoformat() if new_exam.start_time else None,

        end_time=new_exam.end_time.isoformat() if new_exam.end_time else None,

        duration_minutes=new_exam.duration_minutes,

        dashboard_url=(APP_BASE_URL or "") + "/student/dashboard",

    )



    _audit(db, current_user, "teacher.exam.create", "exam", new_exam.id,

           metadata={"title": new_exam.title, "group_id": new_exam.group_id})

    # Tell the candidates in the app, not only by email: a candidate who misses
    # the email still has to see that an assessment was assigned. One row per
    # recipient, keyed so a retry of this handler cannot double-notify.
    try:

        _notify_assigned_candidates(db, new_exam, members)

    except Exception as exc:  # a notification must never fail exam creation

        import logging

        logging.getLogger("examproctor.notifications").warning(

            "Could not create assignment notifications for exam %s: %s", new_exam.id, exc)



    # 201 with a Location header: the caller learns the URL of the thing it
    # just created instead of guessing it, and the exam id is in the body for a
    # client that does not follow redirects.
    return JSONResponse(
        status_code=201,
        content={"status": "success", "exam_id": new_exam.id},
        headers={"Location": f"/teacher/exam/{new_exam.id}/submissions"},
    )


import json



@router.get("/exam/{exam_id}/submissions", response_class=HTMLResponse)

def view_submissions(exam_id: int, request: Request, page: int = 1, page_size: int = Query(10, ge=1, le=200), db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    exam = _owned_exam(db, exam_id, current_user)

    if exam is None:

        return RedirectResponse(url="/teacher/dashboard", status_code=302)



    # One query for the submissions with their candidate attached, instead of a
    # lazy load per row on a page that can list a whole cohort.
    submissions = (
        db.query(models.Submission)
        .options(joinedload(models.Submission.student))
        .filter(models.Submission.exam_id == exam_id)
        .all()
    )



    labels = []

    scores = []

    total_score = 0

    passing_marks = exam.passing_marks or 0



    # Calculate total possible marks for this exam

    questions = db.query(models.Question).options(joinedload(models.Question.options)).filter(models.Question.exam_id == exam_id).order_by(models.Question.id).all()

    total_possible = sum(

        (q.marks if q.marks is not None else exam.default_marks) for q in questions

    )

    if total_possible <= 0:

        total_possible = 1



    passed_submissions = []

    failed_submissions = []



    # Violation counts for the whole page in one grouped query.
    flag_counts = dict(
        db.query(models.CheatFlag.student_id, func.count(models.CheatFlag.id))
        .filter(models.CheatFlag.exam_id == exam_id)
        .group_by(models.CheatFlag.student_id)
        .all()
    )

    for sub in submissions:

        sub.student_name = sub.student.name if sub.student else "Unknown candidate"

        sub.flag_count = flag_counts.get(sub.student_id, 0)

        labels.append(sub.student_name)

        pct = (sub.score / total_possible) * 100

        scores.append(round(pct, 2))

        total_score += pct

        # passing_marks is RAW MARKS (not percentage) - compare with submission score (also raw marks)

        if sub.score >= passing_marks:

            passed_submissions.append(sub)

        else:

            failed_submissions.append(sub)



    avg_score = round(total_score / len(submissions), 2) if submissions else 0



    # --- Per-Question Analysis ---

    total_students = len(submissions)

    question_analysis = []

    for idx, q in enumerate(questions):

        q_marks = q.marks if q.marks is not None else exam.default_marks

        # One query per question, with the candidate's name joined in. Walking
        # answer.submission.student.name lazy-loaded a candidate per answer:
        # 10,000 extra queries for a cohort this size.
        answer_rows = (
            db.query(
                models.StudentAnswer.selected_option_id,
                models.StudentAnswer.is_correct,
                models.User.name,
            )
            .join(models.Submission, models.Submission.id == models.StudentAnswer.submission_id)
            .join(models.User, models.User.id == models.Submission.student_id)
            .filter(models.StudentAnswer.question_id == q.id)
            .all()
        )

        correct_count = sum(1 for row in answer_rows if row[1])

        wrong_count = sum(1 for row in answer_rows if not row[1] and row[0] is not None)

        skipped_count = total_students - len(answer_rows)



        # Per-option breakdown

        names_by_option = {}

        for option_id, _is_correct, name in answer_rows:

            if option_id is None:

                continue

            names_by_option.setdefault(option_id, []).append(name)



        option_stats = []

        for opt in q.options:

            picked_by = names_by_option.get(opt.id, [])

            option_stats.append({

                "id": opt.id,

                "text": opt.text,

                "is_correct": opt.is_correct,

                "count": len(picked_by),

                # A sample, not the whole cohort: 10,000 names per option is a
                # payload nobody reads. The count above is the real number.
                "students": picked_by[:25],

                "students_more": max(0, len(picked_by) - 25)

            })



        question_analysis.append({

            "num": idx + 1,

            "id": q.id,

            "text": q.text,

            "marks": q_marks,

            "correct_count": correct_count,

            "wrong_count": wrong_count,

            "skipped_count": skipped_count,

            "total": total_students,

            "option_stats": option_stats

        })



    # Only one page of rows reaches the document. The page used to render every
    # submission as a card: 61 MB of HTML for a 10,000-candidate assessment.
    page_size = max(1, min(int(page_size or 10), 200))

    total_submissions = len(submissions)

    total_passed = len(passed_submissions)

    total_failed = len(failed_submissions)

    total_pages = max(1, (total_submissions + page_size - 1) // page_size)

    page = max(1, min(int(page or 1), total_pages))

    start = (page - 1) * page_size

    visible_submissions = submissions[start:start + page_size]

    visible_passed = passed_submissions[start:start + page_size]

    visible_failed = failed_submissions[start:start + page_size]

    passed_pages = max(1, (total_passed + page_size - 1) // page_size)

    failed_pages = max(1, (total_failed + page_size - 1) // page_size)

    return templates.TemplateResponse(request=request, name="teacher/submissions.html", context={

        "user": current_user, "exam": exam, "submissions": visible_submissions,

        "servicenow": _servicenow_export_state(db, exam),

        "passed_submissions": visible_passed,

        "failed_submissions": visible_failed,

        "total_submissions": total_submissions,

        "total_passed": total_passed,

        "total_failed": total_failed,

        "page": page,

        "page_size": page_size,

        "total_pages": total_pages,

        "page_window": _page_window(page, total_pages),

        "page_window_passed": _page_window(page, passed_pages),

        "page_window_failed": _page_window(page, failed_pages),

        "passed_pages": passed_pages,

        "failed_pages": failed_pages,

        "avg_score": avg_score,

        "passing_marks": passing_marks,

        "total_possible": total_possible,

        "question_analysis": question_analysis

    })



@router.get("/exam/{exam_id}/student/{student_id}/report", response_class=HTMLResponse)

def view_student_report(exam_id: int, student_id: int, request: Request, db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    exam = _owned_exam(db, exam_id, current_user)

    if exam is None:

        return RedirectResponse(url="/teacher/dashboard", status_code=302)



    student = db.query(models.User).filter(models.User.id == student_id).first()

    if not student:

        raise HTTPException(status_code=404, detail="Student not found")



    submission = latest_submission(db, exam_id, student_id)

    if not submission:

        return RedirectResponse(url=f"/teacher/exam/{exam_id}/submissions", status_code=302)



    questions = db.query(models.Question).options(joinedload(models.Question.options)).filter(models.Question.exam_id == exam_id).order_by(models.Question.id).all()

    answers_map = {

        a.question_id: a

        for a in db.query(models.StudentAnswer).filter(models.StudentAnswer.submission_id == submission.id).all()

    }



    total_possible = calculate_exam_max_marks(questions, exam.default_marks)  # Using helper function



    report_rows = []

    for idx, q in enumerate(questions):

        ans = answers_map.get(q.id)

        correct_opt = next((o for o in q.options if o.is_correct), None)

        selected_opt = ans.selected_option if ans and ans.selected_option_id else None

        q_marks = q.marks if q.marks is not None else exam.default_marks



        report_rows.append({

            "num": idx + 1,

            "text": q.text,

            "marks": q_marks,

            "options": q.options,

            "selected_option": selected_opt,

            "correct_option": correct_opt,

            "is_correct": ans.is_correct if ans else False,

            "skipped": ans is None or ans.selected_option_id is None

        })



    return templates.TemplateResponse(request=request, name="teacher/student_report.html", context={

        "user": current_user,

        "exam": exam,

        "student": student,

        "submission": submission,

        "report_rows": report_rows,

        "total_possible": total_possible,

        "passing_marks": exam.passing_marks or 0

    })



@router.get("/exam/{exam_id}/student/{student_id}/flags", response_class=HTMLResponse)

def view_student_flags(exam_id: int, student_id: int, request: Request, page: int = 1, page_size: int = Query(50, ge=1, le=200), db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    exam = db.query(models.Exam).filter(models.Exam.id == exam_id).first()

    if not exam:

        return RedirectResponse(url="/teacher/dashboard", status_code=302)



    # Scoping check. This page is deliberately wider than _owned_exam: a teacher
    # in the same organization may review a colleague's flags, which the other
    # teacher pages do not allow.
    is_owner = _owned_exam(db, exam_id, current_user, allow_creator=True) is not None

    same_org = can_access_org(current_user, exam.organization_id)

    if not is_owner and not same_org and current_user.role != "super_admin":

        return RedirectResponse(url="/teacher/dashboard", status_code=302)



    student = db.query(models.User).filter(models.User.id == student_id).first()

    # One page of events: a candidate who triggered thousands of flags used to
    # arrive as a single 19 MB document.
    page_size = max(1, min(int(page_size or 50), 200))

    total_flags = (
        db.query(models.CheatFlag)
        .filter(models.CheatFlag.exam_id == exam_id, models.CheatFlag.student_id == student_id)
        .count()
    )

    total_pages = max(1, (total_flags + page_size - 1) // page_size)

    page = max(1, min(int(page or 1), total_pages))

    flags = (
        db.query(models.CheatFlag)
        .filter(models.CheatFlag.exam_id == exam_id, models.CheatFlag.student_id == student_id)
        .order_by(models.CheatFlag.timestamp.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )



    exam_session = db.query(models.ExamSession).filter_by(exam_id=exam_id, student_id=student_id).order_by(models.ExamSession.attempt_number.desc()).first()



    from modules.proctoring.service import ProctoringService

    policy = ProctoringService.get_or_create_policy(db, exam)



    return templates.TemplateResponse(

        request=request,

        name="teacher/flags.html",

        context={

            "user": current_user,

            "exam": exam,

            "student": student,

            "flags": flags,

            "total_flags": total_flags,

            "page": page,

            "page_size": page_size,

            "total_pages": total_pages,

            "page_window": _page_window(page, total_pages),

            "exam_session": exam_session,

            "policy": policy

        }

    )



@router.post("/exam/{exam_id}/flag/{flag_id}/review")

async def review_student_flag_form(

    exam_id: int,

    flag_id: int,

    request: Request,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    form_data = await request.form()

    decision = form_data.get("review_decision", "unreviewed")

    notes = form_data.get("reviewer_notes", "")



    from modules.proctoring.service import ProctoringService

    from modules.proctoring.schemas import ProctoringEventReview



    flag = db.query(models.CheatFlag).filter_by(id=flag_id, exam_id=exam_id).first()

    if not flag:

        raise HTTPException(status_code=404, detail="Violation record not found")



    review_in = ProctoringEventReview(review_decision=decision, reviewer_notes=notes)

    ProctoringService.review_event(db, flag.id, review_in, current_user)



    _audit(db, current_user, "teacher.flag.review", "cheat_flag", flag.id, request=request,

           metadata={"exam_id": exam_id, "student_id": flag.student_id, "decision": decision})

    return RedirectResponse(url=f"/teacher/exam/{exam_id}/student/{flag.student_id}/flags", status_code=303)



import csv
import secrets

from io import StringIO

from core.csv_safe import csv_cell



@router.get("/exam/{exam_id}/export/csv")

def export_csv(exam_id: int, db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    _require_owned_exam(db, exam_id, current_user, status_code=403, detail="Not authorized")



    # One query for the rows, one grouped query for the warning counts, one for
    # the candidates: at 10,000 submissions the per-row queries made this
    # export take 22 seconds.
    submissions = (
        db.query(models.Submission)
        .options(joinedload(models.Submission.student))
        .filter(models.Submission.exam_id == exam_id)
        .all()
    )

    flag_counts = dict(
        db.query(models.CheatFlag.student_id, func.count(models.CheatFlag.id))
        .filter(models.CheatFlag.exam_id == exam_id)
        .group_by(models.CheatFlag.student_id)
        .all()
    )



    def _rows():
        # Yielded row by row: the export used to build the whole file in memory
        # and then send it as one string (612 KB for 10,000 submissions).
        buffer = StringIO()
        writer = csv.writer(buffer)

        def _flush():
            value = buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)
            return value

        writer.writerow(["Student ID", "Student Name", "Email", "Score (%)", "Submitted At", "Total Cheat Warnings"])
        yield _flush()

        row_count = 0

        for sub in submissions:

            row_count += 1

            flag_count = flag_counts.get(sub.student_id, 0)

            submitted = sub.submitted_at.strftime('%Y-%m-%d %H:%M UTC') if sub.submitted_at else "not submitted"
            student = sub.student
            writer.writerow([sub.student_id, csv_cell(student.name if student else ""), csv_cell(student.email if student else ""), round(sub.score, 2), submitted, flag_count])
            # Yield in batches: one chunk per row cost 10,000 chunks for a
            # 10,000-row export.
            if (row_count % 200) == 0:
                yield _flush()

        if buffer.getvalue():
            yield _flush()

    response = StreamingResponse(_rows(), media_type="text/csv")

    response.headers["Content-Disposition"] = f"attachment; filename=exam_{exam_id}_report.csv"

    return response



@router.get("/exam/{exam_id}/settings", response_class=HTMLResponse)

def edit_exam_settings_page(exam_id: int, request: Request, db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    exam = _require_owned_exam(db, exam_id, current_user, status_code=403, detail="Not authorized")



    questions_data = []

    for q in exam.questions:

        q_dict = {

            "id": q.id,

            "text": q.text,

            "marks": q.marks,

            "negative_marks": q.negative_marks,

            "time_limit_seconds": q.time_limit_seconds,

            "options": [{"id": o.id, "text": o.text, "correct": o.is_correct} for o in q.options]

        }

        questions_data.append(q_dict)



    return templates.TemplateResponse(request=request, name="teacher/exam_settings.html", context={

        "user": current_user,

        "exam": exam,

        "start_time": exam.start_time.strftime('%Y-%m-%dT%H:%M') if exam.start_time else "",

        "end_time": exam.end_time.strftime('%Y-%m-%dT%H:%M') if exam.end_time else "",

        "questions_json": questions_data,

        # Server-rendered so the proctoring panel is correct before any fetch.
        "proctoring_policy": db.query(models.ProctoringPolicy).filter_by(exam_id=exam.id).first()

    })



@router.post("/api/edit_exam/{exam_id}")

def api_edit_exam(

    exam_id: int,

    exam_data: ExamEditAPI,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    exam = _require_owned_exam(db, exam_id, current_user, status_code=403, detail="Not authorized")



    if not exam_data.questions:

        raise HTTPException(status_code=400, detail="At least 1 question must be added")

        # Same bounds as creation: a blank or huge title and a non-positive
        # duration both produce exams nobody can sit.
        if not (exam_data.title or "").strip():
            raise HTTPException(status_code=400, detail="Exam title is required")
        if len((exam_data.title or '').strip()) > 200:
            raise HTTPException(status_code=400, detail="Exam title must be 200 characters or fewer")
        if exam_data.duration_minutes is not None and exam_data.duration_minutes <= 0 and exam_data.timer_type == "overall":
            raise HTTPException(status_code=400, detail="Duration must be at least 1 minute for an overall timer")



    if exam_data.timer_type not in ["overall", "per_question"]:

        raise HTTPException(status_code=400, detail="Invalid timer_type. Must be 'overall' or 'per_question'")



    if exam_data.timer_type == "per_question":

        for idx, q in enumerate(exam_data.questions, 1):

            if q.time_limit_seconds is None or q.time_limit_seconds <= 0:

                raise HTTPException(status_code=400, detail=f"Question {idx} must have a positive time_limit_seconds for per_question timer")



    # Validate that passing_marks <= total possible marks

    max_marks = exam_data.calculate_max_marks()

    if exam_data.passing_marks > max_marks:

        raise HTTPException(

            status_code=400,

            detail=f"passing_marks ({exam_data.passing_marks}) cannot exceed total possible marks ({max_marks})"

        )



    st = to_utc(exam_data.start_time)

    et = to_utc(exam_data.end_time)

    if not st or not et:

        raise HTTPException(status_code=400, detail="Invalid start_time or end_time format")

    if st >= et:

        raise HTTPException(status_code=400, detail="start_time must be strictly before end_time")



    # ── Answers already exist: never destroy them with an edit ───────────────
    # Deleting a question (or an option) used to delete the StudentAnswer rows
    # that pointed at it, silently erasing a candidate's answers - including
    # answers in an attempt that was already graded. Once anyone has answered,
    # questions and the answer key are locked; text and marks can still change.
    answered = (
        db.query(models.StudentAnswer)
        .join(models.Question, models.StudentAnswer.question_id == models.Question.id)
        .filter(models.Question.exam_id == exam_id)
        .count()
    )
    live_attempts = (
        db.query(models.ExamSession)
        .filter(models.ExamSession.exam_id == exam_id,
                models.ExamSession.status.in_(["in_progress", "submitted", "auto_submitted"]))
        .count()
    )
    if live_attempts:
        added = [q for q in exam_data.questions if q.id is None]
        if added:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{live_attempts} candidate attempt(s) already exist for this assessment, so a question "
                    "cannot be added: anyone sitting it now would be graded out of a paper they never saw. "
                    "Create a new assessment instead."
                ),
            )
    if answered:
        incoming_q_ids = {q.id for q in exam_data.questions if q.id is not None}
        removed_questions = [q for q in exam.questions if q.id not in incoming_q_ids]
        if removed_questions:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{answered} answer(s) already exist for this assessment, so questions cannot be "
                    "removed. Candidates have answered them; create a new assessment instead."
                ),
            )
        for q_data in exam_data.questions:
            if q_data.id is None:
                continue
            current = next((q for q in exam.questions if q.id == q_data.id), None)
            if current is None:
                continue
            incoming_o_ids = {o.id for o in q_data.options if o.id is not None}
            if any(o.id not in incoming_o_ids for o in current.options):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{answered} answer(s) already exist for this assessment, so options cannot be "
                        "removed. Create a new assessment instead."
                    ),
                )
            key_before = {o.id: o.is_correct for o in current.options}
            for o_data in q_data.options:
                if o_data.id is not None and key_before.get(o_data.id) != o_data.is_correct:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"{answered} answer(s) already exist for this assessment, so the answer key "
                            "cannot change. Create a new assessment if the key was wrong."
                        ),
                    )

    exam.title = exam_data.title

    exam.start_time = st

    exam.end_time = et



    exam.duration_minutes = exam_data.duration_minutes

    exam.timer_type = exam_data.timer_type

    exam.default_marks = exam_data.default_marks

    exam.default_negative_marks = exam_data.default_negative_marks

    exam.passing_marks = exam_data.passing_marks



    incoming_q_ids = [q.id for q in exam_data.questions if q.id is not None]



    # Delete removed questions

    for existing_q in exam.questions:

        if existing_q.id not in incoming_q_ids:

            db.query(models.StudentAnswer).filter(models.StudentAnswer.question_id == existing_q.id).delete()

            db.delete(existing_q)



    # Update / Insert questions

    for q_data in exam_data.questions:

        if q_data.id is not None:

            q = db.query(models.Question).filter_by(id=q_data.id).first()

            if q:

                q.text = q_data.text

                q.marks = q_data.marks

                q.negative_marks = q_data.negative_marks

                q.time_limit_seconds = q_data.time_limit_seconds



                incoming_o_ids = [o.id for o in q_data.options if o.id is not None]

                for existing_o in q.options:

                    if existing_o.id not in incoming_o_ids:

                        db.query(models.StudentAnswer).filter(models.StudentAnswer.selected_option_id == existing_o.id).delete()

                        db.delete(existing_o)



                for o_data in q_data.options:

                    if o_data.id is not None:

                        o = db.query(models.Option).filter_by(id=o_data.id).first()

                        if o:

                            o.text = o_data.text

                            o.is_correct = o_data.is_correct

                    else:

                        new_o = models.Option(question_id=q.id, text=o_data.text, is_correct=o_data.is_correct)

                        db.add(new_o)

        else:

            new_q = models.Question(

                exam_id=exam.id,

                text=q_data.text,

                marks=q_data.marks,

                negative_marks=q_data.negative_marks,

                time_limit_seconds=q_data.time_limit_seconds

            )

            db.add(new_q)

            db.commit()

            db.refresh(new_q)

            for o_data in q_data.options:

                new_o = models.Option(question_id=new_q.id, text=o_data.text, is_correct=o_data.is_correct)

                db.add(new_o)



    db.commit()

    _audit(db, current_user, "teacher.exam.edit", "exam", exam_id, metadata={"title": exam.title})

    return {"status": "success"}



@router.get("/exam/{exam_id}/export", response_class=HTMLResponse)
def export_page(
    exam_id: int,
    request: Request,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    """Send this assessment's results to any external endpoint, and read them back."""
    import json as _json
    from modules.integrations.service import IntegrationService

    exam = _require_owned_exam(db, exam_id, current_user, status_code=403,
                               detail="Not authorized or Exam not found")
    org_id = exam.organization_id or current_user.organization_id
    cfg = IntegrationService.get_or_create_config(db, "custom_export", org_id)
    metadata = {}
    if cfg.config_metadata:
        try:
            metadata = _json.loads(cfg.config_metadata) or {}
        except Exception:
            metadata = {}

    mapping = metadata.get("field_mapping") or {}
    fields = [
        ("student_email", "Candidate email"),
        ("student_name", "Candidate name"),
        ("score", "Marks obtained"),
        ("total_marks", "Total marks"),
        ("percentage", "Percentage"),
        ("pass_fail_status", "Pass / fail"),
        ("exam_id", "Assessment id"),
        ("exam_title", "Assessment title"),
        ("submission_timestamp", "Submitted at"),
    ]

    records = (
        db.query(models.SyncRecord)
        .filter(models.SyncRecord.integration_name == "custom_export",
                models.SyncRecord.organization_id == org_id,
                models.SyncRecord.entity_type == "result")
        .order_by(models.SyncRecord.id.desc())
        .limit(25)
        .all()
    )
    sync_state = _servicenow_export_state(db, exam, provider_name="custom_export")

    return templates.TemplateResponse(request=request, name="teacher/exam_export.html", context={
        "user": current_user,
        "exam": exam,
        "config": cfg,
        "metadata": metadata,
        "fields": fields,
        "field_mapping": mapping,
        "records": records,
        "sync_state": sync_state,
        "message": request.query_params.get("message"),
        "error": request.query_params.get("error"),
        "result_count": db.query(models.ExamResult).filter_by(exam_id=exam.id).count(),
    })


@router.post("/exam/{exam_id}/export/save")
async def export_save(
    exam_id: int,
    request: Request,
    endpoint_url: str = Form(""),
    method: str = Form("POST"),
    payload_format: str = Form("json"),
    auth_type: str = Form("none"),
    auth_token: str = Form(""),
    auth_username: str = Form(""),
    auth_password: str = Form(""),
    api_key_header: str = Form("X-API-Key"),
    api_key: str = Form(""),
    headers_text: str = Form(""),
    is_enabled: Optional[str] = Form(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    import json as _json
    import urllib.parse as _urlparse
    from modules.integrations.service import IntegrationService

    exam = _require_owned_exam(db, exam_id, current_user, status_code=403,
                               detail="Not authorized or Exam not found")
    org_id = exam.organization_id or current_user.organization_id
    cfg = IntegrationService.get_or_create_config(db, "custom_export", org_id)

    # Field mapping comes in as <source field>__map=<their field name>.
    form = await request.form()
    mapping = {}
    for key, value in form.multi_items():
        if key.endswith("__map") and (value or "").strip():
            mapping[key[: -len("__map")]] = value.strip()

    headers = {}
    for line in (headers_text or "").splitlines():
        if ":" in line:
            name, _, value = line.partition(":")
            if name.strip():
                headers[name.strip()] = value.strip()

    credentials = {}
    if auth_type == "bearer":
        credentials = {"token": auth_token.strip()}
    elif auth_type == "basic":
        credentials = {"username": auth_username.strip(), "password": auth_password}
    elif auth_type == "api_key":
        credentials = {"header": api_key_header.strip() or "X-API-Key", "key": api_key.strip()}

    cfg.base_url = (endpoint_url or "").strip()
    cfg.auth_type = auth_type or "none"
    cfg.encrypted_credentials = _json.dumps(credentials) if credentials else None
    cfg.config_metadata = _json.dumps({
        "method": (method or "POST").upper(),
        "payload_format": (payload_format or "json").lower(),
        "headers": headers,
        "field_mapping": mapping,
    })
    cfg.is_enabled = is_enabled is not None
    db.commit()
    _audit(db, current_user, "exam.export.configure", "exam", exam.id, request=request,
           metadata={"endpoint": _urlparse.urlparse(cfg.base_url).netloc, "format": payload_format,
                     "enabled": cfg.is_enabled})
    return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?message=Export+settings+saved", status_code=302)


@router.post("/exam/{exam_id}/export/test")
def export_test(
    exam_id: int,
    request: Request,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    import urllib.parse as _urlparse
    from modules.integrations.service import IntegrationService
    from fastapi import HTTPException as _HTTPException

    try:
        out = IntegrationService.export_results_to(db, "custom_export", exam_id, current_user, dry_run=True)
        detail = (out.get("result") or {}).get("message") or "Dry run finished."
        message = f"Dry run: {detail} ({out.get('would_send', 0)} record(s) would be sent)"
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?message={_urlparse.quote(message)}", status_code=302)
    except _HTTPException as exc:
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?error={_urlparse.quote(str(exc.detail))}", status_code=302)
    except Exception as exc:
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?error={_urlparse.quote(str(exc)[:200])}", status_code=302)


@router.post("/exam/{exam_id}/export/run")
def export_run(
    exam_id: int,
    request: Request,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    import urllib.parse as _urlparse
    from modules.integrations.service import IntegrationService
    from fastapi import HTTPException as _HTTPException

    try:
        out = IntegrationService.export_results_to(db, "custom_export", exam_id, current_user)
        message = (f"Export {out.get('status')}: {out.get('records_synced', 0)} sent, "
                   f"{out.get('records_failed', 0)} failed")
        _audit(db, current_user, "exam.export.run", "exam", exam_id, request=request, metadata=out)
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?message={_urlparse.quote(message)}", status_code=302)
    except _HTTPException as exc:
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?error={_urlparse.quote(str(exc.detail))}", status_code=302)
    except Exception as exc:
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?error={_urlparse.quote(str(exc)[:200])}", status_code=302)


@router.post("/exam/{exam_id}/export/import")
def export_import(
    exam_id: int,
    request: Request,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    import urllib.parse as _urlparse
    from modules.integrations.service import IntegrationService
    from fastapi import HTTPException as _HTTPException

    try:
        out = IntegrationService.import_results_from(db, "custom_export", exam_id, current_user)
        message = (f"Imported: {out.get('records_read', 0)} record(s) read, {out.get('updated', 0)} matched, "
                   f"{out.get('unmatched_count', 0)} unmatched")
        _audit(db, current_user, "exam.export.import", "exam", exam_id, request=request, metadata=out)
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?message={_urlparse.quote(message)}", status_code=302)
    except _HTTPException as exc:
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?error={_urlparse.quote(str(exc.detail))}", status_code=302)
    except Exception as exc:
        return RedirectResponse(url=f"/teacher/exam/{exam_id}/export?error={_urlparse.quote(str(exc)[:200])}", status_code=302)


@router.post("/exam/{exam_id}/student/{student_id}/end_attempt")
def end_attempt(
    exam_id: int,
    student_id: int,
    request: Request,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    """End a candidate's attempt for them, graded as it stands.

    There was no way to do this at all: if a candidate's connection died
    mid-exam the teacher could only wait for the deadline. The attempt is
    finalized through the same path an auto-submit uses, so it produces exactly
    one submission, and the audit row says who ended it.
    """
    from fastapi import HTTPException as _HTTPException
    from routers.student_r import finalize_exam_session

    exam = _require_owned_exam(db, exam_id, current_user, status_code=403,
                               detail="Not authorized or Exam not found")
    student = db.query(models.User).filter(models.User.id == student_id).first()

    exam_session = db.query(models.ExamSession).filter(
        models.ExamSession.exam_id == exam_id,
        models.ExamSession.student_id == student_id,
        models.ExamSession.status == "in_progress",
    ).first()

    # A candidate who is actually sitting this exam can always be ended. The
    # monitor lists every in-progress session for the exam, so requiring group
    # membership here left a button that answered "candidate not found" for
    # anyone whose membership had changed since they started (seen live).
    if student is None:
        raise _HTTPException(status_code=404, detail="Candidate not found for this assessment")
    if exam_session is None and (
        student.role != "student" or not _student_in_exam_scope(db, exam, student)
    ):
        raise _HTTPException(status_code=404, detail="Candidate not found for this assessment")
    if exam_session is None:
        # Already ended, or never started: nothing to do, and saying so is the
        # honest answer rather than pretending an attempt was ended.
        return RedirectResponse(
            url=f"/teacher/exam/{exam_id}/monitor?message=No+attempt+in+progress+for+that+candidate",
            status_code=302,
        )

    submission = finalize_exam_session(
        db, exam_session, student, exam, submission_type="force_end"
    )
    db.commit()
    _audit(db, current_user, "exam.attempt.force_end", "exam", exam_id, request=request,
           metadata={"student_id": student_id, "submission_id": getattr(submission, "id", None)})
    return RedirectResponse(
        url=f"/teacher/exam/{exam_id}/monitor?message=Attempt+ended+for+{student.name}",
        status_code=302,
    )


@router.get("/exam/{exam_id}/monitor", response_class=HTMLResponse)

def monitor_exam_live(exam_id: int, request: Request, page: int = 1, page_size: int = Query(10, ge=1, le=200), db: Session = Depends(database.get_db), current_user: models.User = Depends(auth.require_teacher)):

    exam = _require_owned_exam(db, exam_id, current_user, status_code=403, detail="Not authorized or Exam not found")



    assigned_count = db.query(models.GroupMember).filter(models.GroupMember.group_id == exam.group_id).count()

    # The candidates come along in the same query, and only one page of rows is
    # built: the full list was 4.9 MB of HTML at 10,000 submissions.
    e_subs = (
        db.query(models.Submission)
        .options(joinedload(models.Submission.student))
        .filter(models.Submission.exam_id == exam_id)
        .all()
    )

    passing_marks = exam.passing_marks or 0

    # passing_marks is RAW MARKS (not percentage) stored in database

    live_submissions = []

    pass_c = 0



    for sub in e_subs:

        if sub.score >= passing_marks:

            pass_c += 1

        live_submissions.append({

            "name": sub.student.name if sub.student else "Unknown candidate",

            "score": round(sub.score, 2),

            "passed": sub.score >= passing_marks

        })



    live_submissions.sort(key=lambda x: x["score"], reverse=True)

    page_size = max(1, min(int(page_size or 10), 200))

    total_rows = len(live_submissions)

    total_pages = max(1, (total_rows + page_size - 1) // page_size)

    page = max(1, min(int(page or 1), total_pages))

    page_rows = live_submissions[(page - 1) * page_size:(page - 1) * page_size + page_size]

    # Who is still taking it right now: the only place a teacher can end an
    # attempt that has stalled. Bounded, because a whole cohort can be in flight.
    in_progress_rows = (
        db.query(models.ExamSession)
        .filter(models.ExamSession.exam_id == exam_id,
                models.ExamSession.status == "in_progress")
        .order_by(models.ExamSession.started_at)
        .limit(50)
        .all()
    )
    in_progress_ids = [row.student_id for row in in_progress_rows]
    names = {
        user.id: user.name
        for user in db.query(models.User).filter(models.User.id.in_(in_progress_ids or [0])).all()
    }

    in_progress_count = (
        db.query(func.count(models.ExamSession.id))
        .filter(models.ExamSession.exam_id == exam_id,
                models.ExamSession.status == "in_progress")
        .scalar()
    ) or 0

    in_progress = []
    for session_row in in_progress_rows:
        deadline = to_utc(session_row.overall_deadline)
        in_progress.append({
            "student_id": session_row.student_id,
            "name": names.get(session_row.student_id) or f"Candidate {session_row.student_id}",
            "started_at": to_utc(session_row.started_at),
            "deadline": deadline,
            "minutes_left": max(0, int((deadline - utc_now()).total_seconds() // 60)) if deadline else None,
        })

    message = request.query_params.get("message")

    return templates.TemplateResponse(request=request, name="teacher/exam_monitor.html", context={

        "message": message,

        "in_progress": in_progress,

        "in_progress_count": in_progress_count,

        "user": current_user,

        "exam": exam,

        "assigned_count": assigned_count,

        "total_subs": len(e_subs),

        "pass_count": pass_c,

        "fail_count": len(e_subs) - pass_c,

        "live_submissions": page_rows,

        "page": page,

        "page_size": page_size,

        "total_pages": total_pages,

        "page_window": _page_window(page, total_pages)

    })





@router.post("/exam/{exam_id}/release_results")

def toggle_release_results_teacher(

    exam_id: int,

    request: Request,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    from modules.evaluation.service import EvaluationService

    exam = _require_owned_exam(db, exam_id, current_user, status_code=403,

                              detail="Not authorized", allow_creator=True)



    new_release_state = not (exam.results_released or False)

    EvaluationService.toggle_result_release(db, exam.id, new_release_state, current_user)

    return RedirectResponse(url=f"/teacher/exam/{exam_id}/monitor", status_code=302)


@router.get("/api/announcements/{announcement_id}/delivery_status")

def announcement_delivery_status(
    announcement_id: int,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    """Progress of one announcement's delivery.

    A small announcement is delivered inside the request; a large one becomes a
    job, and this is where the page asks how far it has got.
    """
    announcement = db.query(models.Announcement).filter_by(id=announcement_id).first()
    if announcement is None:
        raise HTTPException(status_code=404, detail="Announcement not found")
    if (announcement.organization_id != current_user.organization_id
            and current_user.role != "super_admin"):
        raise HTTPException(status_code=403, detail="Not authorized")

    job = (
        db.query(models.NotificationFanoutJob)
        .filter(models.NotificationFanoutJob.announcement_id == announcement_id)
        .order_by(models.NotificationFanoutJob.id.desc())
        .first()
    )
    if job is None:
        # Same shape as the job branch, so the page can read one contract
        # whichever path delivered the announcement.
        return {
            "job_id": None,
            "kind": "announcement",
            "event_type": None,
            "exam_id": None,
            "status": "sent" if announcement.status == "sent" else announcement.status,
            "total_candidates": announcement.recipient_count or 0,
            "processed_candidates": announcement.recipient_count or 0,
            "notified": announcement.recipient_count or 0,
            "skipped": 0,
            "percent": 100 if announcement.status == "sent" else 0,
            "error_message": None,
            "announcement_status": announcement.status,
        }

    from modules.notifications.fanout import status_payload

    payload = status_payload(job)
    payload["announcement_status"] = announcement.status
    return payload


@router.get("/api/exam/{exam_id}/release_status")

def release_status(
    exam_id: int,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_teacher)
):
    """Progress of the result-release notifications for one assessment.

    The release itself is instant; the notifications go out from the worker, so
    the monitor page asks here whether the cohort has been told.
    """
    _require_owned_exam(db, exam_id, current_user, status_code=403, detail="Not authorized", allow_creator=True)

    job = (
        db.query(models.NotificationFanoutJob)
        .filter(models.NotificationFanoutJob.exam_id == exam_id)
        .order_by(models.NotificationFanoutJob.id.desc())
        .first()
    )
    if job is None:
        return {"status": "none"}

    from modules.notifications.fanout import status_payload

    return status_payload(job)





# =============================================================================

# PHASE 9: EXAMINER ANNOUNCEMENTS UI

# =============================================================================



@router.get("/announcements", response_class=HTMLResponse)

def view_announcements_page(

    request: Request,

    page: int = 1,

    page_size: int = Query(25, ge=1, le=200),

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    import json

    from modules.notifications.service import NotificationService



    # Fetch examiner's groups and exams

    groups = _my_groups(db, current_user)

    group_ids = [g.id for g in groups]

    exams = db.query(models.Exam).filter(models.Exam.group_id.in_(group_ids)).all() if group_ids else []



    groups_json = [{"id": g.id, "name": g.name} for g in groups]

    exams_json = [{"id": e.id, "title": e.title} for e in exams]



    # Paged, and the count is the whole history: the page used to ask for the
    # first 50 and had no way to reach the fifty-first.
    page = max(1, int(page or 1))

    page_size = max(1, min(int(page_size or 25), 100))

    announcements, announcement_total = NotificationService.list_announcements(
        db, current_user, page=page, page_size=page_size
    )

    announcement_total = int(announcement_total or 0)

    announcement_pages = max(1, (announcement_total + page_size - 1) // page_size)



    message = request.query_params.get("message")

    error = request.query_params.get("error")



    return templates.TemplateResponse(request=request, name="teacher/announcements.html", context={

        "user": current_user,

        "announcements": announcements,

        "announcement_total": announcement_total,

        "page": page,

        "page_size": page_size,

        "total_pages": announcement_pages,

        "page_window": _page_window(page, announcement_pages),

        "groups_json": groups_json,

        "exams_json": exams_json,

        "message": message,

        "error": error

    })





@router.post("/announcements")

def handle_post_announcement(

    request: Request,

    title: str = Form(...),

    content: str = Form(...),

    target_type: str = Form(...),

    target_id: Optional[int] = Form(None),

    channel: str = Form("both"),

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_teacher)

):

    from modules.notifications.service import NotificationService

    from modules.notifications.schemas import AnnouncementCreateRequest

    try:

        req = AnnouncementCreateRequest(

            title=title,

            content=content,

            target_type=target_type,

            target_id=target_id,

            channel=channel

        )

        NotificationService.send_announcement(db, req, current_user)

        return RedirectResponse(url="/teacher/announcements?message=Announcement+broadcast+successfully!", status_code=302)

    except Exception as e:

        import urllib.parse

        err_msg = urllib.parse.quote(str(e))

        return RedirectResponse(url=f"/teacher/announcements?error={err_msg}", status_code=302)
