# ExamProctor — Production Security Checklist & Hardening Guide

## 1. Security Architecture Summary

ExamProctor incorporates defense-in-depth principles across all platform layers. This checklist verifies that security controls are properly configured and operational before admitting production traffic.

---

## 2. Authentication & Credential Security

- [x] **Strict Secret Key Enforcement**:
  - `core/config.py` enforces that in `ENVIRONMENT=production`, default development keys raise a fatal `ValueError` on startup.
  - Secret keys must be at least 32 characters (256-bit entropy).
- [x] **Secure Password Hashing**:
  - All user passwords are encrypted using bcrypt with adaptive work factor (`cost=12`).
  - Plaintext passwords are never logged, stored in cache, or returned in API responses.
- [x] **JWT Token Hardening**:
  - Access tokens expire within `ACCESS_TOKEN_EXPIRE_MINUTES` (default 120).
  - Tokens encode `sub`, `role`, `iat`, `jti` and `ver`; strict algorithm pinning (`HS256`).
  - Suspension and deactivation take effect on the next request.
- [x] **Token Revocation** (`core/token_revocation.py`, `core/ws_ticket.py`):
  - Logout denies the token's `jti` for the remainder of its life, so a copied
    cookie, a proxy log entry or browser history cannot be replayed.
  - `users.token_version` is bumped on password reset (and is the hook for "sign
    out everywhere" and role changes); every token minted before the bump is
    rejected by `auth.get_user_from_claims`.
  - The denylist is Redis when reachable, with a bounded process-local fallback
    that reports which store is in use.
- [x] **Brute-Force & Rate Limiting**:
  - Login endpoints are throttled to 10 requests per minute per IP via SlowAPI / Redis rate limiter.
  - Repeated failures trigger account lockout warnings and admin audit alerts.

---

## 3. Multi-Tenant Organization Isolation & RBAC

- [x] **Organization Boundary Scoping**:
  - Every cross-organization check calls `core.rbac.require_org_access(user,
    resource_org_id, "<resource>")`, which is deny-by-default: 403 when the user
    has no organization, when the resource has none, or when the ids differ.
  - The previous form (`if user.org and resource.org and user.org != resource.org`)
    failed open on NULL, and `analytics._can_view_exam` returned True for an
    `org_admin` with no organization. Both are fixed and covered by
    `testing/test_phase69_tenant_isolation.py`.
  - Super Admin is the sole cross-tenant role with full platform visibility.
  - New code must use the helper, not a hand-written comparison.
- [x] **Privilege Escalation Prevention**:
  - Non-super-admins cannot elevate users to `super_admin` or reassign users across organizations.
  - Examiners cannot modify exam questions or grades outside their assigned organization.
  - Candidates cannot modify other candidates' submissions or access answers.

---

## 4. Proctoring & Assessment Integrity Protection

- [x] **Air-Gapped Academic Scoring**:
  - Academic marks are computed strictly from candidate answers.
  - Proctoring violation flags and integrity scores are recorded separately and **never decrement academic marks directly**.
  - Flagged attempts are escalated to examiner review queues with full video and event logs.
- [x] **Deterministic Answer & Option Shuffling**:
  - Option and question randomization seeds are stored securely per exam session to prevent replay or pattern exploitation.
- [x] **Section-Locking & Linear Progression**:
  - Sequential assessment sections enforce forward-only progression. Previous sections cannot be revisited once finalized.
- [x] **Result Release Gating**:
  - Candidates are prohibited from viewing results, correct answers, or feedback until the examiner explicitly triggers `results_released=True`.

---

## 5. HTTP & Network Hardening

- [x] **Host header validation**: `TrustedHostMiddleware` is wired to
  `ALLOWED_HOSTS`; in production the deployed host and `*.onrender.com` are
  allowed by default, so a forged Host header cannot reach a password-reset link.
- [x] **API schema closed in production**: `/docs`, `/redoc` and `/openapi.json`
  are disabled unless `ALLOW_DOCS=true`.
- [x] **No session token in URLs**: WebSocket handshakes use a single-use
  `POST /api/ws-ticket` ticket (60s); the legacy `?token=` handshake is refused
  unless `WS_ALLOW_QUERY_TOKEN=true`, because the URL lands in access logs.

- [x] **Security Headers Middleware (`core/security_headers.py`)**:
  - `Strict-Transport-Security: max-age=31536000; includeSubDomains; preload`
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: SAMEORIGIN` (prevents clickjacking)
  - `Referrer-Policy: strict-origin-when-cross-origin`
  - `Permissions-Policy: geolocation=(), camera=(self), microphone=(self)`
  - `Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-inline'; ...`
- [x] **CORS Whitelisting**:
  - Wildcard origins (`*`) are strictly blocked in production.
  - Only explicitly configured domains in `CORS_ORIGINS` are accepted.
- [x] **Container Isolation**:
  - Multi-stage Docker build drops root privileges; runs as non-privileged `appuser` (UID 10001).
  - Minimal image attack surface (Debian slim, no development compilers in final stage).

---

## 6. Audit Trail & Data Privacy

- [x] **Append-Only Audit Logging**:
  - All administrative actions (user creations, role alterations, organization suspensions, config modifications, grade updates) generate immutable `AuditLog` entries.
  - Deletion of audit logs is programmatically disabled in the service layer.
- [x] **Data Redaction & Secret Masking**:
  - API endpoints returning configurations or provider details automatically mask secret keys, API tokens, and webhook secrets (e.g., `sk_live_...****`).
  - Database connection strings are sanitized in all log outputs.

---

## 7. Pre-Production Verification Checklist

Before opening registration to candidates:

| Check | Command / Verification | Pass / Fail |
| :--- | :--- | :--- |
| Production DB Safety Check | Run `python -c "from database import engine; print(engine.url)"` to verify target database | [ ] |
| Health Check Verification | `curl -f https://exams.yourdomain.com/health/ready` returns HTTP 200 | [ ] |
| SSL / TLS Grade | Verify A+ on SSL Labs (TLS 1.2+ only, secure ciphers) | [ ] |
| Rate Limiter Active | Send 15 consecutive requests to `/login` — verify HTTP 429 response | [ ] |
| Backup Verification | Execute `python scripts/backup_db.py` and verify `.sha256` checksum file | [ ] |
| Default Admin Password | Ensure initial seed password has been changed | [ ] |
