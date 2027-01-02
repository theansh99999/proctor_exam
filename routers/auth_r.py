import logging

from fastapi import APIRouter, Request, Depends, status, Form, Response, Query, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session
from typing import Optional
import models, schemas, auth, database
from datetime import timedelta
import csrf as csrf_module
from limiter import limiter
from core.rbac import  is_super_admin, get_dashboard_url
from core.templates import templates
from core.config import COOKIE_SECURE, COOKIE_SAMESITE
from modules.admin.service import AdminService

logger = logging.getLogger("examproctor.auth")

router = APIRouter(tags=["UI Auth"])



# ── Allowed roles that can self-register via public form ───────────────────────

# Teachers/Examiners must be created by an existing admin/teacher — not via public form.

ALLOWED_SELF_REGISTER_ROLES = {"student", "candidate"}



# ── Login ──────────────────────────────────────────────────────────────────────



@router.get("/login", response_class=HTMLResponse)

def login_page(request: Request):

    csrf_token = csrf_module.generate_csrf_token(request)

    return templates.TemplateResponse(

        request=request, name="auth/login.html",

        context={"csrf_token": csrf_token}

    )



def _get_client_ip(req: Request) -> Optional[str]:

    f = req.headers.get("X-Forwarded-For")

    if f:

        return f.split(",")[0].strip()

    return req.client.host if req.client else None



@router.post("/login")

@limiter.limit("15/minute")

def login_submit(

    request: Request,

    response: Response,

    email: str = Form(...),

    password: str = Form(...),

    csrf_token: Optional[str] = Form(None),

    db: Session = Depends(database.get_db)

):

    # CSRF verification: missing or invalid token raises HTTP 403

    csrf_module.csrf_protect(request, csrf_token)

    client_ip = _get_client_ip(request)



    user = db.query(models.User).filter(models.User.email == email).first()

    if not user or not auth.verify_password(password, user.password_hash):

        try:

            AdminService.log_audit(

                db=db,

                action="auth.login_failed",

                entity_type="auth",

                entity_id=email,

                ip_address=client_ip,

                metadata={"reason": "invalid_credentials", "attempted_email": email}

            )

        except Exception:

            # Swallowed on purpose: the request must not fail because
            # an audit row, a revocation or a session cleanup did. It is
            # logged, so a security step that silently does nothing is at
            # least visible in the log.
            logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

        new_csrf = csrf_module.generate_csrf_token(request)

        return templates.TemplateResponse(

            request=request, name="auth/login.html",

            context={"error": "Invalid email or password.", "csrf_token": new_csrf, "email": email},

            status_code=200

        )



    # Check user suspended or inactive

    if getattr(user, "is_suspended", False) or not getattr(user, "is_active", True):

        try:

            AdminService.log_audit(

                db=db,

                action="auth.login_failed",

                entity_type="auth",

                entity_id=str(user.id),

                actor_id=user.id,

                org_id=user.organization_id,

                ip_address=client_ip,

                metadata={"reason": "account_suspended_or_inactive", "email": user.email}

            )

        except Exception:

            # Swallowed on purpose: the request must not fail because
            # an audit row, a revocation or a session cleanup did. It is
            # logged, so a security step that silently does nothing is at
            # least visible in the log.
            logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

        new_csrf = csrf_module.generate_csrf_token(request)

        return templates.TemplateResponse(

            request=request, name="auth/login.html",

            context={"error": "Your account has been suspended or deactivated. Please contact support.", "csrf_token": new_csrf, "email": email},

            status_code=200

        )



    # Check organization suspended or inactive (unless super_admin)

    if not is_super_admin(user) and user.organization_id:

        org = db.query(models.Organization).filter(models.Organization.id == user.organization_id).first()

        if org and (getattr(org, "is_suspended", False) or not getattr(org, "is_active", True)):

            try:

                AdminService.log_audit(

                    db=db,

                    action="auth.login_failed",

                    entity_type="auth",

                    entity_id=str(user.id),

                    actor_id=user.id,

                    org_id=org.id,

                    ip_address=client_ip,

                    metadata={"reason": "org_suspended_or_inactive", "org_id": org.id, "email": user.email}

                )

            except Exception:

                # Swallowed on purpose: the request must not fail because
                # an audit row, a revocation or a session cleanup did. It is
                # logged, so a security step that silently does nothing is at
                # least visible in the log.
                logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

            new_csrf = csrf_module.generate_csrf_token(request)

            return templates.TemplateResponse(

                request=request, name="auth/login.html",

                context={"error": "Your organization is currently deactivated or suspended. Access restricted.", "csrf_token": new_csrf},

                status_code=200

            )



    # Successful login audit

    try:

        AdminService.log_audit(

            db=db,

            action="auth.login",

            entity_type="auth",

            entity_id=str(user.id),

            actor_id=user.id,

            org_id=user.organization_id,

            ip_address=client_ip,

            metadata={"email": user.email, "role": user.role}

        )

    except Exception:

        # Swallowed on purpose: the request must not fail because
        # an audit row, a revocation or a session cleanup did. It is
        # logged, so a security step that silently does nothing is at
        # least visible in the log.
        logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)



    access_token_expires = timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)

    access_token = auth.create_access_token(

        data={

            "sub": user.email,

            "role": user.role,

            # The revocation counter this token is valid against. Raising

            # users.token_version invalidates it (password change, sign out

            # everywhere).

            "ver": getattr(user, "token_version", 0) or 0,

        },

        expires_delta=access_token_expires

    )



    # Route through centralized role-aware dashboard resolution
    redirect_url = get_dashboard_url(user)

    res = RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)
    # The cookie must carry the flags the deployment configured. Hardcoding
    # samesite here and never setting `secure` meant the session cookie travelled
    # over plain HTTP even in production, where COOKIE_SECURE defaults to true.
    res.set_cookie(
        key="access_token",
        value=f"Bearer {access_token}",
        httponly=True,
        secure=COOKIE_SECURE,
        samesite=COOKIE_SAMESITE,
        max_age=auth.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
    # The refresh token is single-use and rotates on every exchange, so a copy
    # taken from the browser is only useful once - and a second use is a signal
    # that it was stolen.
    refresh_token = auth.create_refresh_token(user)
    res.set_cookie(
        key="refresh_token",
        value=refresh_token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite=COOKIE_SAMESITE,
        max_age=auth.REFRESH_TOKEN_TTL_DAYS * 86400,
    )
    return res





@router.post("/auth/refresh")

def refresh_session(request: Request, db: Session = Depends(database.get_db)):

    """Exchange a refresh token for a new access token and a new refresh token.

    Rotation with reuse detection: each refresh token is single use. If a token
    that was already exchanged comes back, either it was stolen or the real
    client is replaying it - both mean the chain is compromised, so every
    session for that user is ended (token_version bump) and the request fails.
    """

    from core import token_revocation

    raw = request.cookies.get("refresh_token") or ""

    claims = auth.decode_token_claims(raw) if raw else None

    if not claims or claims.get("purpose") != "refresh":

        raise HTTPException(status_code=401, detail="No valid refresh token")

    jti = claims.get("jti") or ""

    if token_revocation.refresh_was_used(jti) or token_revocation.is_revoked(jti):

        # Replay: kill the chain.
        try:

            user = db.query(models.User).filter(models.User.email == claims.get("sub")).first()

            if user:

                token_revocation.bump_token_version(db, user)

        except Exception:

            # Swallowed on purpose: the request must not fail because
            # an audit row, a revocation or a session cleanup did. It is
            # logged, so a security step that silently does nothing is at
            # least visible in the log.
            logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

        raise HTTPException(status_code=401, detail="Refresh token already used; all sessions ended")

    try:

        user = auth.get_user_from_claims(claims, db)

    except Exception:

        raise HTTPException(status_code=401, detail="Refresh token rejected")

    token_revocation.mark_refresh_used(jti, float(claims.get("exp") or 0))

    access_token = auth.create_access_token(

        data={"sub": user.email, "role": user.role, "ver": getattr(user, "token_version", 0) or 0},

        expires_delta=timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES),

    )

    response = JSONResponse({"status": "ok", "expires_in": auth.ACCESS_TOKEN_EXPIRE_MINUTES * 60})

    response.set_cookie("access_token", f"Bearer {access_token}", httponly=True,

                        secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE,

                        max_age=auth.ACCESS_TOKEN_EXPIRE_MINUTES * 60)

    response.set_cookie("refresh_token", auth.create_refresh_token(user), httponly=True,

                        secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE,

                        max_age=auth.REFRESH_TOKEN_TTL_DAYS * 86400)

    return response


# ── Register ───────────────────────────────────────────────────────────────────



@router.get("/register", response_class=HTMLResponse)

def register_page(request: Request):

    csrf_token = csrf_module.generate_csrf_token(request)

    return templates.TemplateResponse(

        request=request, name="auth/register.html",

        context={"csrf_token": csrf_token}

    )



@router.post("/register")

@limiter.limit("10/minute")

def register_submit(

    request: Request,

    email: str = Form(...),

    password: str = Form(...),

    name: str = Form(...),

    role: str = Form(...),

    csrf_token: Optional[str] = Form(None),

    db: Session = Depends(database.get_db)

):

    # ── CSRF check: missing or invalid token raises HTTP 403 ─────────────────

    csrf_module.csrf_protect(request, csrf_token)



    # ── Role validation: only 'student' allowed via public form ─────────────

    if role not in ALLOWED_SELF_REGISTER_ROLES:

        new_csrf = csrf_module.generate_csrf_token(request)

        return templates.TemplateResponse(

            request=request, name="auth/register.html",

            context={

                "error": "Public registration is only available for students. Contact your teacher to get a teacher account.",

                "csrf_token": new_csrf

            },

            status_code=200

        )



        # Password strength: minimum 8 characters, and short enough for bcrypt
    too_long = auth.password_length_error(password)
    if too_long:
        new_csrf = csrf_module.generate_csrf_token(request)
        return templates.TemplateResponse(
            request=request, name="auth/register.html",
            context={"error": too_long, "csrf_token": new_csrf, "email": email, "name": name},
            status_code=200
        )

# ── Password strength: minimum 8 characters ─────────────────────────────

    if len(password) < 8:

        new_csrf = csrf_module.generate_csrf_token(request)

        return templates.TemplateResponse(

            request=request, name="auth/register.html",

            context={"error": "Password must be at least 8 characters long.", "csrf_token": new_csrf, "email": email, "name": name},

            status_code=200

        )



    # ── Duplicate email check ────────────────────────────────────────────────

    existing = db.query(models.User).filter(models.User.email == email).first()

    if existing:

        new_csrf = csrf_module.generate_csrf_token(request)

        return templates.TemplateResponse(

            request=request, name="auth/register.html",

            context={"error": "Email is already registered.", "csrf_token": new_csrf, "email": email, "name": name},

            status_code=200

        )



    new_user = models.User(

        email=email,

        password_hash=auth.get_password_hash(password),

        name=name,

        role="student"  # Always force 'student' regardless of form value

    )

    db.add(new_user)

    db.commit()

    return RedirectResponse(url="/login?msg=Registered+successfully", status_code=status.HTTP_302_FOUND)





# ── Dashboard redirect ─────────────────────────────────────────────────────────



@router.get("/dashboard")
def redirect_dashboard(current_user: models.User = Depends(auth.require_auth)):
    return RedirectResponse(url=get_dashboard_url(current_user), status_code=status.HTTP_302_FOUND)





# ── Logout ─────────────────────────────────────────────────────────────────────



@router.get("/logout")

def logout(request: Request, db: Session = Depends(database.get_db)):

    try:

        user = auth.get_current_user_cookie(request, db)

        if user:

            AdminService.log_audit(

                db=db,

                action="auth.logout",

                entity_type="auth",

                entity_id=str(user.id),

                actor_id=user.id,

                org_id=user.organization_id,

                ip_address=request.client.host if request.client else None,

                metadata={"email": user.email}

            )

    except Exception:

        # Swallowed on purpose: the request must not fail because
        # an audit row, a revocation or a session cleanup did. It is
        # logged, so a security step that silently does nothing is at
        # least visible in the log.
        logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

    # Logout has to end the session, not just the cookie. The token stays
    # signed and valid until its exp, so its jti is denied for exactly that
    # long: a copy in the browser history, a proxy log or a stolen cookie is
    # useless afterwards.
    try:

        raw = request.cookies.get("access_token") or ""

        if raw.startswith("Bearer "):

            raw = raw.split(" ", 1)[1]

        claims = auth.decode_token_claims(raw) if raw else None

        if claims and claims.get("jti"):

            from core import token_revocation

            token_revocation.revoke_token(claims["jti"], float(claims.get("exp") or 0))

    except Exception:

        # Swallowed on purpose: the request must not fail because
        # an audit row, a revocation or a session cleanup did. It is
        # logged, so a security step that silently does nothing is at
        # least visible in the log.
        logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

    try:

        refresh_raw = request.cookies.get("refresh_token") or ""

        refresh_claims = auth.decode_token_claims(refresh_raw) if refresh_raw else None

        if refresh_claims and refresh_claims.get("jti"):

            from core import token_revocation

            token_revocation.revoke_token(refresh_claims["jti"], float(refresh_claims.get("exp") or 0))

    except Exception:

        # Swallowed on purpose: the request must not fail because
        # an audit row, a revocation or a session cleanup did. It is
        # logged, so a security step that silently does nothing is at
        # least visible in the log.
        logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

    res = RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)

    res.delete_cookie("access_token")

    res.delete_cookie("refresh_token")

    return res





# ── Profile ────────────────────────────────────────────────────────────────────



@router.get("/profile", response_class=HTMLResponse)

def user_profile(

    request: Request,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_auth)

):

    return templates.TemplateResponse(

        request=request, name="auth/profile.html",

        context={"user": current_user}

    )





# ── Settings ───────────────────────────────────────────────────────────────────



@router.get("/settings", response_class=HTMLResponse)

def user_settings(

    request: Request,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_auth)

):

    csrf_token = csrf_module.generate_csrf_token(request)

    return templates.TemplateResponse(

        request=request, name="auth/settings.html",

        context={"user": current_user, "csrf_token": csrf_token}

    )



@router.post("/settings")
def update_settings(
    request: Request,
    name: str = Form(...),
    current_password: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    csrf_token: Optional[str] = Form(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_auth)
):
    # ── CSRF check ──────────────────────────────────────────────────────────
    csrf_module.csrf_protect(request, csrf_token)

    old_name = current_user.name
    current_user.name = name.strip()

    # ── Password change requires current password and matching confirmation ───
    if password.strip():
        if not current_password.strip():
            csrf_token_new = csrf_module.generate_csrf_token(request)
            return templates.TemplateResponse(
                request=request, name="auth/settings.html",
                context={
                    "user": current_user,
                    "error": "Current password is required to set a new password.",
                    "csrf_token": csrf_token_new
                },
                status_code=400
            )
        if not auth.verify_password(current_password, current_user.password_hash):
            csrf_token_new = csrf_module.generate_csrf_token(request)
            return templates.TemplateResponse(
                request=request, name="auth/settings.html",
                context={
                    "user": current_user,
                    "error": "Current password is incorrect.",
                    "csrf_token": csrf_token_new
                },
                status_code=400
            )
        too_long = auth.password_length_error(password.strip())
        if too_long:
            new_csrf = csrf_module.generate_csrf_token(request)
            return templates.TemplateResponse(
                request=request, name="auth/settings.html",
                context={"user": current_user, "error": too_long, "csrf_token": new_csrf},
                status_code=200
            )

        if password.strip() != confirm_password.strip():
            csrf_token_new = csrf_module.generate_csrf_token(request)
            return templates.TemplateResponse(
                request=request, name="auth/settings.html",
                context={
                    "user": current_user,
                    "error": "New password and password confirmation do not match.",
                    "csrf_token": csrf_token_new
                },
                status_code=400
            )
        if len(password.strip()) < 8:
            csrf_token_new = csrf_module.generate_csrf_token(request)
            return templates.TemplateResponse(
                request=request, name="auth/settings.html",
                context={
                    "user": current_user,
                    "error": "New password must be at least 8 characters long.",
                    "csrf_token": csrf_token_new
                },
                status_code=400
            )
        current_user.password_hash = auth.get_password_hash(password.strip())
        try:
            AdminService.log_audit(
                db=db,
                action="auth.password_update",
                entity_type="user",
                entity_id=str(current_user.id),
                actor_id=current_user.id,
                org_id=current_user.organization_id,
                metadata={"email": current_user.email}
            )
        except Exception:
            # Swallowed on purpose: the notification is best effort.
            logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

    if old_name != current_user.name:
        try:
            AdminService.log_audit(
                db=db,
                action="auth.profile_update",
                entity_type="user",
                entity_id=str(current_user.id),
                actor_id=current_user.id,
                org_id=current_user.organization_id,
                metadata={"email": current_user.email, "old_name": old_name, "new_name": current_user.name}
            )
        except Exception:
            # Swallowed on purpose: the notification is best effort.
            logger.debug("[AUTH] non-fatal failure ignored", exc_info=True)

    db.commit()
    return RedirectResponse(url="/settings?msg=updated", status_code=302)





# =============================================================================

# PHASE 9: NOTIFICATION CENTER & PREFERENCES UI

# =============================================================================



@router.get("/notifications", response_class=HTMLResponse)
def notification_center_page(
    request: Request,
    category: Optional[str] = None,
    page: int = Query(1, ge=1),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.require_auth)
):
    import math
    from modules.notifications.service import NotificationService
    page_size = 15
    notifs, total_count, unread_count = NotificationService.list_notifications(
        db=db,
        current_user=current_user,
        category=category,
        page=page,
        page_size=page_size
    )
    total_pages = max(1, math.ceil(total_count / page_size)) if total_count > 0 else 1
    return templates.TemplateResponse(
        request=request,
        name="notifications/index.html",
        context={
            "user": current_user,
            "notifications": notifs,
            "selected_category": category,
            "current_page": page,
            "total_pages": total_pages,
            "total_count": total_count,
            "unread_count": unread_count,
            "page_size": page_size
        }
    )





@router.get("/notifications/preferences", response_class=HTMLResponse)

def notification_preferences_page(

    request: Request,

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_auth)

):

    from modules.notifications.service import NotificationService

    pref = NotificationService.get_or_create_preferences(db, current_user.id, current_user.organization_id)

    message = request.query_params.get("message")

    return templates.TemplateResponse(

        request=request,

        name="notifications/preferences.html",

        context={

            "user": current_user,

            "preferences": pref,

            "message": message

        }

    )





@router.post("/notifications/preferences")

def handle_notification_preferences_submit(

    request: Request,

    in_app_enabled: Optional[str] = Form(None),

    email_enabled: Optional[str] = Form(None),

    reminders_enabled: Optional[str] = Form(None),

    results_enabled: Optional[str] = Form(None),

    announcements_enabled: Optional[str] = Form(None),

    db: Session = Depends(database.get_db),

    current_user: models.User = Depends(auth.require_auth)

):

    from modules.notifications.service import NotificationService

    from modules.notifications.schemas import NotificationPreferenceUpdate



    update_data = NotificationPreferenceUpdate(

        in_app_enabled=(in_app_enabled is not None),

        email_enabled=(email_enabled is not None),

        reminders_enabled=(reminders_enabled is not None),

        results_enabled=(results_enabled is not None),

        announcements_enabled=(announcements_enabled is not None)

    )

    NotificationService.update_preferences(db, current_user.id, update_data, current_user)

    return RedirectResponse(url="/notifications/preferences?message=Preferences+saved+successfully!", status_code=302)
