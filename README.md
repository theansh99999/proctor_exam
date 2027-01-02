# 🎓 ExamProctor — Enterprise Assessment & Proctoring Monolith

<p align="center">
  <strong>A high-concurrency, modular monolith examination platform with configurable AI-assisted proctoring, multi-tenant organization isolation, adaptive testing, and comprehensive analytics.</strong>
</p>

<p align="center">
  <a href="https://exam-proctor-cl7j.onrender.com"><img src="https://img.shields.io/badge/Live%20Demo-exam--proctor--cl7j.onrender.com-46E3B7?logo=render&logoColor=white" alt="Live Demo"></a>
  <img src="https://img.shields.io/badge/FastAPI-0.135-009688?logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Python-3.10-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/PostgreSQL-15+-336791?logo=postgresql&logoColor=white" alt="PostgreSQL">
  <img src="https://img.shields.io/badge/Redis-7+-DC382D?logo=redis&logoColor=white" alt="Redis">
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white" alt="Docker">
  <img src="https://img.shields.io/badge/CI%2FCD-GitHub%20Actions-2088FF?logo=githubactions&logoColor=white" alt="GitHub Actions">
</p>

<p align="center">
  🌐 <strong>Live Website:</strong> <a href="https://exam-proctor-cl7j.onrender.com" target="_blank">https://exam-proctor-cl7j.onrender.com</a>
</p>

---

## 🌐 Live Deployment

The complete ExamProctor platform is deployed live on Render:
- **Production URL**: [https://exam-proctor-cl7j.onrender.com](https://exam-proctor-cl7j.onrender.com)
- **Liveness Probe**: [https://exam-proctor-cl7j.onrender.com/health](https://exam-proctor-cl7j.onrender.com/health)
- **Readiness Probe**: [https://exam-proctor-cl7j.onrender.com/health/ready](https://exam-proctor-cl7j.onrender.com/health/ready)

---

## 🏛️ System Architecture

ExamProctor is architected as a modular monolith adhering to Domain-Driven Design (DDD) principles. It combines high-throughput asynchronous request routing with robust data persistence, connection pooling, and multi-tenant isolation.

```
                      ┌─────────────────────────────────────────┐
                      │          Nginx Reverse Proxy            │
                      │    (SSL Termination / HTTP/2 / WSS)     │
                      └────────────────────┬────────────────────┘
                                           │
                    ┌──────────────────────┴──────────────────────┐
                    │                                             │
                    ▼                                             ▼
     ┌─────────────────────────────┐               ┌─────────────────────────────┐
     │   FastAPI Web Cluster       │               │   Background Async Worker   │
     │  (Gunicorn + Uvicorn Workers)│              │  (Scheduled jobs, sync,     │
     │  Non-root `appuser` (10001) │               │   session auto-finalize)    │
     └──────────────┬──────────────┘               └──────────────┬──────────────┘
                    │                                             │
          ┌─────────┴───────────────┐                             │
          ▼                         ▼                             ▼
┌───────────────────┐     ┌───────────────────┐         ┌───────────────────┐
│  PostgreSQL 15+   │     │      Redis 7+     │         │ External Services │
│ (Pool sized from  │     │ (Rate limits,     │         │ (ServiceNow,      │
│  DB_MAX_CONNECTIONS│    │  cache, bus,      │         │  LLM Generators)  │
│  per worker)      │     │  token denylist)  │         │                   │
└───────────────────┘     └───────────────────┘         └───────────────────┘
```

---

## 🚀 Key Platform Capabilities

1. **Role-Based Access Control & Multi-Tenancy**:
   - Strict organization-level data isolation across 4 roles: `Super Admin`, `Organization Admin`, `Examiner`, and `Candidate`.
   - Immutable audit logging for security governance and traceability.

2. **Unified Assessment Engine**:
   - Six supported question types: Single-choice MCQ, Multi-select MCQ, True/False, Short Answer, Descriptive (with examiner manual grading), and Code Stubs.
   - Blueprint-driven automatic question assembly and reusable assessment templates.
   - Item Response Theory (IRT) adaptive testing engine with dynamic difficulty adjustment.
   - Deterministic option and question shuffling with sequential section-locking navigation.

3. **Configurable Proctoring & Integrity Monitoring**:
   - Configurable proctoring policies per assessment (webcam, microphone, face tracking, tab-switch detection).
   - Air-gapped integrity scoring: Proctoring violation flags **never alter academic marks directly**; suspicious attempts are routed to an examiner review queue with timestamped evidence.
   - Real-time examiner live-monitoring dashboard powered by WebSockets.

4. **Production Hardening & Operational Resilience**:
   - Connection pooling (`QueuePool` with `pool_pre_ping=True` and connection recycling).
   - Redis distributed caching with transparent in-memory TTL dictionary fallback.
   - Comprehensive security headers (HSTS, CSP, X-Frame-Options: SAMEORIGIN) and SlowAPI rate limiting.
   - Distributed request tracing (`X-Request-ID`, `X-Process-Time`) and health probes (`/health`, `/health/ready`).
   - Automated cryptographic database backup and restoration pipeline (`SHA-256` verification).

---

## 📂 Repository Structure

```
.
├── core/                   # Centralized configuration, RBAC, cache, security headers, observability
├── modules/                # Domain-Driven Modules
│   ├── admin/              # Super admin governance, audit logging, system settings
│   ├── analytics/          # Cohort statistics, examiner dashboards, candidate performance
│   ├── assessments/        # Blueprints, templates, sections, adaptive engine, attempt policies
│   ├── background/         # Standalone background worker & scheduled jobs
│   ├── evaluation/         # Grading engine, manual scoring queue, result release gating
│   ├── integrations/       # Outbound sync framework (ServiceNow, LLM question generator)
│   ├── notifications/      # Multi-channel notification center (in-app, SMTP)
│   ├── organizations/      # Multi-tenant isolation & organization administration
│   ├── proctoring/          # Configurable proctoring policies, violation ingestion, live WS
│   ├── questions/          # Central question bank & 6 question types
│   └── users/              # User administration & role management
├── migrations/             # Sequential migration runner & Phase 1–11 schema migrations
├── routers/                # Web application routes (admin, auth, student, teacher, websocket)
├── templates/              # Jinja2 frontend views (admin, auth, student, teacher, notifications)
├── scripts/                # Database backup, restore, and load testing scripts
├── docs/                   # Complete operational, deployment, and security documentation
├── testing/                # Automated regression, integration, and E2E acceptance test suite
├── .github/workflows/      # 5-stage GitHub Actions CI/CD automation pipeline
├── docker-compose.yml      # Multi-container orchestration stack (db, redis, web, worker)
├── Dockerfile              # Hardened rootless multi-stage production container
├── .env.example            # Development configuration template
├── .env.production.example # Production configuration template
└── requirements.txt        # Pinned Python package dependencies
```

---

## 🛠️ Quick Start & Installation

### Prerequisites
- Python 3.10+
- PostgreSQL 15+
- Redis 7+ (Optional; in-memory fallback included)

### 1. Clone & Setup Environment
```bash
git clone https://github.com/theansh99999/proctor_exam.git
cd proctor_exam

# Create and activate virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: .\venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configure Environment Variables
```bash
cp .env.example .env
```
Update `.env` with your PostgreSQL database URL, secret key, and optional SMTP credentials. Refer to [`docs/ENVIRONMENT_VARIABLES.md`](docs/ENVIRONMENT_VARIABLES.md) for full configuration specifications.

### 3. Run Database Migrations

ExamProctor has an ordered, recorded migration runner. What it guarantees now:

- **It never runs at import time.** The app used to migrate while every worker was
  importing `main.py`, so four workers raced the same list and a failure was
  logged as `[STARTUP_WARN]` and ignored. The schema is applied once, inside the
  application lifespan, before the app answers anything.
- **One advisory lock for the whole run** (`pg_advisory_lock`), so a deploy with
  several workers, or a worker and a release command, applies each step exactly
  once.
- **One transaction per step**, including its `schema_migrations` row. A failing
  step leaves the database unchanged and the process **refuses to start**.
- **20 additive, idempotent steps** (the last three add the retake attempt
  number, `users.token_version`, and the composite hot-path indexes).

```bash
# Check current migration status
python -m migrations.run_migrations status

# Apply all migrations (a release command, or a one-off job on the host)
python -m migrations.run_migrations upgrade
```

Environment controls:

| Variable | Default | Meaning |
|---|---|---|
| `MIGRATIONS_ON_STARTUP` | `true` | Run the boot migration step in the lifespan. Set `false` when the host runs the command above as a release step. |
| `MIGRATION_ALLOW_PRODUCTION` | unset | Required for a **CLI** run against `ENVIRONMENT=production`. The boot path is its own consent. Replaces the old `"exam_proctor" in url` check, which never matched Neon's `neondb`. |
| `MIGRATION_BOOTSTRAP_SCHEMA` | unset | Allows a production host to create a schema from the ORM when the database is empty. Off by default: a schema with no migration history is how the 17 November deploy broke. |

If a migration cannot run, the deploy fails and the previous version keeps
serving. That is the intended failure mode.

### 4. Create the first Super Admin
The public registration form only creates students, so a fresh install has no administrator until you provision one:
```bash
# Interactive: prompts for the password without echoing it
python scripts/seed_super_admin.py --email admin@yourdomain.com

# Non-interactive (CI, Render one-off job): password comes from the environment
SUPER_ADMIN_PASSWORD="ChangeMeOnFirstLogin#2026" \
  python scripts/seed_super_admin.py --email admin@yourdomain.com --non-interactive
```
Re-running it for an existing address is refused; use `--reset-password` to rotate the password instead.

### 5. Load the demo dataset (optional, for a walkthrough)
One command builds a clean, realistic dataset: two organizations, a platform
admin, an org admin, an HR user, two teachers, two cohorts of students, a live
exam with six questions, a finished exam with results released, and a couple of
proctoring flags.
```bash
python scripts/seed_demo.py                # refuses to touch a database that already has data
python scripts/seed_demo.py --force        # adds a second demo tenant; never deletes anything
```
Every demo account uses the password `Demo@12345` (override with `--password`),
and the script prints the addresses to sign in with.

### 6. Start the Application
```bash
# Start Web Server
uvicorn main:app --host 0.0.0.0 --port 8000 --reload

# In a separate terminal, start the Background Worker (optional for background tasks)
python worker.py
```
Visit `http://localhost:8000` and sign in with the Super Admin account. `/health` reports liveness and `/health/ready` reports readiness (database and cache).

### The exact sequence, verified on a fresh clone
Run in this order against an empty database. This is the whole path from a clean
clone to a signed-in session; it was executed end to end (PostgreSQL 14, Python
3.10) before being written down here.

```bash
git clone https://github.com/theansh99999/proctor_exam.git
cd proctor_exam
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# edit .env: set DATABASE_URL and SECRET_KEY

python -m migrations.run_migrations upgrade          # creates the schema, applies all 20 steps

SUPER_ADMIN_EMAIL=admin@yourdomain.com \
SUPER_ADMIN_PASSWORD='ChangeMeOnFirstLogin#2026' \
  python scripts/seed_super_admin.py --non-interactive

python scripts/seed_demo.py                          # optional: two orgs, five roles, exams, results

python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

Then open `http://localhost:8000`, sign in as the platform admin you just created
(or `platform.admin@demo.examproctor.test` with `Demo@12345` if you seeded the
demo), and check `/health` and `/health/ready`.

---

## 🐳 Docker Deployment

To launch the full production-like stack including PostgreSQL, Redis, FastAPI, and Background Worker:
```bash
# Configure production variables
cp .env.production.example .env

# Build and start services
docker compose up -d --build

# Migrations also run automatically at container start (MIGRATIONS_ON_STARTUP=true).
# To run them deliberately instead:
docker compose exec web python -m migrations.run_migrations upgrade --confirm
```

---

## 🧪 Running the Test Suite

The repository includes a full test suite of roughly 300 tests covering all domain modules, RBAC boundaries, the migration chain, staging migrations, and full lifecycle end-to-end acceptance:

```bash
# Run the complete test suite
python -m unittest discover -s testing -p "test_*.py"

# Run the Phase 12 End-to-End Acceptance Scenario
python -m unittest testing/test_phase12_e2e_acceptance.py
```

---

## 🔐 Security model (what changed in the 2027-01 hardening pass)

**Sessions are revocable.** A JWT carries `jti`, `iat` and `ver` (the user's
`token_version`). Logout denies that token's `jti` for the rest of its life, so
a copy in the browser history or a proxy log is useless; a password reset or a
"sign out everywhere" bumps `token_version`, which rejects every token minted
before it. The denylist is Redis when Redis is reachable and a bounded
process-local store otherwise (`core/token_revocation.py` reports which).

**Tenant isolation is deny-by-default.** Every cross-organization check now goes
through `core.rbac.require_org_access(user, resource_org_id, "assessment")`,
which raises 403 when the user has no organization, when the resource has none,
or when the ids differ. Only a platform super admin passes. The old form
(`if user.org and resource.org and user.org != resource.org`) passed on any NULL,
and `analytics._can_view_exam` then returned `True` for an `org_admin` with no
organization, which let such an account read every assessment's analytics.
`can_access_org()` is the boolean form for filtering lists.

**Sockets authenticate with a ticket, not a token.** `POST /api/ws-ticket`
returns a 60-second, single-use ticket for the WebSocket handshake. The session
token no longer travels in a URL (it was in Render's access log). The raw
`?token=` fallback is refused unless `WS_ALLOW_QUERY_TOKEN=true`.

**Production surfaces are closed by default.** `/docs`, `/redoc` and
`/openapi.json` are off in production (`ALLOW_DOCS=true` to enable), and
`TrustedHostMiddleware` now enforces `ALLOWED_HOSTS` (it was parsed, printed by
the config dump and never used).

**Inline scripts are allowed by nonce, not by `'unsafe-inline'`.**
`core/csp.py` mints a nonce per response, every inline `<script>` in the
templates carries it, and `script-src` no longer offers `'unsafe-inline'` to
script elements, so an injected `<script>` does not run. TensorFlow.js and
coco-ssd are served from `/static/vendor/tfjs` instead of a CDN. Two gaps
remain and are listed under Known open items: inline `onclick` attributes
(`script-src-attr 'unsafe-inline'`), and the MediaPipe vision bundle, still
imported from `cdn.jsdelivr.net`.

**One JSON contract.** An unauthenticated JSON caller gets `401` with a body;
a browser page still gets the `303` to `/login`. A create answers `201` with a
`Location` header, a queued import answers `202` with its poll URL, and the
unversioned `/api/...` handlers still serve but answer `Deprecation` and
`Link: </api/v1/...>; rel="successor-version"` headers. The published schema
lists `/api/v1` only, and page sizes are capped at 200.

**Sessions are short-lived and refresh.** Access tokens live 30 minutes;
`POST /auth/refresh` exchanges a single-use refresh token (14 days,
`REFRESH_TOKEN_TTL_DAYS`) for a new pair. Replaying a refresh token that was
already used revokes the whole session.

**The worker can run inside the web process.** The worker is a separate
process (`python worker.py`) and the free deployment never ran one, so
assignment emails, result fan-outs, large bulk imports and the reminders were
queued and never processed. `WORKER_IN_PROCESS=true` starts the same loop on a
daemon thread inside the app, guarded by the same PostgreSQL advisory lock the
standalone worker takes, so a second instance or a real worker cannot
double-run it. Off by default; `WORKER_INTERVAL_SECONDS` sets the poll interval.
The queue is now observable: `/metrics` carries `examproctor_jobs{kind,status}`
and `examproctor_worker_running`, and `GET /admin/jobs` (super admin) lists the
newest bulk-import and fan-out jobs with their status and last error.

**Schema drift fails the build, not the first request.** `scripts/check_schema_drift.py`
compares the ORM models with the migrated database and exits non-zero on a
missing table or column. It is meant to run in CI right after
`python -m migrations.run_migrations`; that workflow step is not in the repo yet
because the token used for this pass has no `workflow` scope (see Known open
items).

---

## 📝 Retakes and attempts

`exam_sessions` always allowed several attempts; `submissions` did not, so a
retake overwrote the first result or raised `IntegrityError`. Submissions now
carry `attempt_number` and the unique key is `(exam_id, student_id,
attempt_number)`. Finalization writes the attempt the session belongs to, and
`core.submissions.latest_submission()` is the read helper for pages that mean
"the student's result". Existing rows were backfilled to attempt 1; the
migration checks for duplicates first and raises rather than deleting anything.

---

## 📈 Observability

| What | Where | Notes |
|---|---|---|
| Request metrics | `GET /metrics` (Prometheus text) | Counts by method/route template/status class, latency histogram, in-flight, DB errors, slow queries. Per process. |
| Error reporting | `SENTRY_DSN` | `sentry-sdk` was pinned and never initialised; it is initialised when a DSN is set (`traces_sample_rate` 0.1, no PII). |
| Structured logs | stdout | One format for the whole app (`LOG_LEVEL`), request id and duration per request. |
| Slow queries | logs | Statements at or above `SLOW_QUERY_MS` (default 200) are logged and counted. |
| Health | `/health`, `/health/ready` | Liveness, and readiness with real database and cache checks. |

---

## ⚖️ Scaling and capacity

The pool is per process and is derived from the database's budget:

```
DB_MAX_CONNECTIONS=90 WEB_CONCURRENCY=4 DB_MAX_OVERFLOW=5  ->  pool_size 15 per worker
```

Without `DB_MAX_CONNECTIONS` the default is `pool_size=5`, `max_overflow=5`,
`pool_timeout=10s` (so exhaustion fails fast instead of hanging for 30 seconds).
The image starts Gunicorn with `--preload` and `--max-requests 1000
--max-requests-jitter 100`.

Some state is per process, and the app now says so instead of degrading
silently. `core/runtime_checks.py` refuses to start a **production** deploy that
would lose a guarantee it claims (shared rate limits, a shared proctoring bus,
one worker per instance) unless the deployment declares `SINGLE_INSTANCE=true`.

| State | Shared? | Consequence with 2 instances |
|---|---|---|
| Rate-limit buckets | Redis when `RATE_LIMIT_STORAGE_URI` is set | Limits multiply by the instance count |
| Maintenance flag | Redis cache + 5s TTL | The other instance keeps serving for up to 5s |
| Teacher WebSocket registry | per process | A teacher sees only the candidates on their instance |
| Proctoring bus | Redis when reachable | Falls back to in-process delivery (logged as an error) |
| Uploaded files | local volume | A file uploaded on A 404s on B |
| Background worker | PostgreSQL advisory lock | A second worker exits instead of double-running jobs |

**Measured capacity** (from this repository's own harness, `TEST_LOG.md`; treat
these as floors on modest hardware, not a capacity plan):

| Setup | Concurrency | Throughput | p95 |
|---|---|---|---|
| 1 uvicorn worker, 2 vCPU, local PG | 10 | 67 rps | 240-388 ms |
| 1 uvicorn worker, 2 vCPU | 25 | 62 rps | 521-724 ms |
| 1 uvicorn worker, 2 vCPU | 50 | 50 rps | 1.2-2.6 s |
| 4 Gunicorn workers, 1 vCPU | 10 | 45 rps | 930 ms |

The four-worker run is slower at every level because the box has one core: this
is CPU-bound Python, not a worker-count problem. At the project's own assumption
of ~8 requests/second per actively answering candidate, 62 rps is 4-6
simultaneous candidates; at one request every 15 seconds it is roughly 130. The
biggest lever on that number is how often the exam page talks to the server,
which is why the countdown now runs in the browser and the light timer endpoint
(`/student/api/exam/{id}/timer`, two queries) only corrects the clock, every 60
seconds and when the tab becomes visible.

---

## ⚠️ Known open items

These are real and known, not fixed in this pass:

1. **CSP covers script elements, not script attributes.** All 30 inline
   `<script>` blocks are nonced, but 72 inline `onclick`/`onchange` attributes
   are still allowed through `script-src-attr 'unsafe-inline'`; a nonce cannot
   cover an attribute, so each one has to move to an event listener. The
   MediaPipe face-detection bundle is still imported from `cdn.jsdelivr.net`
   (its npm tarball ships a CommonJS bundle, not the ES module the page
   imports), so that origin stays in `script-src`. `'unsafe-eval'` stays on for
   TensorFlow.js (`CSP_ALLOW_UNSAFE_EVAL=false` turns it off).
2. **Broad `except Exception` blocks.** The auth router's 10 swallowing blocks
   now log at debug level and a re-raise was left alone; the rest of the 174
   (routers, modules) are unchanged. The two large routers
   (`teacher_r.py`, `student_r.py`) are still single files, and the worker
   still imports grading logic from a router.
3. **No MFA for super admin** and no self-service password reset (deliberate, but
   it means every forgotten password is an admin ticket).
4. **The worker is poll-based** with no dead-letter path; job latency is bounded
   by the poll interval.
5. **Uploads are in-memory.** CSV/question imports read the file into memory and
   nothing is written to disk, so there is no storage backend to swap for S3
   yet. Adding one is a new feature, not a switch.
6. **The drift check is not wired into CI yet.** The two steps belong in
   `.github/workflows/ci-cd.yml` after the test job's database is up
   (`python -m migrations.run_migrations`, then
   `python scripts/check_schema_drift.py`); the push needs a GitHub token with
   the `workflow` scope.
7. **`proctoring_events` and `proctoring_sessions` are not in the ORM models**
   (they belong to the proctoring service's own metadata), so the drift check
   reports them as notes rather than failures.

---

## 📖 Operational Documentation

Comprehensive guides are provided in the [`docs/`](docs/) directory:
- [`docs/PRODUCTION_DEPLOYMENT.md`](docs/PRODUCTION_DEPLOYMENT.md): Deployment architectures, Nginx reverse proxy, and bootstrapping.
- [`docs/SECURITY_CHECKLIST.md`](docs/SECURITY_CHECKLIST.md): Defense-in-depth security checklist, CORS, CSP, and RBAC matrix.
- [`docs/DISASTER_RECOVERY.md`](docs/DISASTER_RECOVERY.md): RPO/RTO metrics, automated backups, and recovery drills.
- [`docs/ENVIRONMENT_VARIABLES.md`](docs/ENVIRONMENT_VARIABLES.md): Complete variable dictionary with descriptions and defaults.
- [`docs/OPERATIONS_RUNBOOK.md`](docs/OPERATIONS_RUNBOOK.md): SRE incident response playbooks, metrics, and log tracing.
- [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md): what each of the four roles does, screen by screen, and the current limits.

---

## 🛡️ License

This project is licensed under the MIT License.
