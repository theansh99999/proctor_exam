"""
routers/admin_r.py
------------------
HTML UI Routes for Phase 10: Platform Administration & System Configuration.
"""
from fastapi import APIRouter, Request, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from typing import Optional

import database
import models
import auth
from core.rbac import is_super_admin, is_org_admin
from core.templates import templates
from modules.admin.service import AdminService

router = APIRouter(prefix="/admin", tags=["Admin UI"])


def require_admin_ui(request: Request, db: Session = Depends(database.get_db)) -> models.User:
    user = auth.require_auth(request, db)
    if not is_org_admin(user) and not is_super_admin(user):
        raise HTTPException(status_code=403, detail="Admin authorization required.")
    return user


def require_super_admin_ui(request: Request, db: Session = Depends(database.get_db)) -> models.User:
    user = auth.require_auth(request, db)
    if not is_super_admin(user):
        raise HTTPException(status_code=403, detail="Super Admin authorization required.")
    return user


# ── Super Admin Dashboard ──────────────────────────────────────────────────────

@router.get("/dashboard", response_class=HTMLResponse)
def admin_dashboard(
    request: Request,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(require_super_admin_ui)
):
    stats = AdminService.get_super_admin_dashboard(db, current_user)
    return templates.TemplateResponse(
        request=request,
        name="admin/dashboard.html",
        context={
            "user": current_user,
            "is_super_admin": True,
            "stats": stats
        }
    )


# ── Organizations Management ───────────────────────────────────────────────────

@router.get("/organizations", response_class=HTMLResponse)
def admin_organizations(
    request: Request,
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=100),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(require_admin_ui)
):
    orgs, total_count, total_pages = AdminService.list_organizations_paginated(
        db, current_user, status_filter=status, search=search, page=page, page_size=page_size
    )
    return templates.TemplateResponse(
        request=request,
        name="admin/organizations.html",
        context={
            "user": current_user,
            "is_super_admin": is_super_admin(current_user),
            "orgs": orgs,
            "status_filter": status,
            "search": search,
            "current_page": page,
            "total_pages": total_pages,
            "total_count": total_count,
            "page_size": page_size
        }
    )


# ── User Administration ────────────────────────────────────────────────────────

@router.get("/users", response_class=HTMLResponse)
def admin_users(
    request: Request,
    org_id: Optional[int] = Query(None),
    role: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(require_admin_ui)
):
    users, total_count, total_pages = AdminService.list_users_paginated(
        db=db,
        current_user=current_user,
        org_id=org_id,
        role=role,
        status_filter=status,
        search=search,
        page=page,
        page_size=page_size
    )
    org_list = db.query(models.Organization).order_by(models.Organization.name).all() if is_super_admin(current_user) else []

    return templates.TemplateResponse(
        request=request,
        name="admin/users.html",
        context={
            "user": current_user,
            "is_super_admin": is_super_admin(current_user),
            "users": users,
            "org_list": org_list,
            "current_org_id": org_id,
            "role_filter": role,
            "status_filter": status,
            "search": search,
            "current_page": page,
            "total_pages": total_pages,
            "total_count": total_count,
            "page_size": page_size
        }
    )


# ── Platform Configuration ─────────────────────────────────────────────────────

@router.get("/settings/platform", response_class=HTMLResponse)
def admin_platform_settings(
    request: Request,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(require_super_admin_ui)
):
    configs = AdminService.get_platform_configs(db, current_user)
    return templates.TemplateResponse(
        request=request,
        name="admin/platform_settings.html",
        context={
            "user": current_user,
            "is_super_admin": True,
            "configs": configs
        }
    )


# ── Organization Configuration ─────────────────────────────────────────────────

@router.get("/settings/org", response_class=HTMLResponse)
def admin_org_settings(
    request: Request,
    org_id: Optional[int] = Query(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(require_admin_ui)
):
    target_org_id = org_id or current_user.organization_id
    if not target_org_id:
        raise HTTPException(status_code=400, detail="Organization ID required.")

    org = AdminService.get_organization(db, target_org_id, current_user)
    configs = AdminService.get_org_configs(db, target_org_id, current_user)

    return templates.TemplateResponse(
        request=request,
        name="admin/org_settings.html",
        context={
            "user": current_user,
            "is_super_admin": is_super_admin(current_user),
            "org": org,
            "configs": configs
        }
    )


# ── Organization Results ───────────────────────────────────────────────────────

@router.get("/results", response_class=HTMLResponse)
def admin_results(
    request: Request,
    teacher_id: Optional[int] = Query(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(require_admin_ui)
):
    """
    Assessment results for the whole organization.

    The organization head sees every teacher's assessments with their candidates'
    pass and fail counts, and can open any assessment's existing results page.
    A super admin sees every organization.
    """
    super_admin = is_super_admin(current_user)

    exam_query = db.query(models.Exam)
    if not super_admin and current_user.organization_id:
        exam_query = exam_query.filter(models.Exam.organization_id == current_user.organization_id)
    exams = exam_query.order_by(models.Exam.id.desc()).all()

    # Teacher for each assessment: the creator, or the group's teacher.
    group_ids = [e.group_id for e in exams if e.group_id]
    groups = {g.id: g for g in db.query(models.Group).filter(models.Group.id.in_(group_ids)).all()} if group_ids else {}
    teacher_ids = {e.creator_id for e in exams if e.creator_id} | {g.teacher_id for g in groups.values() if g.teacher_id}
    teachers = {u.id: u for u in db.query(models.User).filter(models.User.id.in_(teacher_ids)).all()} if teacher_ids else {}

    exam_ids = [e.id for e in exams]
    submissions = (
        db.query(models.Submission).filter(models.Submission.exam_id.in_(exam_ids)).all()
        if exam_ids else []
    )
    by_exam = {}
    for submission in submissions:
        by_exam.setdefault(submission.exam_id, []).append(submission)

    rows = []
    for exam in exams:
        group = groups.get(exam.group_id)
        teacher = teachers.get(exam.creator_id) or (teachers.get(group.teacher_id) if group else None)
        if teacher_id and (teacher is None or teacher.id != teacher_id):
            continue
        exam_submissions = by_exam.get(exam.id, [])
        passing = exam.passing_marks or 0.0
        passed = sum(1 for s in exam_submissions if (s.score or 0) >= passing) if passing > 0 else 0
        failed = len(exam_submissions) - passed
        scores = [s.score or 0 for s in exam_submissions]
        rows.append({
            "exam": exam,
            "teacher_name": teacher.name if teacher else "Unassigned",
            "teacher_id": teacher.id if teacher else None,
            "group_name": group.name if group else "Direct",
            "candidates": len(exam_submissions),
            "passed": passed,
            "failed": failed,
            "average": round(sum(scores) / len(scores), 2) if scores else 0.0,
            "passing_marks": passing,
        })

    teacher_list = sorted(teachers.values(), key=lambda u: (u.name or "").lower())

    return templates.TemplateResponse(
        request=request,
        name="admin/results.html",
        context={
            "user": current_user,
            "is_super_admin": super_admin,
            "rows": rows,
            "teacher_list": teacher_list,
            "current_teacher_id": teacher_id,
            "total_assessments": len(rows),
            "total_candidates": sum(r["candidates"] for r in rows),
            "total_passed": sum(r["passed"] for r in rows),
            "total_failed": sum(r["failed"] for r in rows),
        }
    )


# ── Audit Trail ────────────────────────────────────────────────────────────────

@router.get("/audit-logs", response_class=HTMLResponse)
def admin_audit_logs(
    request: Request,
    org_id: Optional[int] = Query(None),
    action: Optional[str] = Query(None),
    entity_type: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(require_admin_ui)
):
    logs, total_count, total_pages = AdminService.get_audit_logs_paginated(
        db=db,
        current_user=current_user,
        org_id=org_id,
        action=action,
        entity_type=entity_type,
        page=page,
        page_size=page_size
    )
    org_list = db.query(models.Organization).order_by(models.Organization.name).all() if is_super_admin(current_user) else []

    return templates.TemplateResponse(
        request=request,
        name="admin/audit_logs.html",
        context={
            "user": current_user,
            "is_super_admin": is_super_admin(current_user),
            "logs": logs,
            "org_list": org_list,
            "current_org_id": org_id,
            "action_filter": action,
            "entity_filter": entity_type,
            "current_page": page,
            "total_pages": total_pages,
            "total_count": total_count,
            "page_size": page_size
        }
    )


# ── Activity Monitoring ────────────────────────────────────────────────────────

@router.get("/activity", response_class=HTMLResponse)
def admin_activity(
    request: Request,
    org_id: Optional[int] = Query(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(require_admin_ui)
):
    data = AdminService.get_activity_monitoring(db, current_user, org_id=org_id)
    return templates.TemplateResponse(
        request=request,
        name="admin/activity.html",
        context={
            "user": current_user,
            "is_super_admin": is_super_admin(current_user),
            "data": data
        }
    )
