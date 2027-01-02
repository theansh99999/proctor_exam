"""
Email Notification Service
--------------------------
Uses Python's built-in smtplib (no extra pip install needed).
Configured via .env:
    MAIL_USERNAME — Gmail address
    MAIL_PASSWORD — Gmail App Password (16-char, not your normal password)
    MAIL_FROM     — Sender display string, e.g. "ExamProctor <you@gmail.com>"
"""

import smtplib
import os
import traceback
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from datetime import datetime

# ── Config ─────────────────────────────────────────────────────────────────────
#
# This module used to hardcode smtp.gmail.com:587, ignore MAIL_SERVER/MAIL_PORT,
# open a socket with no timeout, and ignore MOCK_EMAIL entirely - so a "mock
# email" test that created an exam sent real mail. It also opened one SMTP
# connection per recipient, which for a 100-student cohort meant 100 sequential
# connections on a request thread.
from core.config import (  # noqa: E402
    MAIL_SERVER,
    MAIL_PORT,
    MAIL_FROM as CONFIG_MAIL_FROM,
    MAIL_USERNAME as CONFIG_MAIL_USERNAME,
    MAIL_PASSWORD as CONFIG_MAIL_PASSWORD,
    MAIL_TLS,
    MAIL_SSL,
    MOCK_EMAIL,
)

import logging

logger = logging.getLogger("examproctor.email")

SMTP_HOST = MAIL_SERVER
SMTP_PORT = MAIL_PORT
SMTP_TIMEOUT_SECONDS = int(os.getenv("SMTP_TIMEOUT_SECONDS", "10") or 10)

MAIL_USERNAME = CONFIG_MAIL_USERNAME or os.getenv("MAIL_USERNAME", "")
MAIL_PASSWORD = CONFIG_MAIL_PASSWORD or os.getenv("MAIL_PASSWORD", "")
MAIL_FROM = CONFIG_MAIL_FROM or os.getenv("MAIL_FROM", MAIL_USERNAME)

_EMAIL_ENABLED = bool(MAIL_USERNAME and MAIL_PASSWORD and
                      not MAIL_USERNAME.startswith("your_"))


def _open_connection():
    """One SMTP connection with a real timeout, TLS/SSL from configuration."""
    if MAIL_SSL:
        server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS)
    else:
        server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS)
        server.ehlo()
        if MAIL_TLS:
            server.starttls()
            server.ehlo()
    if _EMAIL_ENABLED:
        server.login(MAIL_USERNAME, MAIL_PASSWORD)
    return server


def _build_message(to_address: str, subject: str, html_body: str):
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = MAIL_FROM
    msg["To"] = to_address
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    return msg


def send_emails(messages) -> int:
    """Send several (to, subject, html) messages over ONE connection.

    Returns how many were accepted. Never raises: a mail problem must not fail
    the request that queued it.
    """
    messages = [m for m in messages if m and m[0]]
    if not messages:
        return 0

    if MOCK_EMAIL:
        for to_address, subject, _html in messages:
            logger.info("[EMAIL] MOCK_EMAIL on - not sending to %s (%s)", to_address, subject)
        return len(messages)

    if not _EMAIL_ENABLED:
        logger.warning("[EMAIL] MAIL_USERNAME/MAIL_PASSWORD not configured - %s message(s) skipped.",
                       len(messages))
        return 0

    sent = 0
    server = None
    try:
        server = _open_connection()
        for to_address, subject, html_body in messages:
            try:
                server.sendmail(MAIL_USERNAME, to_address, _build_message(to_address, subject, html_body).as_string())
                sent += 1
            except smtplib.SMTPException as exc:
                logger.warning("[EMAIL] SMTP error sending to %s: %s", to_address, exc)
    except smtplib.SMTPAuthenticationError:
        logger.error("[EMAIL] Authentication failed. Check MAIL_USERNAME and MAIL_PASSWORD.")
    except (smtplib.SMTPException, OSError) as exc:
        logger.error("[EMAIL] Could not reach %s:%s within %ss: %s",
                     SMTP_HOST, SMTP_PORT, SMTP_TIMEOUT_SECONDS, exc)
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass
    return sent


def send_email(to_address: str, subject: str, html_body: str) -> bool:
    """Send a single HTML email. Returns True when it was accepted."""
    return send_emails([(to_address, subject, html_body)]) > 0


# ── Email Templates ────────────────────────────────────────────────────────────
def build_exam_assigned_html(
    student_email: str,
    exam_title: str,
    group_name: str,
    teacher_name: str,
    start_time: datetime,
    end_time: datetime,
    duration_minutes: int,
    dashboard_url: str = "http://localhost:8000/student/dashboard",
) -> str:
    start_str = start_time.strftime("%A, %B %d %Y at %I:%M %p")
    end_str   = end_time.strftime("%I:%M %p")

    return f"""
<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f6f9;font-family:'Segoe UI',Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f6f9;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,0.08);">

        <!-- Header -->
        <tr>
          <td style="background:linear-gradient(135deg,#4f46e5,#7c3aed);padding:36px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:26px;font-weight:700;letter-spacing:-0.5px;">📋 New Exam Assigned</h1>
            <p style="margin:8px 0 0;color:rgba(255,255,255,0.8);font-size:14px;">You have been assigned a new exam</p>
          </td>
        </tr>

        <!-- Body -->
        <tr>
          <td style="padding:36px 40px;">
            <p style="margin:0 0 24px;color:#374151;font-size:15px;">Hi there 👋,</p>
            <p style="margin:0 0 24px;color:#374151;font-size:15px;">
              <strong style="color:#1f2937;">{teacher_name}</strong> has assigned you a new exam in
              <strong style="color:#1f2937;">{group_name}</strong>. Here are the details:
            </p>

            <!-- Exam Info Card -->
            <table width="100%" cellpadding="0" cellspacing="0"
                   style="background:#f8f7ff;border:2px solid #e0e7ff;border-radius:10px;margin-bottom:28px;">
              <tr>
                <td style="padding:24px 28px;">
                  <h2 style="margin:0 0 16px;color:#4f46e5;font-size:20px;">{exam_title}</h2>
                  <table cellpadding="0" cellspacing="0">
                    <tr>
                      <td style="padding:5px 0;color:#6b7280;font-size:14px;width:130px;">📅 Start Time</td>
                      <td style="padding:5px 0;color:#1f2937;font-size:14px;font-weight:600;">{start_str}</td>
                    </tr>
                    <tr>
                      <td style="padding:5px 0;color:#6b7280;font-size:14px;">🔚 End Time</td>
                      <td style="padding:5px 0;color:#1f2937;font-size:14px;font-weight:600;">{end_str}</td>
                    </tr>
                    <tr>
                      <td style="padding:5px 0;color:#6b7280;font-size:14px;">⏱️ Duration</td>
                      <td style="padding:5px 0;color:#1f2937;font-size:14px;font-weight:600;">{duration_minutes} minutes</td>
                    </tr>
                    <tr>
                      <td style="padding:5px 0;color:#6b7280;font-size:14px;">🏫 Group</td>
                      <td style="padding:5px 0;color:#1f2937;font-size:14px;font-weight:600;">{group_name}</td>
                    </tr>
                  </table>
                </td>
              </tr>
            </table>

            <!-- CTA Button -->
            <table width="100%" cellpadding="0" cellspacing="0">
              <tr>
                <td align="center" style="padding:8px 0 28px;">
                  <a href="{dashboard_url}"
                     style="display:inline-block;background:linear-gradient(135deg,#4f46e5,#7c3aed);color:#ffffff;
                            text-decoration:none;font-size:15px;font-weight:700;padding:14px 36px;
                            border-radius:8px;letter-spacing:0.3px;">
                    Go to Dashboard →
                  </a>
                </td>
              </tr>
            </table>

            <p style="margin:0;color:#9ca3af;font-size:13px;">
              Make sure you're ready before the exam starts. Good luck! 🍀
            </p>
          </td>
        </tr>

        <!-- Footer -->
        <tr>
          <td style="background:#f9fafb;padding:20px 40px;border-top:1px solid #e5e7eb;text-align:center;">
            <p style="margin:0;color:#9ca3af;font-size:12px;">
              This is an automated notification from <strong>ExamProctor</strong>.<br>
              Please do not reply to this email.
            </p>
          </td>
        </tr>

      </table>
    </td></tr>
  </table>
</body>
</html>
"""


# ── High-level task (called by BackgroundTasks) ────────────────────────────────
def notify_students_exam_assigned(
    group_members: list,
    exam_title: str,
    group_name: str,
    teacher_name: str,
    start_time: datetime,
    end_time: datetime,
    duration_minutes: int,
    dashboard_url: str = "http://localhost:8000/student/dashboard",
) -> None:
    """
    Sends exam-assignment emails to all group members.
    Designed to run in a FastAPI BackgroundTask — failures are logged, not raised.
    """
    messages = []
    for member in group_members:
        if not getattr(member, "student_email", None):
            continue
        messages.append((
            member.student_email,
            f"📋 New Exam Assigned: {exam_title}",
            build_exam_assigned_html(
                student_email=member.student_email,
                exam_title=exam_title,
                group_name=group_name,
                teacher_name=teacher_name,
                start_time=start_time,
                end_time=end_time,
                duration_minutes=duration_minutes,
                dashboard_url=dashboard_url,
            ),
        ))

    success_count = send_emails(messages)
    logger.info("[EMAIL] Exam notification: %s/%s emails sent for '%s'",
                success_count, len(messages), exam_title)
