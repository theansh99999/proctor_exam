# Morning summary (last updated at the end of cycle 36)

Thirty-six cycles of test-and-fix on `proctoring-service-split`. Every module in
the suite is green at this commit, verified module by module, with a five-role
HTTP smoke, a real-server harness at 21 of 21, an axe-core pass over 15 pages as
four roles that now reports **zero critical and zero serious violations**, a quick
start executed on a fresh clone, and the proctoring split proven in remote mode
across two real processes (and again under load: 1,179 requests, ~98 rps, p95
406 ms, zero errors). Nothing pushed to `main`, nothing deployed, nothing deleted.

## What was tested

Route sweeps across all five roles; auth and the full exam lifecycle; stored and
reflected XSS; validation edges and empty states; bulk import; proctoring flags
and analytics; accessibility; session expiry; concurrent submit; error pages and
observability; mobile width; the documented install path; IDOR and cross-tenant
access; privilege escalation and mass assignment; CSRF; audit-log completeness;
upload validation; backup/restore and upgrade on a populated database; timing
edges; capacity with one and four workers. Real servers, real PostgreSQL, real
rendered pages - the in-process test client only where the point was unit
behaviour.

## Found, by severity

- **S1 - a demo blocker, fixed.** A stored XSS that could run script in a
  teacher's session through JSON embedded in a page. A setup path that could not
  be followed at all (migrations crashed on a new database and on every app
  boot). A double submit that returned 500.
- **S2 - wrong behaviour or data, fixed.** Cross-tenant reads: any teacher could
  open any student's profile, and the teacher dashboard listed every student on
  the platform. A cross-tenant write: a teacher could create an exam inside
  another organization's group. A student created from the dashboard belonged to
  no organization at all. Teacher exam/flag/import/group/student actions wrote no
  audit rows. The background worker's retry job threw on every poll. Part of the
  suite (37 tests) never ran in CI. The admin CSV import 500'd on a large file.
  An unbounded exam title and duration. No CSRF token on cookie-authenticated API
  writes. No rate limiting.
- **S3 - rough edges, fixed.** Raw JSON error pages in the browser, a mobile
  overflow on the submissions page, missing form labels, missing N+1 fixes, an
  oversized dashboard payload (measured, not yet reduced - see below).
- **S4 - cosmetic, fixed.** Stale documentation (a "192-test" claim against 354,
  undocumented environment variables, no first-admin step), and test assertions
  pinned to old wording.

Additional findings after cycle 19, all fixed unless marked: the teacher
dashboard listed every student on the platform (fixed), a student created from
the dashboard belonged to no organization (fixed), teacher actions wrote no audit
rows (fixed for every teacher mutation), the admin CSV import 500'd on a large
file (fixed) and disagreed with the teacher import about a missing name (fixed),
23 more tests never ran in CI (fixed), and the demo dataset now exists as one
command with a verified walkthrough.

Later cycles added and fixed: a ServiceNow results-push failure that returned 500
and left nothing for the retry job (fixed), attempts that were only ever
finalized by their own deadline and never by the exam ending (fixed), no in-app
notification when an assessment was assigned (implemented with idempotency), and
seven unlabelled select elements plus a theme-wide contrast problem found with
axe-core (fixed, with an accessibility gate in CI that fails on critical only).

The last cycles proved the architecture claim rather than testing another screen:
the proctoring service as its own process, the main app pointing at it, an event
crossing the boundary into the teacher's monitor, both live views agreeing, flags
and integrity scores persisting in the shared database, and the exam still working
when the service is killed. The lint gate that came out of the cleanup immediately
found a real `NameError` in the super-admin seed script.

## Still open, and why

1. **The teacher dashboard ships every student card (530 KB for 200 students).**
   Queries (11) and render time (18 ms) are fine; the payload is the cost.
   Reducing it means server-side pagination or a lighter card - both change how
   the page looks, so it is Ansh's call.
2. **Server-side pagination, composite indexes, auth caching, a trusted-proxy
   config, Alembic, pool sizing.** Listed in "Waiting on Ansh" below; each is a
   design decision, not a bug.
3. **The background worker must run as its own process in production.** It
   exists and works; on the current host nothing starts it, so email, sync
   retries and auto-finalization do not happen.
4. **Camera and phone detection are unverified end to end.** They need hardware
   and a real camera; the logic and the settings UI are covered by tests.
5. **Real phone rendering and touch targets.** Headless Chrome will not go below
   a 500 px window, so the 390 px measurement is a CSS override.
6. **Docker build, the compose stack and the Render deploy.** No Docker daemon in
   this environment; the Render URL in the README was not exercised from here.
7. **Multi-worker capacity on real hardware.** This box has one CPU core, so the
   four-worker curve is a floor, not a Render figure, and the 1-vs-4 comparison
   is not trustworthy here.
8. **ServiceNow and email are mocked** throughout.

## Decisions left for Ansh

1. Run the background worker as a managed process in production.
2. There is no self-service password reset anywhere; only an org head can reset.
3. Server-side pagination and composite indexes before real cohorts.
4. Alembic instead of the hand-rolled migration runner.
5. Trusted-proxy configuration for uvicorn/gunicorn, or the rate limiter keys on
   the proxy address.
6. Duplicate group names are currently allowed - probably fine, worth a yes.
7. The dashboard payload: paginate server-side or keep the current one-page list.
8. Whether an HR user should be able to import a cohort (today: 403, an org admin
   does it). Documented in the user guide, permission unchanged.
9. ~~The ownership-check consolidation and the two oversized handlers~~ - done in
   cycle 24, with a characterisation test written first. What is left of the code
   quality list is the four files where the unused-import removal would have
   broken syntax, and a lint configuration in CI so this does not drift again.
10. ~~Two accessibility items remain~~ - done in cycle 36; all 15 pages are clean.
11. Cleanup backlog with numbers: 135 unused imports on mixed import lines, 7
    redefinitions, 3 f-strings without placeholders, 10 unused locals, 11 pointless
    `global` statements. None is a correctness risk; the CI gate covers the class
    that is (undefined names and syntax).
12. The proctoring bus is in-memory, so the remote split is single-instance today;
    a Redis bus is the configuration for more than one service replica.

---

# Test log - ExamProctor branch `proctoring-service-split`

Living record of the test-and-fix loop. Every entry names the area, the severity,
how to reproduce it, what was expected, what actually happened, and the commit
that fixed it. Anything marked OPEN is either not yet fixed or waiting on a
decision from Ansh.

Severity: **S1** blocks a demo or an exam, **S2** wrong behaviour or data,
**S3** rough edge, **S4** cosmetic.

Branch state: everything below is committed to `proctoring-service-split`.
Nothing has been pushed to `main` and nothing has been deployed.

---

## Cycle 0 - baseline rounds (before this log existed)

These were found while building the proctoring split and the first weakness
pass. They are recorded here so the log is complete.

| # | Sev | Area | Finding | Status |
|---|-----|------|---------|--------|
| 0.1 | S1 | Teacher dashboard | 500 on every load when exam timestamps came back naive (SQLite); template compared naive and aware datetimes | Fixed `6848d7d` |
| 0.2 | S1 | Candidate flags | 500 for every role: Jinja test `is not None` does not exist | Fixed `6848d7d` |
| 0.3 | S1 | Rate limiting | Keyed on the socket address, so behind a proxy every user shared one 200/min budget; a class starting an exam would be 429ed in seconds (observed: 2088/2220 responses at 25 clients) | Fixed `b852f2c` |
| 0.4 | S2 | Blueprints API | `/api/v1/assessments/blueprints` 500: router passed filters the service did not accept | Fixed `6848d7d` |
| 0.5 | S2 | Activity monitoring | `/admin/activity` 500 for the org head; the integration-failure panel joined a non-existent relationship, filtered a status the model never writes, and read the wrong column, so it could never show a failure | Fixed `6848d7d` |
| 0.6 | S2 | `/run-tests` | Reachable in production; one GET runs the whole suite synchronously in a worker (DoS + results leak) | Fixed `6848d7d` |
| 0.7 | S2 | Performance | Teacher dashboard issued 111 queries for 20 exams / 100 students (`GroupMember.email` dereferences the student relationship per row) | Fixed `156f3b8`, guard `b7552bf` |
| 0.8 | S2 | Performance | Submissions page issued 130 queries for 100 candidates (lazy load + per-row flag count) | Fixed `47ede14`, guard `b7552bf` |
| 0.9 | S2 | Authorization | Teacher analytics API returned every assessment in the organization instead of the teacher's own | Fixed `8059df2` |
| 0.10 | S2 | Roles | No HR role; product decision is HR at the teacher permission level | Added `438b1cd` |

---

## Cycle 1 - route sweep across all five roles (in progress)

Method: a script hits every GET route as super admin, org head, teacher, HR and
candidate against a seeded database and reports anything that is not a redirect
or an expected 403. 204 non-2xx responses, 163 of which are correct role
denials. 17 hard failures, all fixed above except the two health-probe rows,
which are an artefact of the test harness (in-memory SQLite) rather than a
defect.

Coverage so far: role separation (good), tenant isolation on the pages that
matter (good), empty states (no crashes), error handling (four 500s found and
fixed).

Not yet covered by this cycle: auth and session edge cases, password reset,
double submits, XSS and CSRF beyond the existing tests, mobile layout,
accessibility, observability, setup docs.

---

## Cycle 1 - UAT on auth, the exam lifecycle, and untrusted input

Executed for real against a seeded instance. Test cases were written first with
an expected result, then run.

### Auth and session (11 cases, 9 pass, 2 rough edges)

| # | Sev | Case | Expected | Actual | Status |
|---|-----|------|----------|--------|--------|
| 1.1 | - | Login with a wrong password | Error page, no session | Error page, no session | Pass |
| 1.2 | - | Suspended user logs in | Refused | Refused | Pass |
| 1.3 | - | Deactivated user logs in | Refused | Refused | Pass |
| 1.4 | - | Login form posted without a CSRF token | 403 | 403 | Pass |
| 1.5 | - | Tampered session cookie | Redirect to login | 303 to /login | Pass |
| 1.6 | - | Register an email that already exists | Refused | Refused | Pass |
| 1.7 | S3 | Candidate opens another candidate's report | Clear 403 | Silent redirect to their own performance page, no data leaked | OPEN - safe but confusing |
| 1.8 | S3 | Teacher from another organization opens this exam's submissions | Clear 403 | Silent redirect to their own dashboard, no data leaked | OPEN - safe but confusing |
| 1.9 | - | Create exam with end before start | Rejected | 400 | Pass |
| 1.10 | - | Create exam with zero questions | Rejected | 400 "At least 1 question must be added" | Pass |
| 1.11 | - | Submit the same exam twice | One submission | One submission, both requests 302 | Pass |

### Exam lifecycle, candidate to teacher (12 cases, all pass)

Open exam, save an answer per question, submit, score stored, report readable by
the candidate, a second submit does not duplicate, teacher sees the submissions
page with the candidate, CSV export succeeds and contains the candidate, and the
per-student report opens. No defects found in this flow.

### Untrusted input

| # | Sev | Case | Expected | Actual | Status |
|---|-----|------|----------|--------|--------|
| 1.12 | **S1** | Group named `</script><script>alert('xss')</script>` then a teacher opens /teacher/announcements | Escaped data | The payload closed the script block and ran: stored XSS | Fixed `26623f4` |

The fix adds a `script_json` filter that escapes `<`, `>`, `&` and the JS line
separators, and applies it to both JSON islands (announcements and the exam
editor). Regression test `test_phase21_security_regressions`.

## Cycle 2 - validation edges, empty states, bulk import

| # | Sev | Case | Expected | Actual | Status |
|---|-----|------|----------|--------|--------|
| 2.1 | - | Brand new teacher: dashboard, assessments, question bank, blueprints with no data | Render, no crash | All 200, empty list | Pass |
| 2.2 | S3 | 5000-character exam title | Rejected | Accepted; breaks layouts | Fixed `PENDING` - now capped at 200 |
| 2.3 | - | Unicode and emoji in a title | Accepted | Accepted | Pass |
| 2.4 | - | Negative question marks | Rejected | 400 | Pass |
| 2.5 | S2 | Duration 0 minutes | Rejected | Accepted: an exam that expires immediately | Fixed |
| 2.6 | S2 | Duration -15 minutes | Rejected | Accepted | Fixed |
| 2.7 | - | Pass mark above the total | Rejected | 400 | Pass |
| 2.8 | - | SQL-injection-shaped search on assessments and users | No error, no leak | 200 / 403 | Pass |
| 2.9 | S2 | Bulk import of a whole class | Completes in a few seconds | 80 students took ~15s and 500 took over 100s: bcrypt ran once per row for the same default password | Fixed - one hash per request, 80 students now under a second |
| 2.10 | - | Empty CSV, header-only CSV | 400 / clean zero result | 400 / imported 0 | Pass |
| 2.11 | S3 | Two groups with the same name | Decision needed | Both created | OPEN - product decision, not a defect |

Also noted: there is no self-service password reset anywhere in the app. The org
head can reset a user's password from user administration, but a teacher or
candidate who forgets theirs has no route back in. Product decision (needs an
email flow), logged for Ansh.

## Cycle 3 - proctoring, flags, analytics, exports

18 cases, all pass, no defects found. Worth recording because it is the part a
placement interviewer would poke at: every event type ingests with the right
severity (tab switch and looking away medium, multiple faces and phone high,
copy paste low); an identical event inside four seconds is debounced; an event
for a detection the examiner switched off is stored as ignored and does not
penalise; the teacher live view and the proctoring service's own endpoint agree
on the candidate list; marking a flag legitimate recovers the integrity score
(53 to 60 in the run); an examiner from another organization gets 403 on live
status; the examiner summary and all three CSV reports return data; and an
organization with no data returns an empty summary rather than an error.

## Cycle 4 - accessibility basics on the new screens

| # | Sev | Case | Finding | Status |
|---|-----|------|---------|--------|
| 4.1 | S3 | Form labels associated with their control | 11 labels on the exam settings page and the two on the bulk import modal had no `for`; the new results filter select had no accessible name | Fixed |
| 4.2 | - | Document language, viewport, close buttons | Present | Pass |

Static checks only: contrast, focus order and keyboard traps need a real browser
session and were not verified.

## Cycle 5 - session expiry and error paths

| # | Sev | Case | Expected | Actual | Status |
|---|-----|------|----------|--------|--------|
| 5.1 | - | Expired token opens the exam page | Redirect to login | 303 to /login | Pass |
| 5.2 | - | Expired token saves an answer | 401 | 401 | Pass |
| 5.3 | - | Unknown exam id, teacher submissions page | Clean 404 or redirect | 302 to dashboard | Pass |
| 5.4 | - | Unknown exam id, candidate exam page | Clean 404 | 404 | Pass |
| 5.5 | ? | Five simultaneous submits for one candidate | One submission | Test inconclusive: the in-process test client could not run the requests concurrently, so nothing was submitted | Re-test against a real server next cycle |

Nothing was changed in this cycle. The concurrency case needs the real-server
harness from the capacity run, not the in-process client.

## Cycle 6 - concurrent submit on a real server

| # | Sev | Case | Expected | Actual | Status |
|---|-----|------|----------|--------|--------|
| 6.1 | **S1** | Five simultaneous submits for one candidate (double click, or a retry after a slow response), real server on PostgreSQL | One submission, no server error | One 302 and four 500s: the losing inserts hit the unique constraint and became unhandled IntegrityError | Fixed |
| 6.2 | **S1** | Two concurrent evaluations of the same attempt | One result | Second insert on exam_results raised the same way | Fixed |

Root cause: both writes checked "does a row exist" and then inserted, so two
requests in flight at once both passed the check. Fix: the insert runs inside a
savepoint, and an IntegrityError means another request won the race, so the row
is fetched and updated instead of failing. Verified on the real server after the
fix: five concurrent submits return five 302s and exactly one submission.

Regression tests: `test_phase23_concurrent_submit` covers the repeat-submit path
and double evaluation deterministically. True concurrency is verified by the
PostgreSQL harness above rather than the in-process client, which shares one
SQLite connection and cannot reproduce the race.

## Cycle 7 - error pages, observability, mobile layout

| # | Sev | Case | Expected | Actual | Status |
|---|-----|------|----------|--------|--------|
| 7.1 | S2 | A person opens a URL that does not exist | A readable page | Raw JSON `{"detail":"Not Found"}` in the browser | Fixed - branded 404/403/500 pages that extend base.html, API routes keep JSON |
| 7.2 | - | API 404, auth redirect, request id header | Unchanged | Unchanged: JSON 404, 303 to /login, X-Request-ID echoed | Pass |
| 7.3 | S2 | Teacher submissions page at phone width | No horizontal scroll | Page was 449px wide at a 390px viewport: the two Chart.js canvases kept their first width and pushed the layout | Fixed with a bounded chart wrapper; now 390px, no overflow |

Observability findings, all pass: every response carries X-Request-ID and
X-Process-Time, the access log line includes the request id, method, path,
status, duration and client, `/health` is a liveness probe and `/health/ready`
reports database and cache separately, and unhandled errors now log the
traceback against the request id and show that id to the user on the error page.

Mobile check method and its limit: pages were rendered at a forced 390px layout
width and measured for horizontal overflow with headless Chrome. Chrome clamps
its window to 500px, so the 390px measurement is a CSS width override rather
than a real phone viewport; touch targets, keyboard behaviour and real device
rendering are still unverified.

### Not covered yet in this cycle
Password reset, session expiry mid-exam, XSS in free-text answers, huge uploads,
unicode and emoji in names, mobile layout, accessibility, observability, setup
docs.

---

## Cycle 8 - setup docs and the documented install path

Method: copied the branch into a clean directory, followed README.md exactly as
written (no inside knowledge), on a database that had never run the app. Every
command below was executed; nothing here is read from the source alone.

### Cases and results

| # | Case | Expected | Actual (before fix) |
|---|---|---|---|
| 1 | `run_migrations.py status` on an empty database | Lists all 13 steps as PENDING | Pass |
| 2 | `run_migrations.py upgrade` on an empty database | Applies all 13 steps | **Crashes: `NoSuchTableError: users`** after creating `organizations` |
| 3 | `run_migrations.py upgrade` after the schema exists | Applies all 13 steps | **Crashes at step 13: `'Engine' object has no attribute 'get_bind'`** |
| 4 | App startup on a fresh database | Serves pages | Serves pages, but logs `[FATAL]` for step 13 on every boot |
| 5 | `python worker.py` | Runs reminders, sync retries, auto-finalization | **Sync-retry job raises `type object 'SyncRecord' has no attribute 'retry_count'` on every poll** |
| 6 | Fresh install, then sign in | An admin exists to sign in with | **No path to an admin account**: public registration creates students only and the README never mentions `scripts/seed_super_admin.py` |
| 7 | `scripts/seed_super_admin.py` on the fresh database | Creates the account | Pass, then `POST /login` returns 302 to `/admin/dashboard` and the dashboard renders (200, 16 KB) |
| 8 | `/health`, `/health/ready` | 200 | 200 (ready reports the Redis fallback) |
| 9 | `.env.example` plus the environment variable reference | Documents what the code reads | Missing `PORT`, `TESTING`, `SUPER_ADMIN_EMAIL`, `SUPER_ADMIN_NAME`, `SUPER_ADMIN_PASSWORD` |
| 10 | README test-suite claim | Matches the repository | Claims a "192-test" harness; 295 tests are discovered |

### Findings and fixes

- **C8-1 (High) The documented migration command could not run on a new
  database.** Every step is additive and assumes the ORM-created schema is
  already present, so step 1 failed reflecting the `users` table. Fix: the
  runner now creates the base schema from the models when `users` is absent,
  prints `[BOOTSTRAP]`, and then applies the chain. An empty database now
  upgrades to 13/13 with exit code 0, and a second run applies nothing.
- **C8-2 (High) Step 13 (`phase_13_proctoring_detection`) was incompatible
  with the runner.** It expected a Session and called `db.get_bind()`, while the
  runner passes an Engine, so the step raised every time. Consequences: the
  documented upgrade never completed, the app's startup migration logged
  `[FATAL]` on every boot, and an existing deployment would never gain
  `look_away_threshold_seconds` or `phone_detection`. Fix: it now accepts an
  Engine or a Session, the same contract every other migration in the directory
  already used.
- **C8-3 (High) The background worker's sync-retry job was dead code.** It
  filtered on `SyncRecord.retry_count`, a column that does not exist (the model
  has `attempts`), so the query raised on every poll and no failed ServiceNow
  sync was ever retried. The `docker compose` stack runs exactly this command
  every 30 seconds, so the error was continuous. Fix: filter on `attempts`, which
  `IntegrationService.retry_failed_sync` increments. Verified the loop now
  retries a failed record once and stops after three attempts.
- **C8-4 (High, documentation) A fresh install had no administrator.** The
  public registration form only creates students and nothing in the README
  created a Super Admin, so the documented path ended at a login page nobody
  could pass. Fix: the README now has a "Create the first Super Admin" step with
  both the interactive and the non-interactive form of the seed script, and
  notes that re-running it is refused and `--reset-password` rotates instead.
  Verified end to end on the fresh database.
- **C8-5 (Low, documentation)** README claimed a 192-test harness (295 are
  discovered) and the environment reference omitted `PORT`, `TESTING` and the
  three `SUPER_ADMIN_*` variables. Both fixed; a new "Bootstrap & Seeding"
  section documents the seed variables.

### Regression tests

`testing/test_phase25_setup_docs.py` (12 tests, green): upgrade on an empty
SQLite database reaches 13/13 with the phase-13 columns present, a second run is
idempotent, phase 13 accepts an Engine and a Session and adds nothing twice, the
worker retries a failed record and skips an exhausted one, `SyncRecord` has no
`retry_count`, every environment variable the code reads is documented, every
`docs/` link in the README resolves, and the README does not pin a test count.
The last three are documentation-drift guards: they fail the suite if the docs
fall behind the code again.

### Findings from running the whole suite module by module

Running every module (the command limit in this environment prevents one
single `discover` run of the whole suite in a single step) surfaced three more
issues, all fixed:

- **C8-6 (Medium) Part of the suite was invisible to the CI command.** CI runs
  `python -m unittest discover -s testing -p "test_*.py"`. `testing/student/`
  and `testing/teacher/` had no `__init__.py`, so discovery skipped both
  directories, and four files there plus `testing/test_notifications.py` were
  written as bare pytest-style functions with no `TestCase`, so discovery
  collected nothing from them either: 14 tests never ran in CI. Fixed by adding
  the two `__init__.py` files and a small `TestCase` in each file that calls the
  existing flows. All 14 pass now, and discovery reports 309 tests instead of 295.
- **C8-7 (Low) A phase-10 test asserted the old error body shape.** The branded
  error pages from cycle 7 mean a page route returns HTML with the detail text
  in it, while the test still parsed JSON. The behaviour (403 for a candidate in
  a suspended organization) is correct; the assertion now checks the page text.
- **C8-8 (Low) A critical-fixes test pinned the exact validation wording** for
  `start_time >= end_time`, which differs between endpoints. It now asserts the
  rejection and that the message names both fields.

Every module in the suite is green at this commit, including the 18 Postgres
staging tests (run against a local PostgreSQL 14).

### Not covered in this cycle

The Docker build and the compose stack (no Docker daemon in this environment)
and the Render deployment. The migration path was verified on both SQLite and
PostgreSQL 14: an empty database reaches 13/13, and a database that already has
the schema but is missing step 13 gains `look_away_threshold_seconds` and
`phone_detection` on the next upgrade (that second case is the one that was
broken for every existing deployment). The `--confirm` guard on `upgrade` is
exercised through `run_upgrade(confirm=True)` (what the app uses at startup)
rather than through the CLI's production-name heuristic.

---

## Cycle 9 - every earlier fix re-verified on a real server

Method: a real `uvicorn` process against a fresh PostgreSQL 14 database, seeded
with an organization, a teacher, an org admin and a student whose *name* is
`<script>alert('n')</script> Zoë 🎓`, an exam whose question text is
`<script>alert('q')</script>` and whose option text is `<img src=x
onerror=alert(1)>`, and an in-progress session. Then 21 checks over HTTP with
real bearer tokens. No in-process test client anywhere.

| Check | Result |
|---|---|
| Server boots on PostgreSQL, `/health` 200 | Pass |
| Teacher dashboard, question bank, exam submissions, student flags pages | 200 |
| Student take-exam page | 200 |
| Admin activity feed and audit logs: teacher refused, org admin allowed | 403 / 200 |
| Question text escaped on the exam page (`&lt;script&gt;` present, raw tag absent) | Pass |
| Option text escaped | Pass |
| Script tag in a student name escaped on the dashboard | Pass |
| Emoji in a student name renders intact | Pass |
| Login limiter behind a proxy header: 5 of 20 rapid attempts get 429 | Pass |
| `duration_minutes` 0 and -5 rejected | 400, 400 |
| Bulk import of 200 students | 200 in 0.9 s |
| Five concurrent submits | 302, 302, 302, 302, 302 - no 500 |
| Unknown page: branded 404, HTML, request id echoed | Pass |
| Unknown `/api/v1` route: JSON `{"detail": "Not Found"}` | Pass |

Two of the earlier fixes were confirmed in the place they matter rather than in
the abstract: the rate limiter now reads `X-Forwarded-For` (5 of 20 attempts
throttled) and the concurrent-submit path stays clean on a real worker instead
of the in-process client.

Mobile re-check: at a 500px viewport (headless Chrome's floor) the teacher
dashboard, submissions, exam settings, admin results and login pages all report
no horizontal overflow. The 390px CSS-override measurement from cycle 7 was not
repeated in this run.

Still unverified: real phone rendering and touch targets, and the camera/phone
detection paths that need hardware.

---

## Cycle 34 - the proctoring split, proven in remote mode

Method: two real processes on one PostgreSQL database. The proctoring service ran
as its own uvicorn (`services.proctoring.main:app`, port 8075, `PROCTORING_MODE=remote`),
the main application ran separately on port 8074 with `PROCTORING_MODE=remote` and
`PROCTORING_BASE_URL` pointing at it. One organization, one teacher, one exam, five
candidates in progress.

| Check | Result |
|---|---|
| Proctoring service health | `{"status":"ok","service":"proctoring","mode":"remote","bus":{"backend":"memory"}}` |
| Candidate event posted to the **main app** | 200 `{"status":"logged","flag_id":1,"severity":"medium","integrity_score":...}` |
| Event visible at the service's `GET /live/{exam_id}` | 200, snapshot `"source": "proctoring_service"` with the active candidate |
| Same data at the app's `live-status` endpoint | 200, agrees with the service |
| Teacher monitor page (served by the main app) | 200 and shows the event |
| **Proctoring service killed**: candidate submits | 302 - the exam keeps working |
| Proctoring service killed: teacher monitor page | 200 |
| Proctoring service killed: `live-status` endpoint | 200 with the last known data |

The split holds: the event crosses the process boundary, both views agree, and
losing the service degrades the live view instead of taking an exam down.

## Cycle 36 - the last contrast nodes, a lint gate, and a real bug it found

- **Accessibility: 15 of 15 pages now report zero critical and zero serious
  violations.** The last two were links styled as buttons (`.btn-link` on the
  admin dashboard) and the translucent green and red result badges on the
  candidate report, which needed an explicit surface colour as well as ink. axe
  was re-run after each change; the final run is clean.
- **C36-1 (S2, fixed) `scripts/seed_super_admin.py` crashed instead of
  prompting.** Two lines read `args.non-interactive`, which Python parses as
  `args.non` minus an undefined name `interactive`: running the script without
  `--email`, or without a password, raised `NameError` instead of asking for the
  value or printing the documented error. It is `args.non_interactive` now, and
  both paths were exercised: no email gives the clean "Email is required in
  non-interactive mode" error, no password gives the matching password error.
  Found by the new lint gate, which is exactly what the gate is for.
- **Lint gate in CI.** `setup.cfg` configures flake8 and a new `lint-gate` job
  runs it pinned at 7.1.1. The gate selects **E9 (syntax) and F821 (undefined
  names)** only - the two classes that are certainly broken - so it fails on a
  real defect like C36-1 without turning style into a red build. Current count:
  0.
- **The four files the earlier import cleanup had to skip** now have their dead
  imports removed too (13 more names across analytics, assessment sections, the
  evaluation router and the notification service), each removal verified by
  re-parsing the file, with the analytics, evaluation and notification suites
  re-run green.
- **Cleanup backlog, measured, not hidden:** 135 unused imports remain on lines
  that also import live names (mostly `from x import a, b` where only one is
  used), 7 redefinitions, 3 f-strings without placeholders, 10 unused locals and
  11 pointless `global` statements. None of them is a correctness risk, and the
  gate above catches the class that is.

---

## Cycle 35 - live monitor under load across the split

Conditions: same two-process setup, 20 candidates streaming proctoring events and
5 teachers polling live status concurrently for 12 seconds, rate limiter off, one
vCPU, load generator on the same box.

| Path | Requests | p50 | p95 | p99 |
|---|---|---|---|---|
| Candidate event ingest (main app -> service -> DB) | 937 | 233 ms | 406 ms | 567 ms |
| Teacher live status (main app -> service) | 242 | 228 ms | 387 ms | 573 ms |

1,179 requests in 12 seconds, about 98 rps, **zero non-200 responses**. Flags
persisted in the shared database (60 rows - the service coalesces repeated
identical events per session rather than storing one per request), and all 20
sessions carried an integrity score, so the score survives the boundary too.

Caveats, stated plainly: one CPU core and the load generator on the same box, so
these are floor numbers, not a capacity plan; the WebSocket fan-out was not part
of this run (the polling endpoint was), and the in-memory bus means a single
service instance - a Redis bus is the configuration for more than one.

---

## Cycle 31 - the quick start, run on a fresh clone

Method: `git clone` of the branch into an empty directory, then the README's
commands in the order they are written, against an empty PostgreSQL database.

Every step worked: clone, `.env` from the example, `run_migrations.py upgrade`
(13 of 13, no bootstrap needed on a database that is truly empty), `seed_super_admin.py`,
`seed_demo.py` (two organizations, 45 users, two cohorts, a live and a finished
exam), `uvicorn main:app`, `/health` 200, the platform admin's sign-in landing on
`/admin/dashboard` with a 200, and the demo teacher's sign-in landing on
`/teacher/dashboard` with a 200 and a 108 KB page.

Two documentation improvements came out of it: the README now carries the exact
sequence as one block, including both seed commands and the environment variables
they need, and it says the sequence was executed end to end rather than assembled
from memory. Nothing in the code changed.

---

## Cycle 30 - ServiceNow export against a stub provider

Method: `IntegrationService.sync_to_servicenow` driven directly with a stub
provider that records calls and can be told to fail, over an exam with two graded
results.

| Case | Result |
|---|---|
| First sync | success, metadata + both results pushed, one record per entity |
| Second sync, unchanged | no new records, no repeat push |
| Results push raises | **500 before the fix**, `partial_success` with the results recorded as failed after it |
| `retry_failed_sync` on the failed record | retried, status synced, attempt count incremented |
| Forced resync | pushes again, still exactly one record per entity |

- **C30-1 (S2, fixed) A ServiceNow outage during the results push lost the
  attempt.** `provider.sync_results` was called without a guard, so an exception
  propagated out of the service as a 500, no failed `SyncRecord` was written, and
  the retry job had nothing to pick up - the export silently never happened. It
  now records every pending result as failed with the provider's error and answers
  `partial_success`, which is what the failed-sync screen and the worker's retry
  loop expect. A second bug fell out of the fix: after recording those failures the
  normal loop would have inserted a second record for the same idempotency key and
  hit the unique constraint, so the loop is skipped once the failures are recorded.
- `testing/test_phase33_servicenow_sync.py`: 5 tests covering the table above.

Suites re-run green: integrations, admin, route regressions.

---

## Cycle 29 - auto-submit and auto-finalization

Method: three exams built around the boundaries on PostgreSQL, each with one
`in_progress` session, then the worker's finalization pass run for real.

| Case | Before the fix | After |
|---|---|---|
| Own deadline passed, exam still open | finalized | finalized |
| Exam ended, session has **no** deadline | **never finalized** | finalized |
| Exam ended, deadline set beyond the exam end | **never finalized** | finalized |

- **C29-1 (S2, fixed) An attempt was only ever finalized by its own deadline.**
  The worker looked exclusively at `overall_deadline`, so a session without one -
  or one whose deadline sat beyond the exam's end - stayed `in_progress` for ever
  once the exam closed. The examiner saw an attempt that never finished, no
  submission and no result existed, and the candidate never got a report. The
  worker now also finalizes any in-progress session whose exam has ended, de-duped
  against the deadline query. `testing/test_phase32_auto_finalization.py` covers
  all three paths plus "an open exam is left alone" and "running twice does not
  duplicate the submission or the result".
- What people see afterwards, checked over HTTP on the same database: the
  teacher's submissions page returns 200 and lists the auto-submitted candidate,
  and the candidate's report renders (200). The candidate dashboard still lists
  the ended exam, which is the past-assessments list rather than an invitation.

---

## Cycle 28 - exam-assignment notifications, with idempotency

C27-1 is now implemented rather than left as a decision: a candidate missing
"you have an assessment" is a defect, not a preference.

- `_notify_assigned_candidates` in `teacher_r.py` writes one in-app notification
  per member of the group when an exam is created: category `candidate`, event
  `assessment_assigned`, the exam window and duration in the message, and the
  instructions page as the action URL. It reuses `NotificationService.send_notification`,
  so the existing preference and channel machinery applies.
- **Duplicate protection** is an idempotency key per exam and recipient
  (`assessment-assigned:{exam_id}:{recipient_id}`), checked by the delivery log
  the notification service already keeps. Verified: running the notification
  twice for the same exam writes nothing the second time, while a second exam
  correctly adds one per member.
- **Failure isolation:** the whole block is wrapped, so a notification problem can
  never fail exam creation, and the email path is a background task that cannot
  affect the client's response.
- Verified on a real server as well as in the tests: three members, three rows,
  then a second exam adds three more and an announcement adds one each on top.

`testing/test_phase31_assignment_notifications.py`: 5 tests - one per member with
the right category and action URL, no duplicate on a repeat, a second exam adds
one each, a raising email sender still leaves the notifications and a 200, and the
candidate sees the title on their dashboard.

Suites re-run green: notifications, admin, route regressions, candidate engine,
concurrent submit.

---

## Cycle 27 - notifications end to end (partial)

Method: real server on PostgreSQL with one teacher and three candidates in a
group, counting `notifications` rows before and after each action.

| Action | In-app notifications created |
|---|---|
| Teacher creates an exam for the group | **0** |
| Teacher creates a second exam | 0 |
| Teacher posts a group announcement | **1 per candidate** (3 rows, one each) |
| Candidate dashboard | shows the announcement and the exam |

- **C27-1 (S3, needs a decision) Assigning an exam notifies nobody in the app.**
  Creating an exam fires the assignment email through the background task, but no
  `notifications` row is written for the candidates, so the in-app bell has
  nothing in it for the event that matters most to a candidate. Announcements do
  write one row per recipient, which is the pattern assignment could follow. This
  is a product decision - adding a notification on assignment also means deciding
  what the retry and duplicate rules are - so it is logged, not implemented.
- Announcements are delivered per recipient and appear on the candidate
  dashboard. Duplicate sends, the email-failure path and the retry behaviour of a
  failed send were **not** verified in this cycle; the run ended first.

---

## Cycle 26 - the last four contrast items, and an accessibility gate in CI

- **C25-3 fixed.** The four remaining findings were component colours, not global
  ones: stat values hard-coded inline as `#10b981` / `#4f46e5` (inline `!important`
  cannot be theme-aware, so they are now `stat-value-success` / `stat-value-primary`
  classes with a light and a dark value), and `.bg-success.text-success` result
  badges on the candidate report. Re-ran axe over the same 15 pages: **zero
  critical, and 13 of 15 pages with no critical or serious finding at all** (up
  from 11). The two that still report something are the admin dashboard's
  `.btn-link` count (2 nodes) and eight badge nodes on the candidate report where
  a utility class still wins; logged, not guessed.
- **Accessibility gate in CI.** New `accessibility` job in
  `.github/workflows/ci-cd.yml`: pinned `axe-core@4.10.2` and
  `puppeteer-core@23.9.0`, seeds the demo dataset, starts the app, runs
  `scripts/a11y_scan.js` as four roles and **fails the build on critical
  violations only**, uploading the JSON report as an artifact. The threshold is
  critical-only on purpose: the serious items that remain are component colour
  decisions, and a gate that blocks on them would just get disabled.

---

## Cycle 25 - accessibility with axe-core, not eyeballing

Method: axe-core 4 driven by puppeteer against a real server on the demo dataset,
every page loaded as the role that uses it (platform admin, org admin, teacher,
candidate), rules `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa` and `best-practice`.

**Result: zero critical violations on all 15 pages, and 11 of the 15 pages now
have no critical or serious violation at all.** Before the fixes there were 7
critical `select-name` nodes across 5 pages and serious `color-contrast` on every
single page (up to 64 nodes on the submissions page).

- **C25-1 (S2, fixed) Seven `<select>` elements had no accessible name** -
  organisation, role, status, entity-type, question-type and the two dashboard
  filters. Each now carries an `aria-label` describing what it filters; the
  screens look identical. Verified: `select-name` is gone everywhere.
- **C25-2 (S2, mostly fixed) Contrast.** Bootstrap's stock `success`, `primary`,
  `info`, `warning`, `danger` and `secondary-subtle` colours, its default link
  blue, and the brand text in a navbar that is dark in both themes all measured
  below the WCAG AA 4.5:1 ratio on this theme's surfaces. `static/style.css` now
  pins a compliant colour for each, per theme, and re-running axe confirmed the
  counts fall from every page having violations to four pages having a few.
- **C25-3 (S3, open, logged with selectors)** What is left is four specific
  utility combinations on four pages: `.btn-link.text-decoration-none` on the
  admin dashboard (2 nodes), an `h2` inside a glass card on the teacher dashboard
  (1), `.text-success` inside a card on the candidate dashboard (1), and
  `.bg-success.text-success` badges on the candidate report (8). Each needs a
  colour decision for that component rather than another global override, so they
  are logged rather than guessed at the end of a run.

The scanner lives at `/tmp/axe_scan.js` in this environment (axe-core and
puppeteer-core installed there); it is not committed because it is a harness, not
part of the product.

---

## Cycle 24 - the ownership consolidation, the two big functions, and the unused imports

**C22-1 done.** `teacher_r.py` now has one place for the rule: `_my_groups`,
`_my_group_ids`, `_owned_group`, `_owned_exam` and `_require_owned_exam`. All 23
hand-written comparisons are gone (a grep for `teacher_id == current_user.id` in
that file returns nothing). Every call site keeps the answer it gave before:
403 for the API and file endpoints, 404 for exam delete, 302 to the dashboard for
the HTML pages that redirect. The flags page keeps its deliberately wider rule -
a colleague in the same organization may review flags - and now says so in a
comment instead of looking like a bug. `testing/test_phase30_teacher_ownership_contract.py`
pins ten observable answers for an owner and a non-owner; it was written and run
green **before** the refactor, so it is a real characterisation test, not a
description of the new code.

**`evaluate_attempt` split.** 527 lines to a 130-line method plus
`_load_attempt_context`, `_section_totals`, `_pass_fail_status` and
`_store_exam_result`. The per-question grading loop stayed inline, because that is
where the behaviour is subtle. `_store_exam_result` deliberately reproduces the
original create-versus-update asymmetry: identity, release state and submission
timestamp are written once, and an update only performs the release transition,
so turning results off in an exam cannot un-release a published result.

**`submit_exam` split.** The 295-line `process_submission` closure became
`_process_submission(db, exam_id, current_user, form_data)` at module level; the
route is now form parsing, the threadpool call, the WebSocket broadcast and the
redirect.

**Unused imports cleared.** 115 unused imported names removed from 49 modules.
Four files were skipped because the mechanical removal would have produced
invalid syntax; they are listed by the tool and left alone rather than edited by
hand at the end of a run.

Verification after all of it: every module green (auth, exams, groups, dashboards,
submissions, critical fixes, phases 1-30, notifications, timers, role navigation,
the end-to-end acceptance test and the 18 PostgreSQL staging tests), plus the
real-server harness at 21 of 21 checks including five concurrent submits.

---

## Cycle 23 - full-suite pass and five-role smoke at this HEAD

Every module in `testing/` was run at this commit, module by module (the command
limit in this environment does not allow one `discover` run of the whole suite in
a single step). All green: auth, exams, groups, dashboards, submissions,
critical fixes, phases 1-12 including the end-to-end acceptance test, 13-29,
notifications, per-question timer, role navigation, independent verification,
and the 18 PostgreSQL staging tests against a local PostgreSQL 14/16.

Five-role HTTP smoke on a real server with a super admin, an org admin, a
teacher, a student and an HR user: every page returned 200 except an HR user
requesting another teacher's exam submissions, which correctly redirects - that
is the per-teacher ownership rule working, not a defect.

**The ownership-check consolidation is queued, not done.** Collapsing the 23
hand-written `teacher_id`/`organization_id` comparisons in `teacher_r.py` into
one helper with tests proving identical behaviour is the right refactor, and it
needs more room than the end of a run leaves: each call site has to be checked
for whether it should answer 403, 404 or a redirect, which is exactly the detail
that differs between them today. The plan for the next run is written in C22-1.

---

## Cycle 22 - code quality pass and a user guide

Measured, not guessed (AST scan over the non-test Python in the branch):

| Metric | Value |
|---|---|
| Python files / lines (excluding tests) | 32,321 lines |
| Largest modules | `routers/student_r.py` 2,867, `routers/teacher_r.py` 2,726, `modules/evaluation/service.py` 1,680 |
| Longest functions | `evaluate_attempt` 526 lines, `submit_exam` 339, `ingest_event` 312, teacher `dashboard` 307, `process_submission` 291 |
| Imported names never used in their file | 185 across 61 files |
| Repeated ownership check (`teacher_id == current_user.id` and its inverse) | 23 occurrences in `teacher_r.py` |

- **C22-1 (S3, open) Unused imports and duplicated ownership checks.** 185 unused
  imported names is noise a reviewer will notice; the 23 hand-written
  `exam.group.teacher_id != current_user.id` checks are the same rule copied
  around, and that is exactly the shape of check that produced C11-1 (one copy
  was missing an organization condition). A single `_owned_exam_or_403(db, exam_id,
  user)` helper used everywhere would be both cleaner and safer, but rewriting 23
  call sites is not something to do at the end of a run - it is queued, not done.
- **C22-2 (S3, open) Two handlers are very large.** `evaluate_attempt` at 526
  lines and `submit_exam`/`process_submission` at 339/291 are the hardest places
  to change safely. Splitting them is a refactor with real regression risk; noted
  with the numbers rather than attempted.

One honest caveat on the dead-code count: a naive "function never referenced"
scan flags 143 names, but FastAPI route handlers are referenced by their
decorators, so most of those are false positives. The two metrics above (unused
imports, duplicated checks) are reliable; the dead-function number is not, and is
not reported as a finding.

`docs/USER_GUIDE.md` now documents what each of the four roles actually does,
screen by screen and in the order a person does it, plus the limits a user will
hit: HR cannot import users (403 - documented, permission unchanged, decision
left open), no self-service password reset, no server-side pagination yet, camera
and phone detection unverified on hardware, and email skipped when SMTP is not
configured. Linked from the README.

---

## Cycle 21 - a one-command demo dataset, and a walkthrough on it

`scripts/seed_demo.py` builds what an interview demo needs in one command: two
organizations, a platform admin, an org admin, an HR/placements user, two
teachers, 40 students in two named cohorts, a live exam with six questions across
the classic data-structure topics, a finished exam with 20 graded submissions and
results released, two proctoring flags, and one audit entry so the governance
screen is not empty. It refuses to run on a database that already has data unless
`--force` is passed, and `--force` only adds a second tenant - it deletes nothing.

Verified by walking the dataset as five people on a real server: platform admin
(dashboard, users, organizations, audit logs, results), org admin (organizations,
users, results), HR (dashboard, question bank), teacher (dashboard, live monitor,
submissions of the finished exam) and a candidate (dashboard, the live exam page,
the released report). 16 of 16 pages returned 200, the submissions page lists the
seeded candidates, and the candidate's report renders the released result.

The README now documents the script under Quick Start.

---

## Cycle 20 - persona walkthroughs

Judged as people doing a job, on a real server, not as routes.

**Org head onboarding a second department.** Creating a teacher through the admin
API returned 201 with the right organization, and that new teacher could create
their own group straight away. This path works.

**A messy 200-row sheet.** 194 real rows (190 generated plus a duplicate, a row
of spaces and a row with no `@`), with mixed-case and space-padded emails, blank
names, blank lines and an extra column the app does not use: 191 imported, 3
rejected with a specific reason each (invalid or missing email, duplicate
address). Emails are stored lowercased and trimmed, the duplicate is stored once,
blank lines are skipped and unknown columns are ignored. This is the behaviour a
person would hope for.

- **C20-1 (S3, fixed) The two imports disagreed about a missing name.** A row
  without a name was rejected by the admin import ("Missing user name") while the
  teacher's group import derives a name from the address, so the same sheet
  behaved differently depending on which screen it was pasted into. The admin
  import now derives the same way (`Nameless.Person@Example.com` becomes
  "Nameless Person"). Regression test added.
- **C20-2 (S3, decision) An HR user cannot import a cohort at all.** HR
  normalises to examiner, and both user-import endpoints require an org admin, so
  the persona "HR user importing a 200-row sheet" is impossible today: 403. Either
  HR should get the import scoped to their own organization, or the answer is
  "an org admin does the import" and it belongs in the user guide.

**A candidate on a phone with a bad connection** could not be simulated honestly
in this environment: there is no throttling or packet loss harness here, and the
headless browser will not emulate a real phone. The parts that can be tested
without that - the exam page rendering at a narrow width, answers saved before
and after the deadline, the timer state after expiry - were covered in cycles 7,
9 and 17.

---

## Cycle 19 - the rest of the suite, five roles over HTTP, stale doc claims

- **C19-1 (Medium, fixed) 23 more tests never ran in CI.** `test_auth`,
  `test_exams`, `test_groups`, `test_dashboards` and `test_submissions` are
  written as bare pytest-style functions, so `unittest discover` - the command
  CI runs - collected nothing from them. Wrapped in a `TestCase` per file the
  same way as cycle 8; all 23 pass. Discovery now reports 354 tests.
- **Five-role smoke over HTTP** on a real server with a super admin, an org
  admin, a teacher, a student and an HR user: 19 of 19 role pages returned the
  expected 200. HR routes to the teacher dashboard (the role normalises to
  examiner), an org admin's landing page is `/admin/organizations` and
  `/admin/dashboard` is correctly super-admin only, and an HR user gets the
  ownership redirect on another teacher's exam - which is the per-teacher scoping
  working, not a failure.
- **C11-4 closed as intended, not a bug.** `/admin/organizations` answers 200 to
  an org admin because that is their landing page; it lists only their own
  organization, the "+ New Organization" button is hidden behind
  `is_super_admin`, and the create endpoint itself requires
  `require_super_admin_api`.
- **Doc claims re-checked.** "Immutable audit logging" is now true for admin and
  teacher mutations, and nothing in the code deletes audit rows (checked, no
  `delete` on `AuditLog` anywhere).

---

## Cycle 18 - the remaining teacher audit hooks, and a student-organization bug

- **Audit coverage completed for the teacher paths named in cycle 14**: group
  create (`teacher.group.create`), group delete (`teacher.group.delete`), member
  add (`teacher.group.member_add`), member remove
  (`teacher.group.member_remove`), student create (`teacher.student.create`),
  student update (`teacher.student.update`), student delete
  (`teacher.student.delete`) and exam edit (`teacher.exam.edit`). Result release
  already writes its own entry through `EvaluationService.toggle_result_release`.
  `testing/test_phase29_teacher_audit_and_student_org.py` covers the group,
  member and student paths.
- **C18-1 (High) A student created from the teacher dashboard belonged to no
  organization.** `POST /teacher/student/create` built the `User` with email,
  name, password hash and role, and no `organization_id` at all. The account was
  then invisible to every organization-scoped screen - the teacher's own student
  list, the org admin's user list - and the profile page (scoped in cycle 11)
  returned 404 for the teacher who had just created it. Fixed by setting
  `organization_id` from the teacher. Regression test asserts the stored value,
  not just the redirect.

Suites re-run green: phase 10, 19, 26, 28, 29.

---

## Cycle 17 - timing edges

Method: real server on PostgreSQL with four exams and five sessions built around
the boundaries, then requests that cross each one.

| Case | Expected | Actual |
|---|---|---|
| Exam that starts in an hour | refused | 302 to the dashboard |
| Exam that ended a minute ago | refused | 302 |
| Open exam | loads | 200 |
| Submit on an ended exam | refused | 302 |
| Save an answer after the session's overall deadline | refused | 400 "Overall exam deadline has expired. Answer rejected." |
| Timer state after that deadline | expired | `{"status": "submitted", "is_expired": true}` - the session was finalized |
| Answer 1.5 s before the deadline | accepted | 200 |
| Answer 4.5 s after it | refused | 400 |

Timezone handling: a naive ISO string is treated as UTC, an explicit `+05:30`
offset converts to the correct instant, and both exam forms convert the browser's
local `datetime-local` value with `new Date(...).toISOString()` before sending, so
a teacher in IST gets the time they picked. A DST-gap local time
(`2027-03-14T02:30` in America/New_York, which does not exist) has no special
meaning: it is read as naive UTC. Worth a doc line for API clients - send an
offset, or the time is taken as UTC.

Server clock skew: the app computes deadlines from `utc_now()` on the server, and
the boundary test above (accepted at -1.5 s, refused at +4.5 s) is the behaviour
that matters; a client whose clock is wrong cannot extend its own deadline.

---

## Cycle 16 - backup/restore and upgrade on a populated database

Dataset: the load database - 201 users, 1 organization, 200 group memberships,
5 exams, 50 questions, 100 options, 341 exam sessions, 100 submissions, 100
proctoring sessions, 602 proctoring events. PostgreSQL 16.2.

**Backup and restore.** `pg_dump --no-owner --no-privileges` produced 378 KB;
restoring it into an empty database with `ON_ERROR_STOP=1` exited 0 and every
one of the twelve tables matched the source row-for-row. The restored database
then booted the application: `/health` 200 and `/teacher/dashboard` 200 with the
full 530 KB page, so the restore is faithful rather than merely syntactically
valid. One practical note for the runbook: `pg_dump` must match the server's
major version - the 14.x client on this box refuses a 16.x server, and the
bundled 16.x binary was needed.

**Upgrade on a populated database.** Took the restored copy, dropped the two
phase-13 columns and deleted the phase-13 row from `schema_migrations` to
simulate a deployment that predates that step, then ran
`python migrations/run_migrations.py upgrade`. Exit 0, both columns added, and
every table's row count identical before and after: the upgrade is additive and
touches no data.

Both are repeatable scripts (`/tmp/cycle16.py` in this environment); nothing in
the repository changed for this cycle, so there is no commit beyond this log
entry.

---

## Cycle 15 - teacher dashboard: measured, and a tenant leak found in it

Measured on PostgreSQL with the load dataset (200 students, 5 exams, 100
submissions), in-process client, SQL statement counting through a SQLAlchemy
event listener, median of six requests:

| Metric | Before | After |
|---|---|---|
| SQL statements per request | 11 | 11 |
| Server-side render time (median) | 17.9 ms | 20.1 ms |
| Response size | 530 KB | 530 KB (single-org dataset) |
| Students listed | every student on the platform | only this teacher's students |

- **C15-1 (High, cross-tenant read) The teacher dashboard listed every student on
  the platform.** `all_students` was `User.role == "student"` with no
  organization filter, so any teacher saw every organization's students in the
  students panel. Fixed: the list is now the students in the teacher's own
  organization who are members of one of the teacher's groups, which is the same
  rule the student profile page enforces. Regression test added to
  `test_phase26_tenant_isolation.py`.
- **C15-2 (Medium, perf, needs a decision) The dashboard ships every student card
  in the HTML.** Each card is about 2.6 KB of markup, so a 200-student cohort is
  a 530 KB response that the browser then paginates client-side at 10 rows a
  page. Query count and server render time are already fine (11 statements,
  18 ms); the payload is the cost, and it is what makes this the slowest call at
  every load level. The fix is server-side pagination or a lighter card, both of
  which change what the page looks like, so it stays on the list for Ansh rather
  than being done unilaterally.

---

## Cycle 14 - teacher audit hooks and admin import limits (C13-1, C13-2, C13-3 fixed)

- **C13-1 fixed.** `routers/teacher_r.py` now records audit rows through one
  helper (`_audit`) for: exam create (`teacher.exam.create`), exam delete
  (`teacher.exam.delete`), cheat-flag review (`teacher.flag.review`, with the
  decision in the metadata) and group bulk import (`teacher.group.bulk_import`,
  with imported/already-members/failed counts). Each row carries the actor, the
  organization, the entity id and, where the handler has a request, the client
  IP. An audit failure is logged and swallowed so it can never break the action.
  Verified on the real server: all three teacher actions that wrote nothing now
  write exactly one row, and the three admin actions still write one.
- **C13-2 fixed.** `POST /api/v1/admin/users/bulk-import` now enforces the same
  5 MB cap as the question-bank import, rejects a filename that is not `.csv`,
  rejects content that is not UTF-8, and reports a row with missing columns as a
  row error instead of raising: the 6 MB body that returned 500 now returns 400
  with a clear message. The root cause of the 500 was `row.get(...)` returning
  `None` for a short row and the handler calling `.strip()` on it.
- **C13-3 fixed.** A non-CSV filename is refused with 400 when a file is
  uploaded.

`testing/test_phase28_audit_and_uploads.py`: 8 regression tests (four audit
coverage, four upload limits). Suites re-run green: phase 10, 18, 19.

Still to do: group create/delete, add/remove member, student create/update/delete,
exam edit and result release do not audit yet (the helper is in place, the calls
are not), backup/restore, upgrade on a populated database, the timing edges, and
the teacher-dashboard render cost.

---

## Cycle 13 - audit-log completeness and upload validation

Method: real server on PostgreSQL, one organization with a teacher, an org admin
and a student, a cheat flag seeded, then six sensitive actions run over HTTP
while counting `audit_logs` rows before and after each one.

### Findings (logged, not yet fixed - the run ended here)

- **C13-1 (High, governance) No teacher action is audited.** Creating an exam,
  reviewing a cheat flag and bulk-importing students each wrote **zero** audit
  rows, while the same shape of action through the admin API writes one (role
  change, password reset, user bulk import all audited). `routers/teacher_r.py`
  contains no `log_audit` call at all; the README advertises "immutable audit
  logging for security governance and traceability", so this is a claim the code
  does not back. Fix: call `AdminService.log_audit` from the teacher paths that
  change state (exam create, flag review, bulk import, and any archive/delete),
  with the actor, organization, entity and IP the admin paths already record.
- **C13-2 (Medium) `POST /api/v1/admin/users/bulk-import` returns 500 on a 6 MB
  CSV.** The handler reads the whole upload and has no size limit and no
  extension check, unlike the question-bank import, which rejects oversize, wrong
  extension and undecodable input with a 400 and a clear code. A 6 MB body
  produced `{"detail": "Internal server error"}`. Fix: the same 5 MB cap, the
  same `.csv` extension check when a file is uploaded, and a 400 rather than a
  500 for a row the database rejects.
- **C13-3 (Low) The admin bulk import accepts a file named `users.exe`** and
  imports it, because only the content is parsed. Harmless today, inconsistent
  with the question-bank import, and worth rejecting on the filename when a file
  is supplied.

### What passed

Question-bank CSV import rejected a non-CSV extension, a 6 MB file and binary
garbage, each with a 400 and a specific error code, and accepted a valid CSV.
Admin role change, password reset and user bulk import all wrote audit rows.

---

## Cycle 12 - CSRF on the JSON API, enforced

C11-3 is now a fix instead of a decision, because it can be done without
touching the pages one by one.

- `core/csrf_middleware.py`: a state-changing request (`POST`, `PUT`, `PATCH`,
  `DELETE`) on an `/api...` path that authenticates through the `access_token`
  cookie and carries no `Authorization` header must now present a valid CSRF
  token, or it gets 403 with a JSON detail. Bearer clients are untouched: they do
  not depend on a cookie, so a cross-site page cannot ride them. HTML form routes
  keep their existing per-route `csrf_protect`, which already covers login and
  register.
- `templates/base.html`: the page exposes the signed, session-bound token in a
  `csrf-token` meta tag (Jinja global `csrf_token_for_request` in
  `core/templates.py`) and wraps `window.fetch` so every same-origin
  state-changing request carries it. One place to change instead of the 17
  `fetch` calls across 9 templates.

Verified on a real server, not just in the test client: signed in through the
form, the dashboard carries the meta token, the same cookie POST is 403 without
the header and 200 with it. `testing/test_phase27_csrf_api.py` covers all four
cases (refused without a token, accepted with the page token, bearer unaffected,
reads unaffected). Affected suites re-run green: phase 2, 10, 19, 22, 23, 24, 26,
role navigation.

Still open from this cycle's list: audit-log completeness, upload validation,
backup and restore, upgrade on a populated database, the timing edges, the
remaining medium and low items, and the teacher-dashboard render cost (measured
as the slowest call at every load level, not yet optimised).

---

## Cycle 11 - IDOR, privilege escalation, mass assignment, CSRF

Method: two organizations seeded on PostgreSQL, each with a teacher, an org admin
and two students (one in the teacher's group, one in the org but outside it), then
22 requests over HTTP with real bearer tokens, including a cookie-authenticated
session for the CSRF check.

### Findings and fixes

- **C11-1 (High, cross-tenant read) `/teacher/student/{id}/profile` rendered any
  student in the database to any teacher.** The handler looked the user up by id
  and role only; the shared-group lookup that followed only decided what to
  display, not whether to serve the page. A teacher from organization B got a
  200 with organization A's student name and email in it. Fixed: the student must
  be in the teacher's organization *and* in one of the teacher's groups, else
  404. Verified on the real server: the same request now returns 404, and the
  teacher's own student still loads.
- **C11-2 (High, cross-tenant write) `POST /teacher/api/create_exam` accepted any
  `group_id`.** A teacher could create an exam owned by their organization inside
  another organization's group (confirmed in the database: exam
  `organization_id` = org A, `group_id` = org B's group). Fixed: the group has to
  belong to the teacher and their organization, else 403. Verified on the real
  server: 403 and no row created.
- **C11-3 (Medium, superseded by cycle 12) The JSON API trusts a cookie and
  needs no CSRF token.** `access_token` is set `httponly, samesite="lax"` and a
  cookie-authenticated `POST /teacher/api/create_exam` with no CSRF token
  succeeded. `SameSite=Lax` means a cross-site form POST does not carry the
  cookie, so this is not exploitable in a current browser; it becomes one the
  moment `SameSite` is relaxed or a same-site gadget exists. Left as a decision
  rather than changed unilaterally: either require the CSRF token on
  cookie-authenticated unsafe methods, or stop accepting the cookie on `/api`
  routes and keep bearer tokens for them.
- **C11-4 (Low, needs a decision) `/admin/organizations` answers 200 to an org
  admin.** The page shows only that admin's own organization (no other orgs are
  listed), so it is not a leak, but the route reads like a platform screen. Worth
  a yes on whether an org admin should see it at all.

### Checks that passed

Twelve cross-tenant and cross-role blocks held: another org's exam submissions,
CSV export, settings, monitor, group page, student report and student flags all
refused (302/403); a student refused the teacher and admin screens and another
org's exam; a student refused another org's report. Public registration refused
`role=teacher`, `role=org_admin` and `role=super_admin` with 403 and created no
account. Mass assignment could not move an exam: extra `organization_id`,
`creator_id` and `role` fields in the create payload left the exam in the
teacher's organization with the teacher as creator.

### Not covered in this cycle

Audit-log completeness for sensitive actions and upload validation were on the
list for this pass and are not done yet; they move to the next cycle.

---

## Cycle 10 - capacity with gunicorn and 4 uvicorn workers

Conditions: gunicorn 27.0.1, `-k uvicorn.workers.UvicornWorker -w 4`, PostgreSQL
14 local, 200 students, 5 exams, 100 pre-existing submissions, rate limiter off,
DB pool 10 + 5 overflow per worker, **1 vCPU** (`nproc` = 1), load generator on
the same box. Each client loops the same four calls: one write
(`POST /student/api/cheat_flag`) and three reads (exam page, teacher dashboard,
proctoring live status). 8-10 s per level.

| Concurrency | Throughput | p50 | p95 | p99 |
|---|---|---|---|---|
| 10 | 45 rps | 84 ms | 930 ms | 1.5 s |
| 25 | 35-48 rps | 278-443 ms | 1.7-2.0 s | 2.7-3.0 s |
| 50 | 39 rps | 986 ms | 2.9 s | 4.5 s |
| 100 | 32 rps | 2.1 s | 6.8 s | 9.7 s |
| 200 | 14 rps | 3.8 s | 7.6 s | 10.8 s |

Per endpoint at 25 concurrent: cheat-flag ingest p50 289 ms, exam page 313 ms,
teacher dashboard 567 ms, live status 363 ms. The teacher dashboard is the
slowest call at every level (p95 2.8 s at 25, 3.6 s at 50, 6.2 s at 100).

**First bottleneck: the single CPU core.** Throughput peaks at the lowest
concurrency and falls as clients are added, while p95 grows roughly linearly:
the box is CPU-saturated, so extra workers and extra connections only queue.
Second bottleneck behind it is the teacher dashboard render (template + queries
per request), then the per-worker DB pool once concurrency passes 50.

**The 4-worker comparison cannot be made on this hardware.** A 1-worker gunicorn
control on the same harness produced 8.3 rps at 25 concurrent and 3.2 rps at
100, with p95 around 30 s (head-of-line blocking on a single event loop), while
an earlier direct-uvicorn single-worker run on the same workload measured 62 rps
at 25. Those two single-worker results cannot both describe the same system, so
neither the ratio nor the absolute difference between 1 and 4 workers is
reported here as a capacity finding. What is solid is the 4-worker curve above
and the fact that it is CPU-bound.

**Concurrent-exam estimate, clearly labelled.** With this mix, one active
candidate who autosaves and polls a timer twice a second costs about 8 of these
requests per second; 35-45 rps therefore supports roughly **4-6 candidates** at
that rate, and roughly **130 candidates** at the gentler rate of one request
every 15 seconds. Total users who could be signed in is not bounded by this
measurement at all (idle sessions cost nothing); it bounds candidates actively
answering at the same moment. Both figures are estimates from a single-core box
and need a 4-8 core host to become real numbers.

One unexplained `500` appeared in the first 25-concurrency run and did not
reproduce in three later runs; server logs from that run were discarded, so it
is logged here rather than diagnosed. Server logs are now captured for every
run.

---

## Capacity measurements

Conditions: local PostgreSQL 14, one uvicorn worker, 200 students, 5 exams, 100
submissions, mixed read/write workload, rate limiter off, 2 vCPU sandbox.

| Concurrency | Throughput | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|
| 10 | 67 rps | 104-176 ms | 240-388 ms | ~394 ms | 0 |
| 25 | 62 rps | 306-480 ms | 521-724 ms | ~770 ms | 0 |
| 50 | 50 rps | 843-1007 ms | 1156-2599 ms | ~2717 ms | 0 |
| 100 | 2 rps | 1094 ms (ingest only) | - | - | 0 |

First bottleneck: the single Python worker. Not covered: WebSocket traffic,
Redis fan-out, file uploads, email, ServiceNow sync, multi-worker runs, Render's
hardware.

---

## Waiting on Ansh (do not do unilaterally)

1. Run the background worker as a managed process in production. The worker
   itself exists and works (`python worker.py [interval]`, defined as the
   `worker` service in `docker-compose.yml`); what is missing is a worker
   process on the current host, so email, ServiceNow sync retries and
   auto-finalization of expired sessions do not happen there today.
2. Server-side pagination for submissions, users and results tables.
3. Composite indexes for the hot paths.
4. Auth lookup caching in Redis.
5. Trusted-proxy configuration for uvicorn/gunicorn (needed for the rate-limit
   fix to be effective in production).
6. Alembic instead of the hand-rolled migration runner.
7. Pool sizing per worker / pgbouncer if worker count grows.

## Cycle 37 - the WebSocket path across the split

Two real processes (monolith on :8068, proctoring service on :8069, shared
PostgreSQL, `PROCTORING_MODE=remote`), 20 candidate sockets posting events and 5
teacher sockets subscribed - three through the monolith URL the pages actually
open, two straight on the service.

- **C37-1 (S1, fixed) in remote mode the deployed service never saw a proctoring
  event.** `POST /api/v1/proctoring/events` and
  `GET /api/v1/proctoring/assessments/{id}/live-status` called the service
  in-process regardless of `PROCTORING_MODE`. So the monolith handled every
  event itself: the service's database tables stayed empty, its live snapshot
  was empty, and a teacher connected to its `/ws/{teacher_id}` received **0 of 20
  events** for the whole exam. Both routes now go through
  `get_proctoring_client()`, forwarding the caller's own bearer token.
  Measured after the fix: **20 of 20 delivered, 0 errors.**
- **C37-2 (S1, fixed) the service process never started its bus.** There was no
  lifespan on the service app, so `get_hub()` was never called and
  `get_bus().start()` never ran: even a service that did receive an event had
  nothing subscribed to hand it to a socket. Added a lifespan that attaches the
  hub, starts the bus, logs its health and closes it on shutdown.
  `/health` now reports `subscribers: 1`; before the fix it was `0`.
- **C37-3 (S1, fixed) in remote mode a teacher's live monitor went silently
  dead.** Both teacher pages open `ws://<host>/ws/teacher/{id}` on the monolith,
  and the monolith's own bus is silent once events go to the service - measured
  **0 of 20 events** on those sockets. The route now relays to the service's
  `/ws/{teacher_id}` in remote mode (token forwarded, both directions pumped,
  upstream closed when either side drops), and serves in-process as before when
  embedded. Measured after the fix: **12 of 12 relayed, 0 errors**.
- **C37-4 (S2, fixed) the live-status payload changed shape behind the split.**
  The service snapshot had no `student_name`, `student_email` or `session_id`,
  and returned `policy: null` for an exam whose policy had never been created,
  while the monolith payload had all four. An examiner UI reads those keys. The
  service snapshot now carries them (`session_id` as an alias of the exam-session
  id) and gets-or-creates the category default policy exactly as the monolith
  did, so embedded and remote answer identically. Caught by
  `test_phase5_proctoring`, which failed on the switch until this was fixed.
- **C37-5 (S3, fixed) the remote client's sync live-status call was unusable
  from a thread.** It used `asyncio.get_event_loop().run_until_complete(...)`,
  which raises "There is no current event loop in thread" inside FastAPI's
  threadpool. Added `live_status_async` for async routes; the sync form now uses
  `asyncio.run` and refuses loudly inside a running loop.

### Measured

| path | events delivered | latency |
| --- | --- | --- |
| monolith URL, relayed (3 teachers) | 12 of 12 | p50 795 ms, max 942 ms under 20 concurrent posts |
| service URL, direct (2 teachers) | 8 of 8 | p50 756 ms, max 905 ms under 20 concurrent posts |
| single isolated event | 1 of 1 | 18-42 ms |
| before the fixes | 0 of 20 on the service, 0 of 20 on the monolith URL | - |

The ~750-800 ms figures are 20 events posted at once through one uvicorn worker
on one CPU core, so they include ingest queueing, not just socket delivery; the
isolated number is the delivery cost. These are floors, not capacity.

- **Auth on the socket:** no token and a teacher asking for another teacher's
  stream are both refused at the handshake (HTTP 403 before accept), on the
  service route and through the relay. Verified both ways.
- **Reconnect:** a teacher socket cancelled mid-exam and reopened receives new
  events (4 of 4 through the relay). Events that arrive while the socket is down
  are not replayed - the live monitor is a live feed, and the page reloads the
  snapshot on connect. Worth knowing, not a defect.
- **Teacher drop mid-exam:** with a teacher's socket vanishing while 4 events
  were in flight, ingest still returned 200 for all of them, the service stayed
  healthy and the other teacher kept receiving.
- **Handshake window:** an event posted in the few hundred milliseconds between
  the browser's socket opening and the server registering it is dropped. The
  socket sends no "subscribed" frame, so a client cannot know. Documented, not
  changed (a client-side wait would be the fix, and no client waits today).

### Redis: the bus across two replicas, proven

A real Redis 6.2.14 server was available in this environment (bundled with the
`redislite` wheel, since no `redis-server` package is installed). Two service
replicas were started against it with `PROCTORING_BUS_BACKEND=redis` and the same
`REDIS_URL`; one teacher socket on each, 4 events ingested through replica A:

- both replicas reported `backend: redis, listener: true`;
- replica A's socket received 4, replica B's socket received 4 - every event
  reached a process that never saw the request;
- **exactly one copy each**, no duplicates: the publisher dispatches locally and
  drops its own echo from the broker (origin id);
- cross-process latency p50 10 ms (A) and 11 ms (B), max 31-34 ms.

So the in-memory bus is single-replica by construction and the split is safe to
run more than once **only with Redis configured**. That remains a decision for
Ansh: the default deployment is one service replica today.

### Tests added

`testing/test_phase34_websocket_split.py`, 11 tests: both monolith routes go
through the client and forward the caller's token; the embedded live payload
keeps the monolith keys; the remote client's async live-status hits
`GET /live/{id}` with the bearer; the sync form refuses a running loop; the
service lifespan attaches the hub (subscribers 1); the relay URL follows the base
URL scheme and encodes the token; remote mode relays while embedded serves
in-process; the Redis bus tags its origin, ignores its own echo and delivers a
foreign replica's message once.

Suites re-run green after the change: `test_phase34_websocket_split` (11),
`test_phase5_proctoring` (12), `test_phase12_proctoring_service` (16),
`test_phase16_proctoring_detection` (5), `test_phase19_route_regressions` (5),
`test_phase27_csrf_api`, `test_phase30_teacher_ownership_contract` (10),
`test_phase21_security_regressions` (2), `test_phase13_role_scoping` (7).

### Decisions for Ansh

1. Redis is now required for more than one service replica (proven above). One
   replica on the in-memory bus is correct, and is what the default config does.
2. The monolith relays teacher sockets in remote mode rather than the pages
   connecting to the service directly. Relay keeps every existing URL working and
   needs no CORS or second hostname; the cost is one extra hop per message
   (~10 ms measured) and the monolith must be able to reach the service's socket.

## Cycle 38 - the socket ack, and the cleanup backlog

- **C38-1 (S3, fixed) the socket now says when it is subscribed.** The hub sends
  `{"type": "subscribed", "teacher_id": N}` as the first frame after a teacher
  socket is registered, so a page can tell the difference between "connected" and
  "connected and receiving" - the window that silently dropped events is now
  observable. Both teacher pages ignore that frame explicitly. That guard was not
  cosmetic: their `onmessage` treats every non-`live_submission` frame as a cheat
  alert, so the ack would have rendered as `⚠️ undefined triggered a violation`
  on every page load. Verified on two real processes: 5 acks for 5 sockets, then
  12 of 12 and 8 of 8 alerts delivered, reconnect 4 of 4.
- **Cleanup, batch 1 - the small classes, cleared.** 11 pointless `global`
  statements removed from `core/cache.py` and `core/maintenance.py` (name by name,
  not line by line: a blanket removal makes the neighbouring assignment a local
  and turns the cache into an `UnboundLocalError` - caught and reverted during the
  work), 3 f-strings without placeholders, 7 unused locals (keeping every call
  whose return value was unused: the ownership check in the teacher CSV export,
  the `pg_dump`/`pg_restore` subprocess runs, the config write), 2 redundant
  imports. Suites re-run green: question bank (8), results export (4),
  assessments (8), admin (16), evaluation (11), notifications (15).
- **Cleanup, batch 2 - 118 unused names across 67 import lines.** 29 files
  rewritten to drop only the unused names, leaving the live ones on the same line
  (`from x import a, b` -> `from x import b`). Re-export surfaces were deliberately
  left alone: `models.py`, every package `__init__.py` and the multi-line
  parenthesised imports are untouched, because a name imported for other modules
  to re-export looks unused to a linter. Gate after the change: every modified
  file compiles, `import` of every module in the tree succeeds with 0 failures,
  and no undefined name or redefinition is reported.
- **Left, and why:** the 4 `status` "redefinitions" are function parameters and
  locals that shadow `fastapi.status` (`admin_r.py` query params, the integration
  service, one local in `student_r.py`). Renaming the query parameter changes a
  public API, and the local shadow is harmless, so they stay; a linter report is
  not worth an API break.

## Cycle 38 (continued) - CSV exports

Checked against a real server with real exports, using a candidate whose name is
a formula and an assessment whose title contains a comma and quotes.

- **C38-2 (S2, fixed) CSV formula injection in both exports.** A candidate name
  of `=HYPERLINK("http://evil.example","click")` was written verbatim into the
  teacher's exam export and the analytics results export. Excel, LibreOffice and
  Google Sheets treat a leading `=`, `+`, `-` or `@` as a formula, so opening the
  export could run it - and a candidate controls their own name. `core/csv_safe.py`
  now prefixes such a cell with an apostrophe (the literal text is preserved,
  nothing is evaluated); both exports pass names, emails and assessment titles
  through it. Verified after the fix: the formula cell is gone from both files,
  ordinary text, commas and quotes are unchanged.
- **C38-3 (S3, fixed) the teacher export printed an unlabelled timestamp.** The
  column said `2027-01-01 03:16:21` with no zone, so a teacher in IST read a UTC
  value as local. It now reads `2027-01-01 03:16 UTC`. The analytics export was
  already ISO-8601 with an offset; the two formats still differ, which is worth a
  decision but is not wrong.
- **Not a defect:** a submission row always has `submitted_at` (the column
  defaults to `now()`), so the "never submitted" case cannot reach the export.
  The guard stays as defensive code.

Tests: `testing/test_phase35_csv_export_safety.py`, 5 tests - the neutraliser for
every formula prefix and for numbers/None, the teacher export with a formula name
and a labelled UTC timestamp, and the analytics export with a formula name and a
formula assessment title.

## Cycle 38 (continued) - email and notification content

Rendered every notification event type and read the output as a recipient would.

- **C38-4 (S2, fixed) every notification email's button was a dead link.** The
  action URL defaulted to `/dashboard`, a relative path, which a mail client has
  nothing to resolve against - so "View in Dashboard" in every email went nowhere,
  and the plain-text part said "View details: /dashboard". Links are now absolute
  when `APP_BASE_URL` is configured (`core/config.py`, documented in
  `.env.example`); without it the in-app notification still works and the email
  keeps the relative path, which is now a documented deployment requirement.
- **C38-5 (S2, fixed) user-supplied text went into the email HTML unescaped.** A
  candidate writes their own name and an examiner writes the assessment title, and
  both were interpolated raw into the body and the header: a title of
  `Mid-term <script>alert(1)</script>` appeared verbatim in the `<h1>`, and a name
  of `<b>Ana & "Co"</b>` rendered as markup. Every event type now escapes the
  name and the title (and the catch-all branch escapes its message), while the
  subject and plain-text part stay literal text. Verified across all 13 event
  types plus the catch-all: no raw tag, no script, no unescaped name.

Tests: `testing/test_phase36_notification_email_content.py`, 4 tests over every
event type - escaped name and title, absolute links with a base URL, the
documented relative fallback without one, and the catch-all branch.

## Cycle 38 (continued) - admin screens and user-facing errors

Real server, three roles, every admin page and the admin API, plus the error
paths a person actually hits.

- **Admin screens are sound.** `/admin/dashboard`, `/admin/users`,
  `/admin/organizations`, `/admin/audit-logs`, `/admin/activity`,
  `/admin/settings/platform`, `/admin/settings/org` all return 200 with no
  unrendered template syntax and no visible `None`; the five admin API endpoints
  answer 200 with sane JSON (empty lists where there is no data yet, not nulls);
  a teacher gets the branded 403 page on the admin pages rather than a redirect
  loop or a stack trace. (`/admin/config` and `/admin/analytics` are 404 because
  they are not routes - the links in the UI point at `/admin/settings/platform`
  and `/admin/settings/org`, which do exist.)
- **C38-6 (S3, fixed) a malformed id answered a browser with pydantic internals.**
  `/teacher/exam/abc/export/csv` returned 422 JSON:
  `{"detail":[{"type":"int_parsing","loc":["path","exam_id"],"input":"abc"}]}` - a
  document type the browser renders as text, containing internals a user cannot
  act on. Page routes now render the branded error page with "That address is not
  valid. Check the link and try again." (400); API routes keep the JSON shape
  clients parse, decided by the same `_wants_json` rule the 403/404/500 handlers
  already use.
- **Already good, verified:** unknown page -> branded 404 HTML, unknown API route
  -> 404 JSON, another organization's assessment -> branded 403 page, missing
  assessment -> 403 page (not a 500), and the 500 handler still logs a request id.

Tests: `testing/test_phase37_user_facing_errors.py`, 4 tests - malformed id on a
page (page, no internals), malformed id on an API route (JSON 422), unknown page,
unknown API route. `test_phase24_error_pages` re-run green.

## Cycle 38 - full suite re-run after the cleanup

The cleanup touched 29 files, so the whole suite was run module by module on the
final tree: **53 of 53 modules green, 0 failures.** `test_postgres_staging` needs
a live PostgreSQL with a database named `exam_proctor_staging` (it derives the
name from `DATABASE_URL` unless `STAGING_DATABASE_URL` is set); with that
database present all 18 of its tests pass. Without one it errors on connection,
which is what it looked like in the first pass - environment, not a regression.

## Cycle 39 - the exam-taking page in a real browser

Chrome via puppeteer against a real server and PostgreSQL, a seeded exam with
three questions, fake camera and microphone, driving the page the way a candidate
does: log in, pass the system check, press Start, answer, reload, go offline,
reconnect, and let the clock run out.

- **C39-1 (S1, fixed) the whole exam page was inert when a CDN was unreachable.**
  The page's entire script - timer, autosave, submit, violation logging - was a
  single `<script type="module">` whose first statement imported the MediaPipe
  face detector from jsDelivr. A module's imports resolve before it executes, so
  when that CDN is blocked, slow or down, nothing on the page runs. Measured with
  the CDN unreachable: `typeof startTimer`, `saveAnswerToServer`,
  `forceSubmitExam` and `syncTimerStateWithServer` were all `undefined`, the timer
  read `--:--` for the whole session, clicking an option produced **no network
  request at all**, and the deadline never auto-submitted. A second defect hid
  behind the first: a module's functions are not global, so every inline
  `onclick` in the page ("Retry Check", "Proceed", "Submit Assessment", "Yes,
  Submit") was pointing at nothing even when the CDN did load. The script is now
  a classic script, and the face detector is loaded on demand inside
  `initializeVision()` with a try/catch, so a missing CDN costs face detection and
  nothing else. After the fix, in the same browser: timer running (29:33 and
  counting), answer saved (HTTP 200, `{"status":"saved"}`), reload restores the
  answer from the server, deadline auto-submits (`POST /student/submit_exam` 302,
  session `submitted`, submission created).
- **C39-2 (S2, fixed) "Offline (Will Retry)" never retried, and the answer was
  lost.** With the browser offline, an answer showed `⚠️ Offline (Will Retry)` -
  and nothing retried: no `online` listener, no timer, no queue. Eight seconds
  after reconnecting the indicator still read "Will Retry" and the answer was not
  in the database; a reload lost it for good. Failed answers are now queued (in
  memory and in `localStorage`, so a reload keeps them), flushed on the `online`
  event and every 15 seconds, cleared when the server accepts them, and dropped
  with the question locked when the server rejects them as expired. The indicator
  says `⚠️ Not saved - will retry` only while something is genuinely queued.
  Measured after the fix: offline answer queued, reconnected, flushed, present in
  the database (`question_id 2, option 4`), and both answers restored after a
  reload.
- **Verified working, not changed:** server-side deadline enforcement (an answer
  more than 3 seconds past the deadline is rejected and the session finalized),
  the `beforeunload` warning while an attempt is live, timer state coming from
  the server on every load (so a client clock cannot buy extra time), and the
  system-check gate (camera and microphone must pass before the exam opens).

Tests: `testing/test_phase38_exam_page_runtime.py`, 5 tests - the page script is
not a module, no static CDN import at load time, the face detector is optional,
the retry queue exists with its `online` listener and `localStorage` persistence,
and the exam controls are present. Suites re-run green: candidate engine (12),
e2e acceptance (1), proctoring (12).

## Cycle 39 (continued) - the teacher live monitor in a real browser

Two browser tabs: a teacher on `/teacher/exam/{id}/monitor`, a candidate posting a
violation through the real ingest route.

- **The socket works end to end in a browser.** The page opens
  `ws://<host>/ws/teacher/1`, receives the `{"type":"subscribed"}` frame (and
  ignores it - the guard from cycle 38 holds in a real page, no bogus toast), then
  receives the `cheat_alert` frame and renders the violation card: "🚩 Student 39,
  MEDIUM, switched tabs during the exam, LIVE". No page errors, no console errors
  from the page's own code.
- **C39-3 (S2, fixed) a new attempt inherited the previous attempt's integrity
  score.** That card read **Integrity: 9%** after a single tab switch on a fresh
  attempt. The score is computed from `CheatFlag` rows filtered by exam and
  student only - not by attempt - so six violations from attempt 1 were scored
  into attempt 2, and the auto-submit and warning thresholds read the same
  history. A student on a second attempt would have been warned and potentially
  auto-submitted before doing anything. Flags are now scoped to the attempt
  (`flags_for_attempt`), in both the ingest path and the review recompute; flags
  with no session id (created before that column was populated) still count, which
  errs toward a stricter score rather than a falsely clean one. Regression test:
  with six critical flags on attempt 1, a fresh attempt 2 now scores above 50
  rather than 9.

Tests: `testing/test_phase39_attempt_integrity.py`, 2 tests - the flag query is
attempt-scoped, and a new attempt is not scored from the previous one. Suites
re-run green: proctoring (12), proctoring detection (5), proctoring service (16),
websocket split (12).

## Cycle 39 (continued) - bulk import with the CSV a teacher actually has

Uploaded nine files a teacher could plausibly produce, against a real server, and
read what came back.

- **C39-4 (S2, fixed) Excel's own UTF-8 CSV was rejected.** "CSV UTF-8" (the
  format Excel offers first, and the only one that keeps accents) starts with a
  byte-order mark. The header check saw `\ufeffemail`, decided the file had no
  email column, and answered "The first row must be a header row including
  'email'." - for a perfectly good file. Measured: 400. Now 200, row imported.
- **C39-5 (S2, fixed) accented names were silently corrupted.** The upload was
  decoded as UTF-8 with `errors="ignore"`, so a cp1252 file - what Excel writes on
  a Windows locale - arrived with the accents deleted: "José Muñoz" was stored as
  "Jos Muoz", no error, no warning. Now decoded as utf-8-sig, then cp1252, and
  only as a last resort with replacement. Measured after the fix: the name is
  stored exactly as written.
- **C39-6 (S3, fixed) semicolon-delimited files failed with a misleading error.**
  Excel on many Windows locales writes `email;name`, which arrived as one column
  and hit the same header error. The delimiter is now sniffed (comma, semicolon,
  tab or pipe), and when a file really is one column the message says so instead
  of repeating the header rule.
- **Already good, verified:** per-row errors carry the row number and a reason
  ("Invalid or missing email address.", "That email belongs to a non-student
  account."); duplicates inside one file count as already-members rather than
  failures; quoted commas survive; CRLF from Excel works; an empty file gets a
  clear 400. The page shows the counts and the first three row errors, and now
  says how many more failed instead of stopping silently.

Tests: `testing/test_phase40_bulk_import_csv.py`, 6 tests - BOM, cp1252 accents,
semicolon, single-column file, missing email header, and row-level reporting.
`test_phase18_teacher_bulk_import` re-run green.

## Cycle 39 (continued) - the interface depended on a CDN

Every page and every role crawled in a real browser, collecting page errors,
console errors and failed requests.

- **C39-7 (S1, fixed) Bootstrap came from jsDelivr.** `base.html` and the
  maintenance page loaded Bootstrap's CSS and JS from the CDN. With that CDN
  unreachable - a school firewall, an exam venue with no route out, an outage -
  every page renders unstyled and `bootstrap` is undefined, so every modal, toast
  and dropdown is dead; the exam page's submit confirmation is a Bootstrap modal.
  Measured with the assets blocked: `bootstrap` `undefined`, buttons at the
  browser default (grey, 1px padding), `new bootstrap.Modal(...)` throws
  `ReferenceError`. Both files are now served by the app from
  `static/vendor/bootstrap/` (Bootstrap 5.3.0, 233 KB + 80 KB, licence header
  intact), and the same page reports `bootstrap` as an object, `Modal` as a
  function and zero failed requests.
- **Pages crawled clean:** the student dashboard, instructions, practice list,
  report and performance pages; the teacher dashboard, group, exam settings,
  submissions and live monitor; the admin dashboard, users, organizations, audit
  logs, activity and platform settings. No page errors and no console errors from
  the application's own code. The one remaining console error is the face
  detector failing to load, which is now caught and reported without blocking
  anything.
- **Still third-party, by choice:** Chart.js on the three dashboards and the
  MediaPipe/TensorFlow models. Charts are decoration and the models are optional
  features, both loaded after the page is usable, and a failure there no longer
  takes the page down.

Tests: `testing/test_phase41_offline_assets.py`, 4 tests - the files are vendored
and served, the teacher dashboard no longer references a Bootstrap CDN, and the
maintenance page does not either.

- **C39-8 (S3, fixed) Chart.js came from the same CDN.** The three dashboards
  that draw charts loaded Chart.js from jsDelivr; without it the chart canvas
  stays empty (the page still works, but a teacher sees blank panels). Vendored
  Chart.js 4.4.0 (`static/vendor/chartjs/chart.umd.min.js`, 205 KB, licence header
  intact) and pointed all three pages at the local copy.
- **Large exam, measured (300 candidates, 900 flags):** submissions page 1,910 KB
  and 93 ms; teacher dashboard 724 KB and 157 ms; live monitor 171 KB and 115 ms;
  group page 72 KB and 15 ms; exam settings 27 KB and 20 ms; CSV export 18.5 KB
  and 269 ms. Nothing is slow enough to break, but the submissions page renders
  every candidate with no paging - 1.9 MB on one screen, and it grows linearly.
  Logged as a decision (paginate or virtualise) rather than changed here: it is a
  UI change, not a defect.

## Cycle 39 (continued) - the exam editor and the question bank

Driven in a real browser as a teacher, not just loaded.

- **The exam editor works end to end.** Opened `/teacher/exam-editor`, typed a
  title, set the duration, filled one question with two options and the correct
  answer, pressed Create Exam: the page posted to `/teacher/api/create_exam`,
  redirected to the dashboard, and the database holds the exam (45 minutes) with
  its question and both options. No page errors, no console errors, and the
  default question card and option radios are rendered on load.
- **Per-question marks left blank is safe.** The editor sends `marks: null` for a
  question whose mark field the teacher never touched, and the question is stored
  with `marks` NULL. Evaluation, the totals and the reports all fall back to the
  exam's `default_marks` (`q.marks if q.marks is not None else exam.default_marks`
  in every scoring path), so a blank mark field does not produce a zero-mark
  question. Verified in the code, not assumed.
- **Question bank, assessments, announcements and notifications pages** load
  clean: 200, no page errors, the bank shows its empty state rather than a blank
  table when there are no bank questions yet, and notifications show the live
  violation from this cycle's monitor test.
- **Role boundary holds in the browser:** a teacher opening `/student/practice_list`
  gets the branded 403 page, not a redirect loop or a traceback.

## Cycle 40 - dependencies, secrets and the production config

- **C40-1 (S2, fixed) the session cookie ignored its own security settings.** The
  login cookie was set with `httponly=True, samesite="lax"` and no `secure` flag.
  `core/config.py` computes `COOKIE_SECURE` (default **true** in production) and
  `COOKIE_SAMESITE` and reports them in diagnostics, but the cookie never used
  them: in production the session cookie travelled over plain HTTP if any request
  did, and the configured SameSite value was ignored. Both flags now come from
  config; a test asserts the cookie carries `Secure` when the deployment says so,
  `HttpOnly` always, and that logout clears it.
- **C40-2 (S2, fixed) bcrypt silently ignored everything past 72 bytes.** Measured:
  a password of `"A"*72 + "FIRST-TAIL"` and a different `"A"*72 +
  "SECOND-TAIL-DIFFERENT"` **both verify** against the same hash, because bcrypt
  hashes only the first 72 bytes. A user who chose a long passphrase had its tail
  unchecked, and any password sharing the first 72 bytes would log in.
  Registration, the settings password change and the user-create schema now refuse
  a password longer than 72 **bytes** with a message that says why (characters are
  not bytes: 30 emoji are 120 bytes).
- **Dependency audit (pip-audit over `requirements.txt`): 11 vulnerable packages
  down to 3.** Bumped and re-verified: python-multipart 0.0.24 -> 0.0.31 (four DoS
  CVEs in multipart parsing - the app accepts CSV uploads), starlette 1.0.0 ->
  1.3.1 (Host-header validation, path validation, `request.form()` resource
  limits), urllib3 2.6.3 -> 2.8.0, anyio 4.13.0 -> 4.14.2, certifi 2026.2.25 ->
  2026.10.18, idna 3.11 -> 3.15, pyasn1 0.6.3 -> 0.6.5, pydantic-settings 2.13.1 ->
  2.14.2. The app was re-run against them: foundation, proctoring-service, error
  page, security, CSRF and auth suites green, plus a real-server smoke.
- **Remaining, with the reason:**
  - `dnspython` 2.8.0 carries two CVEs fixed in 2.9.x, which requires **Python
    3.11**; the Docker images are `python:3.10-slim`. Pinned with a comment;
    upgrading the base image clears it. `dnspython` is only reachable through
    `email-validator`'s MX check on registration, not on any authenticated path.
  - `ecdsa` and `python-jose` have no fixed release. The app signs and verifies
    **HS256 only** (`auth.py`: `ALGORITHM = "HS256"`, decode pinned to that one
    algorithm), so the asymmetric-key-confusion issue does not apply to the code
    as written; it would if anyone switched `ALGORITHM` to an RSA/ECDSA value
    without also managing keys. Worth knowing before that env var is touched.
- **Secrets: clean.** No AWS keys, private keys, GitHub/Slack tokens or hardcoded
  credentials in the working tree. A bounded scan of 400 commits of history found
  only test-fixture passwords in test files and seed scripts, and one example
  `SECRET_KEY` inside a documented quick-start command. `SECRET_KEY` is required
  (the app refuses to start without one), must be at least 32 characters, and
  known example values are rejected outright in production.
- **Production config:** CORS defaults to localhost origins with credentials (a
  deployment must set `ALLOWED_ORIGINS`; it does not default to `*`), CSRF is on
  for cookie-authenticated writes, and the maintenance and error pages are
  branded. The one gap left is token revocation, below.

### Decisions for Ansh

1. **Logout does not invalidate the token.** It clears the cookie, but the JWT
   stays valid until it expires (120 minutes by default). Anyone holding a copy
   (a shared machine, a stolen cookie, a log) keeps access for up to two hours.
   Fixing it needs a server-side denylist (jti + Redis/DB) - a real feature, not
   a one-line change. Logged, not built.
2. **Login is limited to 15 attempts/minute per IP** (slowapi). That stops a
   single-host brute force but not a distributed one, and there is no per-account
   lockout or backoff. Worth a decision if the platform faces real internet
   traffic.

## Cycle 40 (continued) - real mobile rendering

Chrome device emulation (`Emulation.setDeviceMetricsOverride`, mobile + touch), not
a resized window: 390x844 (iPhone) and 768x1024 (tablet), every page as every role,
measuring horizontal overflow, elements past the viewport, touch targets under
44px and text under 11px.

- **C40-3 (S3, fixed) the assessments page scrolled sideways on a phone.** Its
  header button row was a single non-wrapping flex line 558px wide, pushing the
  page 193px past a 390px viewport. The row wraps now; measured overflow 0px.
- **Touch targets (S3, fixed below 992px).** Buttons and links sat at 38-40px tall
  and form controls at 38px; checkboxes and radios were 16x16. Below the tablet
  breakpoint buttons, inputs and selects now have a 44px minimum height, the
  checkbox/radio boxes are 20px inside a 44px label row, standalone "Back to
  Dashboard" links get a 40px row instead of a 20px strip, and pagination links
  are 44x44. Measured after: the only things under 44px on any page at 390px are
  the brand link and the navbar toggle (40px) and one 43x44 icon button - all
  comfortably above the 24px WCAG 2.2 AA minimum, and no page overflows.
- **Every page, both sizes, all roles: no horizontal overflow**, and no text under
  11px. Verified visually too: screenshots of the assessments page and the exam
  page at 390x844 show wrapped button rows, stacked cards and readable text.
- **C40-4 (S3, fixed) error copy that told the user nothing.** The 403 page said
  "You do not have access to this" (the sentence has no object); it now says "You
  do not have access to this page". The 500 page claimed "Nothing you entered has
  been lost", which is a promise the server cannot make; it now says the page could
  not be loaded, to try again, and to check that work was saved before starting
  over.
- **C40-5 (S3, fixed) the exam page showed browser exception names to candidates.**
  With no camera the system check said "Camera not available: NotFoundError". It
  now maps the common cases to what the candidate should do: "No camera found.
  Connect one and press Retry Check.", "Camera access is blocked. Allow it in your
  browser's site settings...", "Your camera is being used by another app. Close it
  and press Retry Check.", and a plain fallback. Verified in the rendered page.

## Cycle 41 - auth hardening

Tested against a real server with CSRF tokens and real cookies, not by reading the
code.

- **C41-1 (S2, fixed) suspending an account did not end its session.** A suspended
  user's existing token kept working (200 on the student dashboard), because the
  token check only looked the user up by email and never looked at `is_suspended`
  or `is_active`. A teacher who suspends a student, or an admin who deactivates an
  account, waited up to two hours for it to take effect. The check now runs on
  every request: suspended or inactive accounts get 403 immediately. (A fresh
  login for a suspended account was already refused.)
- **C41-2 (S1, fixed) every imported student shared one known password.** Bulk
  import without a password column created each account with the literal default
  `Student@123`, and the documentation says so. Anyone who knew the scheme could
  sign in as any imported student, including one sitting an exam. Each new student
  now gets their own random password (`secrets.token_urlsafe(12)`), returned once
  in the import result as `new_credentials` and shown to the teacher in the page.
  The page no longer reloads itself when credentials are on screen, so they are
  not lost.
- **Verified working, not changed:** expired tokens are rejected (401 for API,
  redirect to login for a page); the login form is rate limited (13 attempts
  accepted, then 429 from the 14th within a minute); login issues a fresh token
  each time, so there is no session fixation to exploit; CSRF is enforced on the
  login and settings forms.
- **Remaining, logged as decisions:** logout clears the cookie but the JWT stays
  valid until it expires (needs a denylist); changing a password does not
  invalidate tokens issued before it; the rate limit is per IP, so a distributed
  attack is not slowed. Password policy is a minimum of 8 characters and a
  maximum of 72 bytes, with no complexity or breach-list check.

Tests: 2 added to `testing/test_phase40_bulk_import_csv.py` (a new student gets a
unique password; two imports never share one). Suites re-run green: bulk import
(8), teacher bulk import, auth hardening (8).

## Cycle 42 - grading correctness

Built exams with known answers and checked the arithmetic and the pass/fail line,
then edited an assessment that already had answers.

- **Grading arithmetic is right, measured:**
  - negative marking: 2 correct, 1 wrong, 1 unanswered at 1 mark each with a 0.25
    penalty scored **1.75**;
  - a wrong answer with a penalty larger than the question scores **0**, not a
    negative total (the attempt total is clamped at zero);
  - a question with no marks of its own uses the exam's `default_marks` (two such
    questions at 2 marks scored 4.0);
  - multi-select without partial credit requires an exact match: 2 of 3 correct
    scored 0 (its -0.5 was clamped at the attempt total);
  - multi-select with `partial_marking` gave **2.0** for 2 of 3 correct at 3 marks
    (2/3 x 3), the documented proportional rule;
  - pass/fail on the boundary: a score exactly equal to `passing_marks` is PASS,
    and exactly equal to `passing_percentage` is PASS;
  - rounding: 1 correct of 3 scored 1.0 at **33.33%**.
- **C42-1 (S1, fixed) editing an assessment destroyed candidates' answers.** The
  edit endpoint deleted every `StudentAnswer` row belonging to a question or an
  option the teacher removed. Measured on a real server: an attempt with three
  answers, the teacher saves the exam without question 3, the response is 200
  "success", and the attempt now has **two** answers. On an already graded attempt
  that erases the record the result was computed from, and any re-evaluation would
  grade an attempt against questions it never saw. Now: once any answer exists,
  removing a question or an option and changing the answer key are refused with a
  409 that says how many answers exist and suggests creating a new assessment;
  fixing text or marks is still allowed. Verified after the fix: same edit, 409,
  three answers still there.
- **Related, logged not changed:** re-evaluating an attempt scores it against the
  *current* questions. Editing a question's marks from 1 to 5 and re-running the
  evaluator took a stored 1.0 to 5.0. Stored results are not recomputed on their
  own, so a candidate's released score does not silently change; but any explicit
  re-evaluation (manual grading save, recompute) uses today's marks. A
  "graded against a snapshot" model is the real fix and is a design change.
- **Also logged:** an exam with `passing_marks = 0` marks a zero-scoring attempt
  PASS, which is arithmetically right and probably not what a teacher means.

Tests: `testing/test_phase43_exam_edit_with_answers.py`, 4 tests - removing an
answered question is refused, changing the answer key is refused, editing text and
marks is allowed, removing a question with no answers is allowed. Suites re-run
green: assessments (8), advanced assessments (20).

## Cycle 42 (continued) - editing a live exam while someone is sitting it

- **C42-2 (S2, fixed) a question added mid-attempt reached the candidates already
  sitting.** Measured: a candidate opened a three-question assessment, answered
  one, and the teacher then saved the exam with a fourth question. The next page
  load showed four questions, the timer state reported `total_questions: 4`, and
  the submission was graded out of 4 marks - 1.0 became 25% instead of 33%, because
  the candidate was graded out of a paper that grew after they started. Adding a
  question is now refused while any attempt exists (in progress or submitted), with
  a 409 that names the count. Verified after: same edit is refused, the candidate
  still sees three questions, and the result is 1.0 out of 3.0 (33.33%).
- **Duration edits do not move an attempt that is already running.** Shortening the
  exam from 60 to 10 minutes left the in-flight attempt with its original deadline
  (`remaining_seconds` unchanged at 3598). That is the safe behaviour - nobody's
  clock is cut mid-exam by an edit - but it does mean the assessment's stated
  duration and a live attempt's deadline can disagree. Documented, not changed.
- Together with C42-1, the rule is now: once a candidate has started, the paper is
  frozen (no questions or options added or removed, no answer-key change); text,
  marks, title, dates and duration can still be edited.

## Cycle 43 - tenancy round two

Swept every route that takes an id, as an `org_admin` of one organization against a
second organization's resources: 50 GET routes and 65 write routes, each called
with the other org's ids.

- **C43-1 (S1, fixed) four cross-organization reads and one cross-organization
  write.** Before the fix, as org A's admin:
  - `GET /api/v1/assessments/2/proctoring-policy` returned **org B's proctoring
    policy** in full;
  - `GET /api/v1/proctoring/sessions/2/events` returned **org B's candidate's
    proctoring events, including the candidate's name**;
  - `GET /api/v1/assessments/2/sections` answered for another org's assessment (an
    empty list in this data, but the endpoint never checked);
  - `POST /api/v1/evaluation/sessions/2/evaluate` **re-graded org B's attempt** and
    returned the result - a write into another tenant's grades.
  All four now check the assessment's organization and answer 403. Verified after
  the fix: the GET sweep leaves only a self-scoped endpoint that returns the
  caller's own (empty) attempts, and the write sweep has **0** unrefused calls out
  of 65.
- **Already correct, verified:** the four teacher pages for another org's exam,
  group and student redirect to the dashboard rather than rendering; the admin API
  is super-admin only; the candidate's own results endpoint filters by the caller's
  id.
- **Org switching and invites:** there is no org-switch control and no invite flow
  to test - an org_admin sees only their own organization and creates users
  directly. That is a product gap rather than a security one, and it is already
  noted in the docs.

Tests: `testing/test_phase44_tenancy_sweep.py`, 5 tests - the four leaks are
refused and the same-org call still works. Suites re-run green: proctoring service
(16), proctoring detection (5), tenant isolation, role scoping (7).

## Cycle 44 - long-run data (10,000 submissions, 100,000 flags)

Seeded one exam with 10,000 submitted attempts, 10,000 submissions, 100,000
cheat flags and 10,000 exam sessions on Postgres, then timed the fixed pages
against a real uvicorn process. One CPU core here, so every number below is a
floor, not production capacity.

| page | before | after |
| --- | --- | --- |
| CSV export | 22,513 ms | **385 ms** |
| live-status API | 12,809 ms | **2,585 ms** |
| submissions page | 1,659 ms / 61.5 MB | 2,157 ms / 61.5 MB |
| teacher dashboard | 2,735 ms / 21.8 MB | 2,898 ms / 21.8 MB |
| live monitor | 3,324 ms / 4.9 MB | 3,669 ms / 4.9 MB |
| group page | 243 ms / 1.9 MB | 244 ms / 1.9 MB |
| assessments page | 278 ms | 244 ms |

- **C44-1 (S2, fixed) CSV export was N+1 twice over.** `export_csv` counted
  `CheatFlag` per submission and lazy-loaded `User` per submission: 20,000
  statements for one click, 22.5 s. Now one grouped count, one student map, one
  joined load - 385 ms, same 0.60 MB body, same counts in the file.
- **C44-2 (S2, fixed) live-status synced its snapshot one row at a time.**
  `sync_sessions_from_core` ran a SELECT plus a flush per core session and then
  `db.refresh` per row, so every monitor poll cost 20,000+ statements. Now one
  read of the existing snapshots, one pass, one commit: 12,809 -> 2,585 ms for
  the same 10,000 candidates. The remaining 2.5 s is serialising 10,000
  candidates into a 4.12 MB JSON body.

Tests: `testing/test_phase45_scale_queries.py`, 4 tests - statement counts for
both endpoints stay flat as the cohort grows from 2 to 10 candidates (a per-row
query now fails the suite), the exported warning counts are still correct, and a
repeated live-status call does not duplicate snapshot rows. Suites re-run green:
proctoring (29), proctoring service/detection, results export, submissions,
teacher ownership (39).

Still open for Ansh, unchanged and now measured:
- The submissions page sends **61.5 MB** at 10,000 candidates because it renders
  every row and the per-question analysis together; it needs paging or
  server-side filtering. Load time is acceptable (2.2 s) but the body is not.
- The teacher dashboard sends **21.8 MB** at the same size, same cause.
- live-status sends all 10,000 candidates with no paging. It has an `event_limit`
  for events but none for candidates.

## Cycle 45 - server-side pagination on every cohort-sized list

Cycle 44 left the payloads unbounded: the pages sent every row and the browser
hid all but a few. Each list now asks the server for one page. The look is
unchanged - same cards, same table, same pager markup - only the data source
moved. `page` and `page_size` are query parameters everywhere below, the pager
links carry them, and the search filter is applied by the server.

| page | before (cycle 44) | after |
| --- | --- | --- |
| submissions | 2,157 ms / **61.52 MB** | 400 ms / **0.08 MB** |
| teacher dashboard | 2,898 ms / **21.83 MB** | 626 ms / **0.06 MB** |
| live monitor | 3,669 ms / **4.89 MB** | 320 ms / **0.03 MB** |
| group page | 244 ms / **1.93 MB** | 15 ms / **0.02 MB** |
| proctoring live-status | 2,585 ms / **4.12 MB** | 1,486 ms / **0.00 MB** (page_size=10) |
| CSV export | 385 ms / 0.60 MB | 416 ms / 0.60 MB |
| assessments | 244 ms | 155 ms |

Measured at 10,000 submissions / 100,000 flags on one core, so the latency
figures are floors.

- **C45-1 (S2, fixed) the submissions page rendered every submission as a card,
  in three tabs.** 61.5 MB of HTML at 10,000 candidates. Now one page of rows
  (default 10) per tab, with the tab badges, the header line and the four
  summary cards reading cohort totals rather than the visible page - the first
  cut showed "10 submissions" for a 41-candidate exam until that was fixed.
- **C45-2 (S2, fixed) the dashboard sent the whole student roster.** The list
  already showed five cards at a time; now the server sends five. The search box
  became a debounced server query, so it searches the cohort instead of the page
  it can see.
- **C45-3 (S2, fixed) the live monitor and the group page rendered every row**
  (4.9 MB and 1.9 MB at 10,000).
- **C45-4 (S2, fixed) live-status returned every candidate.** Now paged
  (default 100, max 500) with `total_candidates`, `total_pages` and `has_more`.
  The remote client forwards the page parameters.
- **C45-5 (S2, fixed) the dashboard roster joined members on the email string.**
  Measured directly: 1,775 ms for a 10,000-member group, 29 ms when joined on
  `group_members.student_id`. Members created from an email only (student_id
  null) still match by email. This was most of the dashboard's 4 s after
  paging.
- **C45-6 (S3) admin lists already paged** (`/admin/users`, `/admin/organizations`,
  `/admin/audit-logs`). Added a `page_size` query parameter (1-100, defaults
  kept at 20/15/25) and carried it through their pager links.

Tests: `testing/test_phase46_pagination.py`, 17 tests - one page of rows reaches
the document, `page` and `page_size` move through the cohort, a page past the
end clamps, the tab badges and summary cards show cohort totals, the dashboard
search filters on the server, an email-only member still appears after the join
change, live-status bounds its list and reports `has_more`, and the admin list
service honours `page_size`. Suites re-run green: proctoring (29), grading,
submissions, results export, teacher ownership, teacher audit (88 total).

Verified in a real browser (Chrome, 1400x900): submissions page 1 and 2, the
dashboard students card, the group member list and the live monitor table all
render the same components with a working pager.

Still open for Ansh:
- live-status is paged but still costs 1.5 s at 10,000 candidates, because every
  poll re-syncs the whole snapshot from the core session table. A delta sync
  (only rows whose status or deadline changed) would remove that.
- The dashboard still loads every submission of every exam to compute its
  statistics. Bounded by cohort size, not by the page.
- The submissions chart still carries one label per submission. Small next to
  the old HTML, but it grows with the cohort.

## Cycle 46 - interface icons are SVG, not emoji

- **C46-1 (S3, fixed) the UI used emoji characters as icons.** 350 occurrences
  of 71 distinct glyphs across 38 templates: ✅ ❌ ⚙️ 🎓 👥 📊 ✍️ 🔍 and so on.
  Whether those render at all depends on the machine - this sandbox's headless
  Chrome has no emoji font, so every screenshot showed empty boxes - and Windows,
  macOS and Android each draw them differently. A placement demo cannot show
  boxes, so every one is now an inline SVG that inherits the surrounding text
  colour and size (`core/icons.py`, `{{ icon('name') }}` in templates).
  - 104 emoji mapped to 60 icons; unknown names render nothing, so a template
    can never break on a missing icon.
  - Emoji inside `<script>` blocks (toast strings) were removed rather than
    replaced, because SVG markup inside a JS string would be shown as text.
  - Icons that had been placed inside HTML attributes (`placeholder="🔍 …"`)
    rendered as markup in the attribute; those are now plain text.
  - Verified in Chrome: dashboard, submissions, group and monitor pages render
    SVG icons with no boxes, and the search placeholders are intact.

## Cycle 47 - the load-test seeder and the score display

- **C47-1 (S3, test harness) the "1.0 / 1" and "300.0%" in the cycle-44/45
  screenshots was seed data, not a scoring bug.** The seeder created an exam with
  no questions, so `total_possible` fell back to 1 while seeded scores were 1.0
  and 3.0 - hence 300%. The seeder now builds a realistic paper (5 questions x
  2 marks = 10 marks, pass at 5) and scores within it, and the page shows
  "8.0 / 10.0" and 80.0%, which is correct.

## Cycle 48 - end-to-end candidate run in a real browser, and a result-release leak

Drove a full attempt in Chrome with fake camera and microphone
(`--use-fake-device-for-media-stream`): sign in, open the instructions, tick the
rules box, start the exam past the system-check gate, answer all five questions,
submit, and read the pages afterwards. The attempt completed, the server graded
it 10/10 against the paper, and the candidate landed back on the dashboard.

- **C48-1 (S2, fixed) an unreleased result was visible on the student dashboard.**
  With `exams.results_released = false`, `/student/my_report/{id}` correctly
  answered "Results under evaluation", but the dashboard showed the score, the
  percentage, the class average and the pass/fail charts for that attempt - and
  so did the score trajectory. A candidate could read a grade the examiner had
  not released. The dashboard now applies the same rule as the report page (exam
  released, or this candidate's own `ExamResult.is_released`), lists the attempt
  as "Under evaluation" instead of a score, and leaves the average and charts to
  released results only. The performance analytics service already filtered this
  way, so the dashboard was the odd one out.
- **C48-2 (S3, fixed) notification payloads shipped emoji** (`📅`, `🔴`) that the
  bell dropdown printed directly. They now send icon names and the page draws
  the same inline SVG as the rest of the UI. Also dropped icons from `<option>`
  elements, which browsers render as text only.

Tests: `testing/test_phase48_result_release.py`, 4 tests - the unreleased score
and percentage are absent from the dashboard, the average does not move, the
report page still says under evaluation, and releasing the exam makes the result
appear in both places.

Open for Ansh: with the attempt hidden, the dashboard reads "Exams Attempted 0"
right after submitting. Counting pending attempts as attempted (while still
hiding the score) may read better; that is a product call, not a bug.

## Cycle 49 - the live snapshot sync only reads what changed

- **C49-1 (S2, fixed) live-status re-synced every candidate on every poll.**
  After cycle 44 removed the per-row queries, the remaining 1.5 s at 10,000
  candidates was the sync itself: it loaded all 10,000 core sessions and all
  10,000 snapshot rows on each call. It now asks the database which snapshots
  are missing or out of date (one outer join with a null-safe comparison) and
  reads only those. Measured: first poll 1,539 ms (populating the snapshot),
  every later poll **20 ms**. A changed session is still picked up - one core
  session flipped to "submitted" came through as exactly one row, 166 ms.
- The first version of that comparison marked every row stale for ever, because
  a core null (question index, proctoring status) differs from the snapshot's
  own defaults. A null on the core row now means "no change", which is what the
  upsert does. Caught by measuring rather than by reading the code.

Tests: `testing/test_phase49_proctoring_delta_sync.py`, 4 tests - the first sync
creates every snapshot, a second sync touches nothing, a changed session comes
through as exactly one row, and nulls on the core row do not keep rows stale.

## Cycle 50 - the teacher dashboard asks the database for its statistics

- **C50-1 (S2, fixed) the dashboard loaded every submission of every exam** with
  the candidate attached, then reduced them in Python for six numbers and a
  top-three list: 10,000 ORM rows at the 10k seed. It now runs one grouped
  aggregate per (candidate, exam), one conditional count for passes and one
  query for the six names it shows. 626 ms -> **410 ms** at 10,000 submissions,
  payload unchanged at 0.08 MB. Numbers verified against hand-computed values:
  mean of every attempt's percentage, pass/fail on raw marks, top and bottom
  performers by name.

Tests: `testing/test_phase50_dashboard_statistics.py`, 4 tests - the average is
the mean of every attempt, pass/fail use raw marks, the named top and bottom
performers survive the rewrite, and the page issues no row-by-row submission
query.

## Cycle 51 - the per-question analysis on the submissions page

Seeded the 10k exam with a real paper this time (5 questions, 4 options each,
50,000 answers) instead of an empty exam, which is what hid this.

- **C51-1 (S2, fixed) the per-question analysis loaded a candidate per answer.**
  `answer.submission.student.name` walked three relationships for every answer:
  50,000 lazy loads for one page load. One query per question now joins the
  candidate in. Page: 1,664 ms -> **777 ms**.
- **C51-2 (S2, fixed) it also printed every candidate's name under every
  option.** 11.58 MB of HTML at this size, which is why the page looked fine in
  cycle 45: the empty exam had no questions. The count stays exact; the name
  list is a 25-name sample with "+N more" beside it. Page: 11.58 MB -> **0.17 MB**.
- **C51-3 (S3, fixed) the page was still serialising two chart series the
  template never reads** (`chart_labels`, `chart_scores`), one entry per
  submission. Removed.

Tests: `testing/test_phase46_pagination.py` gains a case that the names are
capped and the page stays bounded with a real paper.

## Cycle 52 - the proctoring review page for a heavily flagged candidate

Measured at the 10k data volume with one candidate carrying 5,000 events.

- **C52-1 (S2, fixed) the review page shipped the candidate's whole event
  history.** 5,000 events rendered every description, timestamp and review form:
  **19.48 MB** of HTML, 580 ms. It now pages at 50 events with the total in the
  badge and the same pager as the other lists: **0.21 MB**, 129 ms.
- **Already fine at this size, verified:** the teacher's student report
  (0.04 MB), the candidate's own report (0.02 MB), the candidate dashboard
  (0.03 MB), candidate performance (0.02 MB), and the admin lists - results
  0.02 MB, users 0.13 MB, organizations 0.02 MB, audit log 0.02 MB, activity
  0.02 MB. All paginated or naturally per-candidate.
- **C52-2 (S3, fixed) a few glyphs the icon sweep missed.** The emoji guard only
  covered the emoji blocks, so `ℹ️` (U+2139) and the media glyphs `⏸ ▶ ⏭ ⏰`
  stayed in templates; they now use the inline icons, and the guard covers those
  blocks too. Plain typographic characters (○, ─) are deliberately left alone:
  they render from any font.

Tests: `testing/test_phase46_pagination.py` gains two cases for the review page
(one page of events, real total in the badge, paging moves through the history).

## Cycle 53 - bulk import at volume: found, measured, not yet fixed

Imported cohorts through the real endpoint (`POST /teacher/api/group/{id}/bulk_import`)
against the 10k dataset:

| rows | wall time | per row |
| --- | --- | --- |
| 50 | 10.4 s | 209 ms |
| 200 | 41.7 s | 208 ms |

- **C53-1 (S2, open - needs a decision) a bulk import costs ~209 ms per row,
  almost all of it bcrypt.** Measured directly: one `get_password_hash` call is
  203 ms on this box (cost 12), and the whole row costs 209 ms, so the database
  work is ~6 ms of it. The scaling is linear: a 2,000-candidate cohort is about
  7 minutes inside one HTTP request and a 10,000-row file about 35 minutes, with
  no progress and a likely proxy timeout while rows are still being created.
  Each imported student gets their own generated password, which is the right
  security call (cycle 40 replaced the shared default), so the fix is not to
  stop hashing.
  Options, in the order I would try them:
  1. Hash the generated passwords in a thread pool (bcrypt releases the GIL):
     roughly the core count faster on a real server, no security change. On this
     single-core box it would show no gain, which is why I have not measured a
     win from it.
  2. Run the import as a background job with a progress endpoint and a result
     the teacher can come back to, so a large cohort does not hold a request
     open. This is the product fix; it is a feature, not a patch.
  3. Only if those are not enough: hash *generated* high-entropy passwords at a
     lower bcrypt cost than user-chosen ones. That is a security parameter
     change and belongs to Ansh, not to me.
- Not changed in code. The endpoint is correct for the sizes a teacher usually
  imports (50 rows: 10 s) and I did not want to restructure a security-relevant
  path without the decision above.

## Cycle 54 - bulk import as a background job (backend)

- **C54-1 (S2, in progress) the import path now has a job.** A file over 50 rows
  becomes a `bulk_import_jobs` row and the endpoint answers
  `{status: "queued", job_id, total_rows, poll_url}` immediately;
  `GET /teacher/api/group/{id}/bulk_import/{job_id}` reports
  `status / processed_rows / total_rows / imported / already_members / failed`
  and, once finished, the per-row errors and the generated passwords. The
  passwords are handed to the page once: the first finished read clears them.
  The background worker runs one queued job per cycle.
- A file of 50 rows or fewer still runs inside the request through the same
  service, so a class import behaves exactly as before (cycle 40's tests still
  pass unchanged).
- Verified end to end at the service level: a 60-row job processed
  60/60, imported 60, wrote 60 memberships, in 12.4 s - the per-row bcrypt cost
  is now off the request instead of inside it.
- **Still to do:** the group page's import panel has not been switched to the
  job (it still reads the old response shape for large files), and the Postgres
  migration for the new table is not written. The table is created by
  `create_all` in tests and in a fresh install.

## Cycle 55 - the bulk import job, finished end to end

- **C55-1 (S2, done) migration for `bulk_import_jobs`.** `migrations/migrate_phase14_bulk_import_jobs.py`,
  registered in `run_migrations.py` after phase 13. Additive and idempotent:
  creates the table and its indexes if missing, returns "skipped" when it is
  already there, and drops it on downgrade. Verified against a Postgres database
  that already held 10,252 users, 10,000 submissions and 115,000 flags: the
  table was created, a second run skipped, and every existing row count was
  unchanged. Works on SQLite too (the test suite runs there).
- **C55-2 (S2, done) the group page drives the job.** The import panel posts as
  before; when the answer is `queued` it shows a progress bar fed by the status
  endpoint ("Importing 60 students... 20 / 60", one third filled) and then the
  finished result: imported, already members, failed with per-row reasons, and
  the generated passwords as a scrollable list with a "Copy all" button. A file
  of 50 rows or fewer never shows the progress bar and produces exactly the
  message it produced before.
- Verified in Chrome: a 60-row import from the page showed the bar moving
  0 -> 20 -> 40 -> 60 and then the result, with 60 memberships created and the
  job row marked done; a 10-row import still completed inline with no progress
  bar and the same result text.

Tests: `testing/test_phase51_bulk_import_jobs.py`, 11 tests - the small file
stays inline with no job row and the same response shape, a bad row is reported
with its reason, a large file answers with a job and imports nothing itself, the
status endpoint reports a queued job, the worker runs it to completion, the
passwords are handed over once and not again, a broken job reports why, another
teacher cannot read the job, and the migration creates the table, keeps existing
data and is idempotent. Full suite: 67/67 modules green except
`test_postgres_staging`, which needs a Postgres on localhost:5432 and is
unrelated to this change.

## Cycle 56 - one worker per job, and interrupted imports come back

Hardening the job I added in cycle 55, before it can bite in a deployment.

- **C56-1 (S2, fixed) two workers could claim the same import.** The worker
  picked the oldest queued job with a SELECT and then ran it, so two replicas
  polling together would both import the same file (harmless for the data, since
  accounts are reused, but the teacher would see two jobs and double the work).
  The claim is now a conditional `UPDATE ... WHERE status = 'queued'`; whoever's
  update matches owns the job and the other worker's row count is zero.
- **C56-2 (S2, fixed) an import interrupted mid-run stayed "running" for ever.**
  A killed worker, a deploy or a host restart left the job in `running` with a
  progress bar that never moved and no way to retry. A job that has been running
  and untouched for 15 minutes is put back in the queue (with a note saying it
  was interrupted) and picked up again; running the file from the top is safe
  because every step is idempotent.

Tests: `testing/test_phase51_bulk_import_jobs.py` grows to 14 - a job is claimed
by one worker only, an interrupted job is queued again and then completed, and a
fresh running job is left alone.

- **C56-3 (S3, fixed) a finished import left no audit trail.** The request wrote
  "queued" and nothing recorded the outcome. The worker now writes
  `teacher.group.bulk_import.completed` with the job id and the counts, and a
  failure to write the audit row cannot fail the import.

## Cycle 57 - releasing results for a large cohort: found, measured, open

Releasing results (`POST /teacher/exam/{id}/release_results`) flips every
`ExamResult.is_released` and then sends a `result_released` notification to
every candidate, inside the request.

| results | release request |
| --- | --- |
| 300 | 0.8 s |
| 1,000 | 2.5 s |
| 10,000 | **over 75 s (client gave up; the request kept going)** |

- **C57-1 (S2, open) the release fan-out does not scale.** The flag update is
  not the problem - a direct loop over 5,000 rows with one commit takes 0.5 s.
  The cost is the per-candidate notification: 2 ms each for the first few
  hundred, but in the real request only 1,155 notifications had been created
  after 75 s, which is about 65 ms each by then. So the per-candidate cost grows
  as the notification tables fill, and a 10,000-candidate release is minutes of
  work inside one HTTP request with no progress and no way to resume.
  I did not find the exact statement responsible before this run's limit; the
  indexes the model declares (including the idempotency key) are present on this
  database, so it is not a missing index on that lookup.
  The fix I would make, and the reason it needs a run of its own: move the
  fan-out out of the request the same way the bulk import was moved - a job row
  the worker processes in chunks, so the release is instant, resumable, and the
  teacher can see it finish. A cheaper intermediate is to keep it in the request
  but send the notifications through a single batched insert.
- Not changed in code. Everything else in this cycle is green.

## Cycle 58 - result release is instant; the notifications are a job

Closing C57-1.

| results | release request before | release request now | notifications |
| --- | --- | --- | --- |
| 300 | 0.8 s | **0.12 s** (inline, no job) | 300 in 2.1 s |
| 1,000 | 2.5 s | **0.03 s** + job | 1,000 in ~25 s of worker time |
| 10,000 | **> 75 s** | **0.23 s** + job | 1,000 sent in the first 45 s, continues in the background |

- **C58-1 (S2, fixed) the release request no longer sends the notifications.**
  Above 100 candidates it flips the release flag (one UPDATE, not a row loop),
  queues a `notification_fanout_jobs` row and answers. The worker sends the
  notifications in chunks of 100, records `cursor_student_id` after each chunk
  and commits, so a killed worker resumes instead of starting the cohort again.
  A cohort of 100 or fewer still goes out inline, exactly as before.
- **C58-2 (S3, fixed) the teacher can see it.** The monitor page asks
  `/teacher/api/exam/{id}/release_status` and shows a banner: "Sending result
  notifications... 400 / 10,000" with a progress bar, then "Result notifications
  sent - 10,000 candidates told, 0 skipped". No job means no banner.
- Duplicates are impossible on a retry: every notification carries the
  `result_released:<exam>:<student>` idempotency key the notification service
  already checks, and a test re-runs a finished job from the cursor to prove the
  count does not move.
- **Still open:** throughput. Each notification costs about 45 ms in the worker
  (10,000 candidates is roughly seven minutes of background work). It no longer
  blocks anyone, but batching the render and the inserts would bring it down.
  Next thing I would do on this path.

Tests: `testing/test_phase52_result_release_fanout.py`, 9 tests - a class stays
inline with no job, a cohort answers instantly with a job and sends nothing
itself, the worker finishes it, progress is reported mid-run, a killed worker
resumes from its cursor without re-sending, a re-run duplicates nothing, another
teacher cannot read the status, and the migration is additive and idempotent.
Full suite 68/68 green except the staging module that needs its own Postgres.

## Cycle 59 - the fan-out sends in batches: 10,000 in 40 s

Closing the throughput gap left by cycle 58.

| candidates | release request | fan-out (worker) | per candidate |
| --- | --- | --- | --- |
| 300 | 0.11 s | 0.5 s | 1.7 ms |
| 1,000 | 0.03 s | 2.6 s | 2.6 ms |
| 10,000 | 0.24 s | **40 s** | 4 ms |

- **C59-1 (S2, fixed) the worker sent one notification at a time.** Each one
  looked up the recipient, their preferences and their delivery log, then
  inserted and committed: about 45 ms per candidate, so 10,000 was seven minutes
  of background work. `NotificationService.send_bulk_evaluation_events` now does
  those lookups once per chunk (recipients, preferences and existing idempotency
  keys in three queries), renders the content, inserts the notifications in one
  flush and writes the delivery logs in one commit. Same decisions as the single
  path - release check, preferences, idempotency key, in-app row and its logs -
  and a test pins that the title, message, action URL and category are identical
  to what the one-by-one path produced. 45 ms -> 4 ms per candidate.
- **C59-2 (S2, fixed) a chunk-limited pass parked the rest of the cohort.** The
  worker processes at most ten chunks per cycle, but a partial pass left the job
  in "running" and the claim only picks up "queued" jobs, so the remaining
  9,000 waited for the 15-minute stale sweep. A partial pass now hands the job
  back to the queue with its cursor, so the next cycle continues immediately.

Tests: `testing/test_phase52_result_release_fanout.py` grows to 11 - the batched
path matches the single path word for word, a candidate who opted out of result
notifications is skipped, and a partial pass is queued rather than parked.

## Cycle 60 - what is left in the fan-out: the email channel

The in-app side of the fan-out is now 4 ms per candidate. The email side is not
batched and cannot be, as written:

- **C60-1 (S2, open) every notification opens its own SMTP connection.**
  `EmailNotificationChannel.deliver` builds the message, then opens a fresh
  `smtplib.SMTP` connection, runs STARTTLS, logs in and sends - once per
  recipient, with up to 3 attempts and a 10 s timeout on each. With SMTP
  configured and email enabled for a cohort, releasing results means 10,000
  connections and 10,000 TLS handshakes: tens of minutes at best, and a slow or
  refusing mail host multiplies it by the retry count. In this environment
  `MOCK_EMAIL=true` short-circuits it, which is why the fan-out measures at 40 s
  for 10,000 - the real number depends on the mail host, not on this code.
  The fix is a `deliver_many` on the channel: one connection per chunk, one
  login, `sendmail` per recipient, with a per-message failure isolated so one
  bad address does not stop the chunk. I have not written it in this run because
  it cannot be exercised here without an SMTP server, and a mail path is not
  something to change without being able to test it properly.
- Also worth knowing for the morning report: the fan-out records one delivery
  log per channel per candidate (in_app, email, composite), so a 10,000-candidate
  release writes 30,000 log rows. That is expected, but it is the table that
  will grow fastest.

## Cycle 61 - the email side of the fan-out: one connection per chunk

Closing C60-1, with a local SMTP sink so the mail path could actually be run.

- **Harness: `testing/smtp_sink.py`.** A small SMTP server (plain, no STARTTLS)
  that counts connections and messages, records the bodies and can refuse
  specific recipients. Runs in-process for tests or as a script for
  measurements. Without it this path could not be exercised at all.
- **C61-1 (S2, fixed) every email opened its own SMTP connection.** Against the
  sink, sending result notifications one at a time cost **50.6 s and 1,000
  connections for 1,000 candidates**, and **99.4 s and 2,000 connections for
  2,000**. `EmailNotificationChannel.deliver_many` now opens one connection,
  logs in once and sends the whole batch over it: **1.1 s for 1,000** and
  **2.3 s for 2,000, one connection each** - about 44x faster, and 1/100th of
  the handshakes in the worker (which batches per chunk of 100).
  - A single bad address fails on its own: the sink refuses one recipient and
    the rest of the chunk still goes out (test).
  - If the server drops the connection it is reopened once and the message
    retried; a refused recipient is not retried.
  - STARTTLS now happens only when the server advertises it, so a plain relay
    (and the sink) works. The one-off `deliver()` path keeps its own connection
    and its retry loop for single emails.
- The bulk notification path uses `deliver_many` and records the per-recipient
  result in the delivery log, so a failed address is visible rather than silent.

Tests: `testing/test_phase53_email_batching.py`, 7 tests - one connection for a
chunk, one bad recipient isolated, an invalid address fails without opening a
connection, an empty batch sends nothing, the one-off path still opens its own
connection, the single and batched paths carry the same words, and a full
service-level batch of 12 notifications uses one connection and sends nothing on
a re-run. Full suite 69/69 green except the staging module that needs its own
Postgres.

## Cycle 62 - announcements to a cohort

The same class of problem as the result fan-out, on the announcement path.

- **C62-1 (S2, fixed) an announcement went out one candidate at a time.**
  `send_announcement` looked up each candidate, committed per candidate and sent
  each email over its own SMTP connection. Measured against the local sink:
  1,000 candidates took **48.6 s and 1,000 connections**, and announcing to the
  10,250-member group in the load data **did not finish inside a two-minute
  request** - the request the teacher is waiting on. It now dispatches in chunks
  of 100 with the recipient, preference and idempotency lookups batched, one
  flush for the notifications and one connection for the chunk's emails:
  **1.4 s and 10 connections** for the same 1,000 candidates.
  A candidate who turned announcements off is skipped, and a second delivery of
  the same announcement sends nothing (the `announcement:<id>:<candidate>`
  idempotency key does the work).

Tests: `testing/test_phase54_announcement_batching.py`, 5 tests - one connection
per chunk, an opt-out is skipped, a second delivery sends nothing, in-app only
opens no connection, and the words match the single-recipient path. Full suite
70/70 green except the staging module that needs its own Postgres.

## Cycle 63 - the announcement as a background job

Cycle 62 made the announcement loop cheap enough to finish, but it still ran
inside the teacher's POST: at 10,250 candidates the request that used to take
over two minutes now took roughly fifteen seconds of blocking, with the browser
tab frozen and no feedback. The result release already had the answer - queue a
job, answer at once, let the worker deliver - so announcements now use the same
table and the same worker.

- **C63-1 (S2, fixed) an announcement to a big cohort blocked the request.**
  `send_announcement` now counts candidates first: up to `fanout.SMALL_COHORT_LIMIT`
  (100) it delivers inline exactly as before, and above that it writes one
  `notification_fanout_jobs` row (`kind="announcement"`, `announcement_id`, the
  candidate ids in `recipient_ids`), marks the announcement `sending` and
  returns. The worker's `process_notification_fanouts` cycle drains it in chunks
  of 100 through `send_bulk_announcement`, so the batching from cycle 62 is what
  the worker uses; it keeps the `announcement:<id>:<candidate>` idempotency keys,
  so a re-run or a resume after a killed worker sends nothing twice. When the
  last chunk lands the announcement flips to `sent`.
  Measured against the local SMTP sink on the 10,250-member load group:
  **POST returned in 0.42 s** (HTTP harness) / **1.40 s** (real browser, including
  the page reload), the worker delivered **10,250 messages over 103 connections**
  in **27.5 s**, **10,250 unique recipients, 0 duplicates**, and the browser
  showed a `SENDING` badge with `1000 / 10250` climbing to `10250 / 10250`.
- **C63-2 (S3, fixed) no way to see how far a delivery had got.**
  `GET /teacher/api/announcements/{id}/delivery_status` returns status, totals,
  processed, notified, skipped and a percent, scoped to the caller's
  organization. A small announcement reports itself done from the announcement
  row, so the page's poll works for both paths. The announcements page polls it
  while a row is `sending` and shows the count under the badge.
- **C63-3 (S3, fixed) the fan-out table could not hold an announcement.**
  `notification_fanout_jobs.exam_id` was `NOT NULL`, which an announcement job
  cannot satisfy - it has no exam. The column is now nullable in the model and
  `migrations/migrate_phase16_fanout_kinds.py` drops the constraint (registered
  in `run_migrations.py`, no-op on SQLite, idempotent: it checks the current
  nullability before altering). Verified on the populated load database
  (10,252 users, 10,000 submissions, 115,000 flags): the column went from
  `NOT NULL` to nullable, an announcement row with `exam_id IS NULL` inserted,
  the existing rows and counts unchanged, and a second run added nothing.

Tests: `testing/test_phase54_announcement_batching.py`, 10 tests - the five from
cycle 62 plus a large announcement queues a job and sends nothing inside the
request, the worker delivers and reports progress, an interrupted delivery
resumes without repeating a send, a re-run sends nothing, and a 20-candidate
announcement still finishes inside the request. Full suite 70/70 green except
the staging module that needs its own Postgres.

## Decision for Ansh

Announcements now answer instantly above 100 candidates, but the progress count
in the history table only refreshes while the page is open, and there is no
"retry a failed announcement" button yet - the job row records `error_message`
and the worker's stale sweep requeues a job whose worker died, so a retry is a
matter of pressing broadcast again (the idempotency keys make that safe).

## Cycle 64 - publishing an exam to a cohort, and an exam with no window

The announcement path was fixed in cycles 62-63; the exam-publish path was the
same loop and had not been measured.

- **C64-1 (S2, fixed) publishing an assessment notified one candidate at a
  time.** `trigger_assessment_lifecycle_event` looked up the recipient, their
  preferences and their delivery log per candidate, committed per candidate and
  opened an SMTP connection per email. Measured against the local sink:
  **1,000 candidates took 48.2 s, 1,000 connections and 9,005 statements**, so
  the 10,250-candidate group would have taken roughly eight minutes inside the
  publish request. It now dispatches in chunks of 100 with the lookups batched,
  the notification rows in one flush and the emails over one connection per
  chunk, keeping the `assessment_published:<exam>:<candidate>` idempotency key:
  **1,000 candidates in 1.6 s, 10 connections, 66 statements** and **10,000
  candidates in 16.0 s, 100 connections, 606 statements**. The real HTTP publish
  of the 10,000-candidate exam returned in **16.4 s** and wrote 10,000
  notifications and 30,000 delivery logs.
- **C64-2 (S3, fixed) a group of imported candidates was resolved one query per
  member.** The group and `all_assigned` branches of `send_announcement` and
  `get_assigned_candidate_ids` looked each email-only member up separately:
  **2,007 statements and 0.79 s for a 2,000-member group**. One batched lookup
  now: **8 statements, 0.10 s**. The lookup is case-insensitive on the user's
  email, which the one-at-a-time version was not.
- **C64-3 (S2, fixed) an exam with no start or end time returned 500.** Found
  while measuring C64-1: publishing an exam whose window was never set (the
  columns are nullable, and `AssessmentUpdate` accepts nulls) completed all the
  work and then failed serializing the response - `TypeError: '<' not supported
  between 'datetime.datetime' and 'NoneType'` in `AssessmentOut.from_model`,
  and `start_time`/`end_time` were required in `AssessmentOut` besides. The
  teacher saw "Internal server error" on a publish that had gone through, and
  the same exam would break `GET /api/v1/assessments` for the whole
  organization. The effective status now treats a missing start as "already
  started" and a missing end as "still open", and the response fields are
  optional. The same unguarded `now > exam.end_time` comparisons in the student
  practice list, the student dashboard and the teacher dashboard are guarded.

Tests: `testing/test_phase55_lifecycle_fanout.py`, 9 tests - one connection per
chunk, a candidate with every channel off is skipped, a second publish sends
nothing, the words match the single path, a 300-member pending group resolves
within 10 statements, an announcement to a pending group within 30, all_assigned
covers every group, and an exam with no window serializes and lists with 200.
Full suite re-run for the modules that touch notifications, assessments and the
dashboards; all green except the staging module that needs its own Postgres.

## Decision for Ansh

Publishing to a 10,000-candidate cohort now takes ~16 s inside the request
instead of ~8 minutes. It could become a background job like the release
fan-out and announcements, which would make the request instant; that needs the
fan-out table to carry an event type and payload (another migration), so it is
not in this cycle.

## Cycle 65 - publishing is a job

Cycle 64 made the publish notification cheap (16 s for 10,000 instead of eight
minutes) but the teacher still waited on it. Releases and announcements already
answer at once and let the worker deliver, so publishing now does the same.

- **C65-1 (S2, fixed) publishing to a cohort blocked the request.** Above
  `fanout.SMALL_COHORT_LIMIT` (100) `trigger_assessment_lifecycle_event` writes
  one `notification_fanout_jobs` row of kind "lifecycle" carrying the event and
  its parameters, and returns; the worker drains it in chunks of 100 through
  `send_bulk_lifecycle_events`, keeping the
  `assessment_published:<exam>:<candidate>` idempotency keys. A class still goes
  out inside the request, exactly as before.
  Measured over HTTP on the 10,000-candidate exam against the local SMTP sink:
  **POST /api/v1/assessments/{id}/publish returned 200 in 0.29 s** (16.4 s when
  it was inline, roughly eight minutes before cycle 64), the worker delivered
  **10,000 messages over 100 connections with 0 duplicates in 27.4 s**, and
  `publish_status` climbed `1000 / 10000` ... `10000 / 10000` and finished
  `done`. 10,000 notifications and 30,000 delivery logs written, one per
  candidate.
- **C65-2 (S3, fixed) no way to see how far a publish notification had got.**
  `GET /api/v1/assessments/{id}/publish_status` returns the latest lifecycle
  job for the exam (status, totals, processed, notified, skipped, percent,
  event_type) scoped to the caller's organization, and answers `no_job` for a
  class whose notification went out with the request.
- **C65-3 (S3, fixed) the fan-out table could not describe a lifecycle job.**
  Additive migration `migrations/migrate_phase17_fanout_lifecycle.py` adds
  `event_type` and `payload`, registered in the runner, idempotent, verified on
  the populated load database (10,252 users, 10,000 submissions, 115,000 flags:
  columns added, every count unchanged, a second run added nothing). Existing
  rows keep NULL and are still read as result releases.

Tests: `testing/test_phase56_lifecycle_job.py`, 6 tests - a cohort queues a job
and sends nothing in the request, the worker delivers and reports progress, an
interrupted delivery resumes without repeating a send, a second publish sends
nothing, a class of 20 is still delivered inline, and the status endpoint
reports the job then `no_job`. `testing/test_phase55_lifecycle_fanout.py` was
updated for the new threshold (100 is inline, above it is a job). Re-ran the
notification, assessment, dashboard, route-regression, query-count, import and
fan-out modules: all green except the staging module that needs its own
Postgres.

Note for the next measurement: a leftover announcement job from the browser
test resumed in the worker during the first publish measurement and sent its
remaining 5,250 emails, which is why that run's sink showed 15,250 messages.
The lifecycle job itself was exactly once (10,000 rows, 30,000 logs); the clean
re-run above is the number to quote. Resuming a half-finished job is the
behaviour we want, but a shared sink makes a measurement noisy.

## Cycle 66 - the student pages at volume

Measured every student page against the real server on the 10k database.

- **C66-1 (S2, fixed) three student pages returned 500 when one of the
  student's exams had no window.** The dashboard compared `now < st` and
  `st <= now <= et`, the notification feed subtracted `st` and `et` from `now`,
  and the performance template called `strftime` on a null `end_time`; the
  dashboard template did the same for an active exam. One null-window exam took
  all three pages down - the same nullable columns as C64-3, which is how a
  cleared window reaches a candidate. A missing start now means "open", a
  missing end means "no deadline", and the pages say so instead of crashing.
  All seven student pages answer 200 (the take-exam page redirects, which is
  correct for an exam that is not open).
- **C66-2 (S3, open) the student pages render every exam a student has.** With
  one exam: dashboard 33.6 KB, performance 25.7 KB, practice list 16.7 KB. With
  200 exams: **dashboard 382.7 KB, performance 439.4 KB (203 rows), practice
  list 442.3 KB**, all in 0.26 s or less - about 2 KB per exam and no paging, so
  a student with 1,000 exams gets a ~2 MB document. The teacher pages were
  paginated in cycle 46; the student pages have the same shape and the same fix
  (`page`/`page_size` with the pager the teacher tables already use). Not
  changed in this cycle: the performance page builds its per-exam detail rows in
  the same loop that computes the summary, so the split needs care and a visual
  check, and I would rather land it whole than half.

Tests: `testing/test_phase57_student_null_window.py`, 4 tests - the dashboard,
the notification feed and the performance page render with a null-window exam,
and a windowed exam still sorts into upcoming and past. Full suite re-run for
the student, dashboard and notification modules: green except the staging module.

## Cycle 67 - the student pages, paged

Cycle 66 found the student pages rendering every exam. They page now, with the
summary kept separate from the rows.

- **C67-1 (S3, fixed) the performance, practice-list and dashboard pages
  rendered every exam.** The performance page built its summary and its detail
  rows in one loop over every assigned exam, so paging the rows would have made
  the counts change with the page. The computation is split: a summary pass over
  every assigned exam (tests assigned / completed / missed / pending, total score
  and total possible), then a rows pass over just the current page. The dashboard
  pages its completed list (12 per page) while every count on the page still
  covers all of it, and the practice list pages at 25.
  Measured on the load database: with 200 exams the dashboard went **382.7 KB to
  54.0 KB**, performance **439.4 KB to 74.6 KB** (26 rows including the header)
  and the practice list **442.3 KB to 70.4 KB**, all still under 0.15 s. With 10
  exams: dashboard 48.2 KB, performance 41.5 KB, practice list 37.2 KB, and no
  pager at all, because one page is the whole list.
  Checked visually in a real browser at both sizes: the 200-exam performance page
  shows `TESTS ASSIGNED 202, COMPLETED 1, MISSED 200` above a 25-row table with a
  pager, and the 10-exam page shows `10 / 0 / 10` above all 10 rows and no pager.
  The 200-exam page also shows the cycle-66 fix working: a null-window exam reads
  "No deadline" instead of taking the page down.
- The pager is one shared macro (`templates/_pager.html`) so the student tables
  match the teacher tables the cycle-46 pagination added.

Tests: `testing/test_phase58_student_pagination.py`, 4 tests - the rows page
while the summary counts all 40 exams, page two is different rows, the payload
stays under 200 KB at `page_size=100`, the practice list pages, and the dashboard
pages its completed list. Full suite 74/74 modules run, all green except the
staging module that needs its own Postgres.

## Cycle 68 - the teacher pages at volume, and the null window again

A sweep of every teacher and admin page against the real server on the 10k
database.

- **C68-1 (S1, fixed) the teacher alert feed rendered every unresolved flag.**
  `/teacher/notifications` loaded every unresolved `cheat_flag` for the teacher's
  groups and rendered them all: **163,292 KB of HTML in 8.44 s** with the 115,000
  flags in the load data - the largest payload found in this whole run. It pages
  at 25 now, with a count of the whole list: **49.7 KB in 0.08 s**, pager and
  "Page 1 of N · M alerts" under the list.
- **C68-2 (S2, fixed) the teacher dashboard and assessments page returned 500
  for an exam with no window.** `to_utc(e.start_time) <= now <= to_utc(e.end_time)`
  in the dashboard's live-exam count and its per-exam loop, the same comparison
  in `AssessmentService`'s effective status and overview counts, and `strftime`
  on a null start or end in four templates (dashboard, assessments, exam monitor,
  student profile, submissions). Same nullable columns as cycles 64 and 66, now
  on the teacher side. A helper `is_open_now` states the rule once: a missing
  start is not "not started", a missing end is not "ended".
- **C68-3 (S2, open) the teacher dashboard renders every exam it can see.** With
  202 exams it is **1,123.5 KB and 3.7 s**; the template has a pagination
  container but the route hands it every exam. This is the same shape as the
  student pages fixed in cycle 67 and needs the same split (summary over all,
  rows paged). Logged, not changed in this cycle - the fix belongs with a visual
  check of the dashboard's live-exam cards, which I did not want to rush at the
  end of a run.

Everything else in the sweep is healthy: `/admin/users` 131.8 KB with a pager,
`/admin/audit-logs` 54.1 KB with a pager, `/admin/organizations` 18.5 KB,
`/admin/activity` 20.1 KB, `/teacher/assessments` 38.5 KB, all under 0.5 s
except the dashboard. `/admin/results` is 206.9 KB with 213 rows and no pager -
small enough to leave, noted for the next sweep.

Tests: `testing/test_phase59_teacher_pages_volume.py`, 3 tests - 120 flags page
and stay under 120 KB with a pager, and the dashboard and assessments page render
with a null-window exam. Re-ran the route-regression, dashboard, exam, audit and
both student modules: green.

## Cycle 69 - the dashboard repository and the admin results table

- **C69-1 (S2, fixed) the teacher dashboard rendered every exam it could see.**
  1,123.5 KB with 212 exams, against a dead pagination placeholder in the
  template. The repository is paged now (9 cards per page) while the tiles above
  it still count every exam: **138.5 KB**, pager reading "Page 1 of 24 · 212
  exams". Checked visually in a real browser: the Live Monitoring Center shows
  both open exams (including the null-window one, reading "No deadline"), the
  tiles read 212 exams / 12,251 students / 2 active, and page two loads.
- **C69-2 (S3, fixed) the admin results table loaded every submission to count
  them.** It fetched all submissions for every assessment in the organization to
  compute per-exam counts, passes and averages, then rendered every assessment:
  206.9 KB, 213 rows, no pager. The counts are aggregated in SQL now (one grouped
  count/avg and one conditional-sum pass, both joined through the exam for the
  passing mark) and the table pages at 25: **38.6 KB in 0.03 s**.
- **C69-3 (S3, open) the teacher dashboard takes ~3.5 s at the 10k volume.** The
  payload is fixed; the time is in the queries behind the tiles and the student
  list (10k students, 10k submissions, 115k flags for this teacher). Not
  profiled yet - the next sweep should instrument it rather than guess.

Tests: `testing/test_phase59_teacher_pages_volume.py` now has 8 tests, adding the
dashboard repository paging and the admin results paging with totals over every
assessment.

## Cycle 70 - where the dashboard's 3.5 s went

Profiled rather than guessed, with a per-statement timer around the request.

- **C70-1 (S2, fixed) the dashboard issued one query per group member.** The
  request ran **10,015 statements and took 3.88 s**, of which 10,002 were
  `SELECT users.*`: `GroupMember.email` falls back to the `student` relationship
  when the email column is empty, and the dashboard built its student count by
  reading that property for every member. The load group's rows carry only a
  `student_id`, so every one of the 10,000 cost a query. The count is one SQL
  statement now (`count(distinct coalesce(student_email, users.email))` over an
  outer join): **16 statements, 0.37 s** for the same page, same numbers on the
  tiles.

Tests: `testing/test_phase59_teacher_pages_volume.py` gains a query-count test -
200 members linked by id only must keep the dashboard under 60 statements. Re-ran
the dashboard and query-count modules: green.

## Cycle 71 - query counts across the pages people open

Instrumented every page a person actually opens at the 10k volume, counting
statements as well as bytes.

| page | statements | time | payload |
|---|---|---|---|
| /teacher/dashboard | 16 | 0.36 s | 138.5 KB |
| /teacher/notifications | 6 | 0.07 s | 49.7 KB |
| /teacher/assessments | 35 | 0.34 s | 38.5 KB |
| /teacher/exam/1/submissions | 11 | 0.52 s | 172.6 KB |
| /teacher/exam/1/monitor | 5 | 0.30 s | 32.9 KB |
| /teacher/group/1 | 4 | 0.01 s | 28.9 KB |
| /teacher/student/2/profile | 9 (was 209) | 0.03 s | 448.5 KB |
| /teacher/exam/1/export/csv | 5 | 0.36 s | 612.1 KB |
| /admin/users | 3 | 0.03 s | 131.8 KB |
| /admin/results | 6 | 0.02 s | 38.6 KB |
| /admin/audit-logs | 3 | 0.02 s | 54.1 KB |
| /student/dashboard | 12 | 0.04 s | 54.0 KB |
| /student/performance | 6 | 0.02 s | 74.6 KB |
| /student/my_report/1 | 7 | 0.02 s | 47.6 KB |

- **C71-1 (S2, fixed) the student profile page queried per exam.** One question
  query and one answer query inside the loop over every exam the student is
  assigned: **209 statements for a student with 200 exams**. Both are batched
  now: **9 statements**, 0.11 s to 0.03 s.
- **C71-2 (S3, open) the student profile still renders every exam.** 448.5 KB at
  200 exams; it needs the same summary/rows split the student and teacher pages
  got in cycles 67 and 69.
- **C71-3 (S3, open) the CSV export builds the whole file in memory** before
  streaming it (612 KB for 10,000 submissions, 0.36 s). It is bounded by the
  cohort and not urgent, but it should stream row by row rather than buffer.

Tests: the query-count test for the profile page joins the teacher-pages module
(41 exams must stay under 25 statements).

## Cycle 72 - the profile table and the CSV export

- **C72-1 (S3, fixed) the student profile rendered every exam.** 448.5 KB for a
  student with 200 exams. The per-exam table pages at 15 now while the tiles
  above it still count every exam: **51.6 KB**, pager reading "Page 1 of N · 200
  exams", page two verified.
- **C72-2 (S3, fixed) the CSV export built the whole file in memory.** It wrote
  10,000 rows into a `StringIO` and sent the string. It yields row by row now,
  with the same header, the same columns and `csv_cell` still escaping a value a
  spreadsheet would run as a formula. 10,000 submissions still export in 612 KB
  and 2.5 s through the in-process client.

Tests: the teacher-pages module gains the profile paging test and a CSV test that
asserts the exact header, one line per submission, and that a name of `=1+1`
still arrives escaped. 21 tests in the module, all green.

## Cycle 73 - the one test that was red, and what it means

Running the whole suite turned up one red module, and it was a test that had
become out of date rather than a regression.

- **C73-1 (S3, test corrected) `test_default_password_is_hashed_once_per_import`
  asserted the old shared default password.** The bulk import now gives every
  new student a random password of their own (shown once to the teacher), which
  the earlier cycle made deliberately - so one hash for the batch is no longer
  possible, and the test's expectation was the old behaviour. It now asserts one
  hash per new student (30 for 30 rows) and **zero** for a re-import that creates
  nobody.
- **C73-2 (decided) keep the per-student random password and the standard bcrypt
  cost.** That is ~200 ms of hashing per imported student on this box, so a
  10,000-row import is about 33 minutes - slow but correct, and it runs as a
  background job with a progress endpoint, so nobody waits on it. Decided by
  Ansh: slow-but-correct is the right default here. Written down for later, not
  done: the bcrypt cost could be lowered for generated passwords only, or the
  password could be generated lazily at first login, if a 33-minute import ever
  becomes a problem.

- **C73-3 (S3, test corrected) one more test asserted a character the icon sweep
  removed.** `test_notifications_pagination` looked for the literal "← Back to
  Dashboard"; the arrow is an inline SVG now, so the assertion was checking the
  old markup. It checks the label instead. With that, the full suite is **74 of
  75 modules green**; the only red is `testing.test_postgres_staging`, which
  needs its own Postgres URL and has failed that way all run.

## Cycle 74 - forced endings, and the ServiceNow export states

- **C74-1 (verified, no fix needed) a candidate whose attempt is ended for them
  gets a clean answer.** There is no teacher "end this attempt" action in the
  product: the only forced endings are the candidate's own timer/violation
  auto-submit and the worker's expiry finalization. Driving the worker path
  against a live session: the next answer save returns **400 "Attempt already
  completed or expired. Answer rejected."**, the exam page already handles that
  by locking the question and stopping the retry loop (`pushAnswer`), submitting
  redirects to the dashboard, reopening the exam redirects too, and the report
  page loads. Nothing 500s, nothing silently accepts an answer after the end.
- **C74-2 (S3, feature gap) a teacher cannot end an attempt.** The monitor page
  has no terminate action and no endpoint exists for one. If a candidate's
  connection dies mid-exam, the teacher's only options are to wait for the
  deadline or let the worker expire it. Logged as a product decision rather than
  a bug.
- **C74-3 (S3, feature gap) the ServiceNow export has no UI.** Sync, history and
  retry are API-only (`/api/v1/integrations/servicenow/{sync,history,retry/{id}}`);
  no page renders a sync state, so a teacher cannot see that an export failed or
  retry it without calling the API. The states themselves are sound and are now
  tested: a provider outage answers **failed** with one failed record per result
  carrying the error (not a 500), a partial run answers **partial_success** with
  one synced and one failed record, a never-synced assessment has an empty
  history, and a retry after an outage syncs the same record (attempts 1 to 2)
  without creating a second one for the same result.

Tests: `testing/test_phase60_servicenow_states.py`, 4 tests.

## Cycle 75 - the practice flow and the live monitor, driven for real

- **C75-1 (verified) the practice flow works end to end in a browser.** A
  candidate opens `/student/practice_list` (25 practice cards on the 10k data),
  opens one, submits, and lands on the practice results page: "Practice Mode -
  Score not recorded", score / total / pass marks, the answer review, Retry
  Practice and Back to Dashboard. No page errors, no 500s in the app log.
  One wording edge worth a look: the load exam carries no questions, so the page
  reads "Would Have Passed" with 0.0 of 0.0 - a zero-mark practice exam always
  "passes". Logged as a decision, not changed.
- **C75-2 (verified) the exam monitor updates over a real websocket.** The page
  loaded in 1.1 s for a 30-candidate exam and a real browser kept it open while
  the candidates submitted. **30 submissions in 2.1 s** (about 0.17 s each, six
  at a time) all arrived: the live totals went 0 to 30, the pass count 0 to 30,
  and the table 1 row to 30, with no page errors and no console errors. The
  single-submission run earlier in the same harness showed the same (0 to 1 with
  the row reading "Mon 0 NEW UPDATE 1 Passed").

## Cycle 76 - the ServiceNow export state on the submissions page

- **C76-1 (S3, fixed) a teacher could not see or retry a failed ServiceNow
  export.** The export is API-only, so the only trace of a failure was a
  `SyncRecord` nobody could see. The submissions page now reads the sync records
  behind the assessment and shows one of four states in a panel above the exam
  header: **Not synced** ("This assessment has not been exported yet"), **Synced**
  ("N records exported"), **Partly exported** ("N of M exported, K failed") and
  **Export failed**, with the provider's own error next to it and a **Retry N
  records** button for the failed ones. The button calls the existing
  `/api/v1/integrations/servicenow/retry/{id}` once per failed record and reloads
  when they all succeed; a failure leaves the button active with the count.
  Verified in a real browser against a seeded database with all four states:
  each badge and note renders, and clicking **Retry 1 record** on the partial
  page took it to **Synced** with the button gone.

Tests: `testing/test_phase61_servicenow_panel.py`, 4 tests - the four states,
including the counts and the provider error text, and that the retry button only
appears when something failed.

## Cycle 77 - one pager on the student dashboard

- **C77-1 (S3, fixed) my own pagination left two pagers on the student
  dashboard.** The dashboard already had a client-side paginator over the
  rendered past-exam cards (five at a time, with its own Prev/Next), and cycle
  67 added a server pager under the same grid. A student saw two controls, and
  the client one silently hid seven of the twelve rows the server had sent.
  The client-side paginator is gone: the server pages at 12 with one pager, and
  the search/status filter now filters the cards on the current page. Verified:
  the dashboard, performance and practice-list pages each render exactly one
  pagination control.

Tests: two tests added to `testing/test_phase58_student_pagination.py` asserting
one pagination control per page and that the old container is gone.

## Cycle 78 - the new progress endpoints, scoped and shaped

- **C78-1 (verified) both progress endpoints stay inside the caller's
  organization.** A teacher in another organization gets 403 or 404 from
  `publish_status` and from `announcements/{id}/delivery_status`; a candidate
  gets 401/403 from the announcement one; the owner gets 200 from both.
- **C78-2 (S3, fixed) the announcement status answered two different shapes.**
  A job-backed delivery returned `job_id`, `kind`, `exam_id`, `error_message` and
  `announcement_status`; a small announcement delivered inside the request
  returned none of those, so a caller reading one field got `undefined` on half
  the paths. Both branches answer the same keys now, with `job_id: null` for the
  inline path.

Tests: `testing/test_phase62_new_endpoint_scope.py`, 5 tests.

### Full suite after cycle 78

**78 of 78 modules run, 77 green.** The only red is
`testing.test_postgres_staging`, which needs its own PostgreSQL URL and has
failed that way all run. The suite now holds 78 modules, up from 70 at the start
of the run, with the new ones covering the announcement job, the lifecycle
fan-out and its job, the student null-window and pagination fixes, the teacher
pages at volume, the ServiceNow export states and panel, and the scope of the new
progress endpoints.

## Cycle 79 - hostile page numbers

- **C79-1 (S3, fixed) `?page=0` was a 500.** `/teacher/assessments?page=0` and
  `?page=-3` (and the same on the question bank) computed `(page - 1) * limit`
  and sent it to PostgreSQL as a negative OFFSET, which it refuses:
  `InvalidRowCountInResultOffsetClause`. Anybody can type that URL. Both clamp
  the page before building the offset.
  Swept nine hostile query strings (`page=0`, `page=-3`, `page=999999`,
  `page_size=0`, `page_size=-5`, `page_size=100000`, `exams_page=0`,
  `students_page=-2`) across every paged page for all three roles: **0 problems**
  - no 500s and nothing over 2 MB.

Tests: `testing/test_phase63_hostile_paging.py`, 1 test covering the matrix.

## Cycle 80 - three kinds of job queued at once

- **C80-1 (verified) the worker drains mixed job kinds without interference.**
  With a result-release job (10,000 candidates), an assessment-lifecycle job and
  an announcement job all queued, one worker finished all three in about 30 s:
  release 10,000/10,000 notified, lifecycle 1/1, announcement 10,250/10,250, no
  job left queued or running, and the sink counted 10,001 messages over 101
  connections. The one repeated address is the same person getting two different
  notifications (a lifecycle note and a result), not a duplicate send.

## Cycle 81 - the export streamed one row per chunk

- **C81-1 (S3, fixed) the streamed export sent 10,000 tiny chunks.** Cycle 72
  made the CSV yield row by row, which fixed the memory but cost one chunk per
  row. Measured against a real server with a streaming client: **time to first
  byte 0.54 s, then 3.02 s to finish 612 KB**. Yielding 200 rows at a time:
  **0.46 s to first byte, 0.56 s in total** for the same file. It is still
  chunked (`transfer-encoding: chunked`, no `content-length`), so a big export
  does not sit in memory.

Tests: the teacher-pages module still passes (header, one line per submission,
formula escaping).

- **C79-2 (verified) bad ids and wrong types answer 4xx, not 5xx.** Fifteen JSON
  and page URLs with `999999`, `0` and `abc` in the id slot: 404, 422 or 403
  everywhere, **0 responses of 5xx**. Includes the two new progress endpoints.

## Cycle 82 - the announcement history could not be paged

- **C82-1 (S2, fixed) the fifty-first announcement was unreachable.** The
  announcements page asked the service for `page=1, page_size=50` with no page
  parameter of its own, so once a teacher had sent more than 50 announcements the
  older ones simply were not on any page. It takes `page` and `page_size` now
  (25 per page, clamped), shows the total, and pages with the shared pager.
  Verified with 30 announcements: "Page 1 of 2 - 30 announcements", and page two
  is different rows.

Tests: `testing/test_phase59_teacher_pages_volume.py` gains the announcement
paging test.

## Cycle 83 - a teacher can end an attempt

- **C83-1 (S2, feature) there was no way to end a candidate's attempt.** If a
  candidate's connection died mid-exam, the only options were to wait for the
  deadline or let the worker expire it. The monitor now lists who is taking the
  assessment right now (candidate, start time, minutes left, bounded to the first
  50 of the count) and gives each row an **End attempt** button, behind a
  confirm. `POST /teacher/exam/{id}/student/{id}/end_attempt` checks the teacher
  owns the exam (403) and the candidate is one of its candidates (404), then
  finalizes the in-progress session through the same path an auto-submit uses -
  one submission, graded as it stands, session `completed` with
  `submission_type="force_end"` - and writes an `exam.attempt.force_end` audit
  row. Ending an attempt that is not running says so instead of pretending.
- **C83-2 (S3, fixed) the candidate was not told why their answer was refused.**
  Their page already locked the question on a 400; now the server says "Your
  examiner ended this attempt." and the page shows that in a banner.

Verified on a real server with two candidates mid-exam: the teacher's end
answered in **0.07 s**, the candidate's next save got 400 with that message, their
submit redirected to the dashboard, there was **exactly one submission** (score
1.0, the one answer they had given), the session is `completed`/`force_end`, one
audit row exists, the second candidate was untouched, the teacher's report
rendered (22 KB), and the monitor showed the remaining candidate with the End
attempt control. Screenshot: `/downloads/c91-monitor-in-progress.png`.

Tests: `testing/test_phase64_force_end.py`, 7 tests - finalizes once and grades,
a second end creates nothing, the candidate is told, the report renders, another
organization's teacher gets 403 with the attempt untouched, a candidate outside
the exam gets 404, and ending nothing says so.

## Cycle 84 - the retry button lied about results

- **C84-1 (S2, fixed) retrying a failed result record marked it synced without
  sending anything.** `retry_failed_sync` handled `entity_type == "result"` by
  setting the record to `synced` and clearing the error - no provider call at
  all. A teacher pressing Retry on a failed export saw a green row for a record
  the external system had never received. It now loads the result, builds the
  same payload the sync sends, calls the provider (whichever one the record
  belongs to), and only marks it synced when the provider returns an external id;
  a provider error puts the message back on the record and leaves it failed.
  This also corrects the claim in C74-3: that test passed because of this bug, and
  it now asserts the provider was actually called and its id stored.

Tests: `testing/test_phase60_servicenow_states.py` (retry test rewritten to use a
recording provider); the phase-8, phase-33 and panel modules still pass.

## Cycle 85 - the general export: any endpoint, not just ServiceNow

- **C85-1 (S2, feature) results could only go to ServiceNow.** A new
  `custom_export` provider sends one assessment's results to any HTTPS endpoint
  the teacher configures - method, headers, bearer/basic/api-key auth, JSON or
  CSV, and a field mapping that decides exactly which fields leave the building -
  and reads records back from the same URL for an import. It reuses the
  framework ServiceNow already uses: the same `SyncRecord` rows keyed
  `{provider}_{org}_result_{id}`, the same idempotency (a second export sends
  nothing), the same retry endpoint, and the same panel states. Plain http is
  refused outside the test harness, because this URL is a teacher-supplied
  outbound request from our server.
- **C85-2 (S3) the import never guesses a candidate.** A row is matched on the
  external id when it carries one, otherwise on the candidate's email; anything
  that matches nothing is reported back as unmatched rather than applied.

Tests: `testing/test_phase65_custom_export.py`, 8 tests against a real local HTTP
server - only mapped fields go out, the mapped JSON and the CSV body, a second
export sends nothing, a dry run sends one sample row flagged
`X-ExamProctor-Dry-Run` and writes no records, a failing endpoint records the
error, the import updates matched results and reports unmatched rows, and another
organization's teacher gets 403 with nothing sent.

### Cycle 92 - Export page (item 2 UI): any endpoint, mapping, dry run, import
- **Severity:** S2 (feature request, no data risk)
- **Area:** `templates/teacher/exam_export.html` (new), `routers/teacher_r.py` (`/teacher/exam/{id}/export`, `/save`, `/test`, `/run`, `/import`)
- **Steps:** opened `/teacher/exam/1/export` in a real browser as the teacher; set endpoint `http://127.0.0.1:<recv>/results`, POST, JSON, bearer auth, extra header `X-Team: exams`, mapped candidate_email/student_name/score/total_marks/percentage/pass_fail_status/exam_id/exam_title/submission_timestamp; Save, Test (dry run), Export now, Import from endpoint.
- **Expected:** save persists the mapping; the dry run sends exactly one sample row flagged `X-ExamProctor-Dry-Run: true` and records nothing; the export sends the whole batch; import pulls a record back and updates the matching submission's score.
- **Actual:** all four work. Receiver saw 3 requests: the dry-run POST (header `['true']`, body has "Sample Candidate"), the export POST (3 rows, no dry-run header), the import GET. Sync records 1-3 `synced`; the export state badge went to `Sent`; import reported "1 record(s) read, 1 matched, 0 unmatched" and result #2's score changed 5.0 -> 9.5.
- **Notes:** outside `TESTING` the endpoint must be https; the page states that. Mapping is per-field (`<field>__map` inputs), blank means the field is not sent. ServiceNow remains a preset over the same machinery, with its own state panel and CSV formula escaping unchanged.
- **Commit:** (this commit)

### Cycle 93 - Migrations did not run on a production boot (deploy blocker)
- **Severity:** S1 (would break the live app after deploy)
- **Area:** `main.py` boot block, `migrations/run_migrations.py`
- **Steps:** read the boot path against the deploy target. The schema block was guarded by `if not IS_PRODUCTION and not os.getenv("TESTING","")`, so with `ENVIRONMENT=production` on Render neither `create_all` nor `run_upgrade` ran. Everything from phases 12-17 (proctoring sessions/events, import jobs, fan-out jobs, lifecycle kinds) would be missing on the live database and the pages that use them would 500.
- **Expected:** a deploy brings the live schema up to date by itself (the host has no shell).
- **Actual:** now `migrations.bootstrap_schema(engine)` runs in every environment; `create_all` stays development-only; each step is additive and recorded in `schema_migrations`, so a second boot is a no-op. Audited all 18 migration modules with an AST pass: no `DROP TABLE`, `DROP COLUMN`, `TRUNCATE` or `DELETE FROM` in any `upgrade()` (the drops live in `downgrade()` only).
- **Tests:** `testing/test_phase66_boot_migrations.py` (4): empty database gets every version recorded plus the base tables, a second boot changes nothing, a production boot reaches `bootstrap_schema`, and every `upgrade()` is additive.
- **Commit:** (this commit)

### Cycle 94 - Merged to main: full suite, fresh clone, live deploy
- **Severity:** S1 (release gate)
- **Area:** `main` at d7b246f, deployed to https://exam-proctor-cl7j.onrender.com
- **Full suite on the merged tree:** 82/82 modules run, 82 green. `test_postgres_staging` (18 tests) errors out unless a PostgreSQL staging database is reachable at `postgresql://postgres:postgres@localhost:5432/exam_proctor_staging`; with one running, all 18 pass. Everything else green first time.
- **Fresh-clone quick start:** cloned `main` from GitHub into an empty directory, created an empty database, ran `migrations/run_migrations.py status` (all pending) then `upgrade` (17 steps applied, 17 rows in `schema_migrations`), started uvicorn: `/health` 200, `/health/ready` 200 (database healthy, cache in-memory because Redis is absent), `/login` 200, `/teacher/exam/1/export` 303 to login (route exists), and `scripts/seed_super_admin.py --non-interactive` provisioned a super admin.
- **Live deploy:** `/health` 200, `/health/ready` 200, `/login` 200, `/teacher/exam/1/export` and `/teacher/exam/1/submissions` both 303 to `/login` - those routes only exist in the merged code, so the new build is serving.
- **Not verified live:** every authenticated page (teacher dashboard, exam page, export page, force-end control, and therefore the new tables as seen through the UI). The documented demo login does not work on the live database: `platform.admin@demo.examproctor.test` with `Demo@12345` returns "Invalid email or password." No reset or account creation was attempted on the live database. Need the seeded super admin credentials (or a demo teacher) to finish.
- **Docs drift to fix:** README step 3 still says production relies on running the migration command by hand; with the boot fix in d7b246f the app now applies pending migrations on every start, production included.

### Cycle 95 - "End attempt" answered "Candidate not found" for a candidate the monitor listed
- **Severity:** S2 (a control that looks available and does nothing)
- **Area:** `POST /teacher/exam/{id}/student/{id}/end_attempt` (`routers/teacher_r.py`)
- **Steps:** signed in as an examiner on the live deployment, opened the monitor for an exam with one in-progress attempt, clicked "End attempt" and confirmed the dialog.
- **Expected:** the attempt is finalized and graded as it stands, one submission, the monitor's counters move.
- **Actual:** 404 "Candidate not found for this assessment". The monitor lists in-progress attempts straight from `ExamSession`, but the endpoint also demanded group membership or a direct assignment. The live candidate had an in-progress session and was no longer in the exam's group, so the button did nothing. The attempt stayed in progress (In progress now 1, Submitted 0).
- **Fix:** a candidate who is actually sitting the exam can always be ended; group/assignment scope is only required when there is no in-progress session for them, and the account's role is only checked on that no-session path (a legacy account whose role is not exactly `student` could not be ended either). Exam ownership and tenant checks are unchanged, so another teacher still gets 404/403.
- **Tests:** `testing/test_phase64_force_end.py` - new `test_a_sitting_candidate_who_left_the_group_can_still_be_ended`, and the existing "outside the exam, no session" case still expects 404. 8/8 green.
- **Commit:** (this commit)

### Cycle 96 - Signed-in verification on the live deployment
- **Severity:** verification (no code change beyond cycle 95)
- **Area:** https://exam-proctor-cl7j.onrender.com as a real examiner and as the candidate
- **What was checked live, all rendering correctly:** teacher dashboard (`/teacher/dashboard`, 1 exam, cohort, repository), submissions for the exam (`/teacher/exam/3/submissions`, ServiceNow panel + "Export to ServiceNow" + CSV link), the export page (`/teacher/exam/3/export`, full form with the export-state panel reading "Not sent · 0 sent, 0 failed of 0"), the monitor (`/teacher/exam/3/monitor`, live counters and the "End attempt" control), the announcements composer, the question bank, the exam settings, and after the force-end the teacher report page (`/teacher/exam/3/student/11/report`, 0.0/1.0, answer sheet with the skipped question) and the candidate dashboard/exam route.
- **Force-end end to end on the live server:** before the click the monitor showed "In progress now 1" for QA Candidate; after it, "Attempt ended for QA Candidate", "In progress now 0", SUBMITTED 1, PASSED SO FAR 1, one row in Incoming Submissions, one submission on the submissions page, and the report rendered. No duplicate: the attempt is gone from the monitor and the exam shows exactly one submission.
- **Candidate side:** after the attempt was ended the candidate's exam route no longer serves the exam; the dashboard says "Your score will appear once the examiner releases the results."
- **Tables:** the pages above are the proof that phases 8-17 are present on the live database - integrations/sync records (export page and ServiceNow panel), proctoring sessions/events (monitor and violation feed), import jobs (question bank / bulk import page), evaluation (submissions and report), notifications/announcements (composer), and the fan-out job tables behind result release.
- **Login notes:** the newly saved vault entry "ExamProctor (live)" password was rejected by the live app ("Invalid email or password."); the earlier vault entry for the same address, "ExamProctor Super Admin (work.anshkumarrai@gmail.com)", signs in. The platform super admin cannot open `/teacher/exam/{id}/export` ("You do not have access to this page") because that page is scoped to the exam's organization; the live teacher checks used the QA examiner account.

---

## 2027-01-02 - Composite indexes on the hot filters (audit finding 2.3)

Measured on a local PostgreSQL 16 database seeded with 20,000 `cheat_flags`, 8,000
`submissions`, 20,000 `notifications`, 20,000 `audit_logs`, 5,000 `exam_sessions`,
2,000 users and 200 exams. `EXPLAIN (ANALYZE, BUFFERS)` before and after the
indexes from migration `phase_20_hot_path_indexes`.

> Caveat: this is synthetic data with a narrow spread of ids, so the absolute
> times are small. What the plans show is the access path the planner chooses, which
> is what changes with scale.

**cheat_flags live monitor**

```
-- with the composite index
   ->  Index Scan Backward using ix_cheat_flags_exam_student_ts on cheat_flags  (cost=0.29..8.31 rows=1 width=12) (actual time=0.015..0.015 rows=0 loops=1)
   Planning:
   Planning Time: 0.288 ms
   Execution Time: 0.031 ms
-- without it
   ->  Bitmap Heap Scan on cheat_flags  (cost=9.65..13.67 rows=1 width=12) (actual time=0.046..0.047 rows=0 loops=1)
   ->  Bitmap Index Scan on ix_cheat_flags_student_id  (cost=0.00..4.36 rows=10 width=0) (actual time=0.013..0.013 rows=10 loops=1)
   ->  Bitmap Index Scan on ix_cheat_flags_exam_id  (cost=0.00..5.04 rows=100 width=0) (actual time=0.021..0.021 rows=100 loops=1)
   Planning:
```

**exam_sessions worker scan**

```
-- with the composite index
   ->  Index Scan using ix_exam_sessions_status_deadline on exam_sessions  (cost=0.29..6.05 rows=1 width=4) (actual time=0.006..0.006 rows=0 loops=1)
   Planning:
   Planning Time: 0.176 ms
   Execution Time: 0.012 ms
-- without it
   ->  Seq Scan on exam_sessions  (cost=0.00..139.50 rows=1 width=4) (actual time=0.428..0.428 rows=0 loops=1)
   Planning:
   Planning Time: 0.075 ms
   Execution Time: 0.433 ms
```

**submissions dashboard**

```
-- with the composite index
   Bitmap Heap Scan on submissions  (cost=4.44..32.87 rows=20 width=12) (actual time=0.018..0.058 rows=20 loops=1)
   ->  Bitmap Index Scan on ix_submissions_exam_student  (cost=0.00..4.43 rows=20 width=0) (actual time=0.013..0.013 rows=20 loops=1)
   Planning:
   Planning Time: 0.123 ms
-- without it
   Bitmap Heap Scan on submissions  (cost=4.44..32.87 rows=20 width=12) (actual time=0.012..0.031 rows=20 loops=1)
   ->  Bitmap Index Scan on uq_submission_exam_student_attempt  (cost=0.00..4.43 rows=20 width=0) (actual time=0.007..0.007 rows=20 loops=1)
   Planning:
   Planning Time: 0.055 ms
```

**notifications unread**

```
-- with the composite index
   ->  Bitmap Heap Scan on notifications  (cost=4.34..21.81 rows=5 width=12) (actual time=0.014..0.045 rows=10 loops=1)
   ->  Bitmap Index Scan on ix_notifications_user_read_created  (cost=0.00..4.34 rows=5 width=0) (actual time=0.011..0.011 rows=10 loops=1)
   Planning:
   Planning Time: 0.248 ms
-- without it
   ->  Bitmap Heap Scan on notifications  (cost=4.36..37.15 rows=5 width=12) (actual time=0.013..0.024 rows=10 loops=1)
   ->  Bitmap Index Scan on ix_notifications_user_id  (cost=0.00..4.36 rows=10 width=0) (actual time=0.009..0.010 rows=10 loops=1)
   Planning:
   Planning Time: 0.087 ms
```

**audit_logs org page**

```
-- with the composite index
   ->  Index Scan Backward using ix_audit_logs_created_at on audit_logs  (cost=0.29..592.29 rows=20000 width=12) (actual time=0.014..0.021 rows=50 loops=1)
   Planning:
   Planning Time: 0.166 ms
   Execution Time: 0.033 ms
-- without it
   ->  Index Scan Backward using ix_audit_logs_created_at on audit_logs  (cost=0.29..592.29 rows=20000 width=12) (actual time=0.007..0.013 rows=50 loops=1)
   Planning:
   Planning Time: 0.071 ms
   Execution Time: 0.023 ms
```

Notes:
- The worker scan (`status = 'in_progress' AND overall_deadline < now()`) is a
  sequential scan without `ix_exam_sessions_status_deadline`; with it the planner
  uses the index directly.
- `audit_logs` keeps using the single-column `created_at` index for the ordering;
  the composite `(organization_id, created_at)` pays off once more than one
  organization has data, which this seed does not have.
- `cheat_flags` moves from a `student_id`-only bitmap scan (10 rows read for one
  candidate across every exam) to an index scan that reads exactly the candidate's
  rows in that exam, already ordered by `timestamp`.

### audit_logs: why the planner keeps the single-column index

`ix_audit_org_created (organization_id, created_at)` exists (migration
`phase_20_hot_path_indexes`) but on the seeded dataset the planner still walks
`ix_audit_logs_created_at` for `WHERE organization_id = ? ORDER BY created_at
DESC LIMIT 50`. That is correct behaviour, not a missing index: the seed has one
organization, so `organization_id` filters nothing and the smaller index that
already provides the ordering wins.

The composite pays off as soon as a second tenant has audit rows, because then
the filter is selective and the index supplies both the predicate and the order.
Keep it. To confirm on real data:

```sql
EXPLAIN (ANALYZE, BUFFERS)
SELECT id FROM audit_logs WHERE organization_id = <id> ORDER BY created_at DESC LIMIT 50;
```

If the plan still shows the single-column index with several organizations
present, the statistics are stale: `ANALYZE audit_logs;` and re-check.

---

## Cycle 45 - the second audit pass: contract, CSP nonce, drift check

The 2027-01-02 audit left 13 weaknesses after the first pass. This cycle takes
the first five of them, in the order the user asked for.

- **CSRF and per-user limits (test_phase77, test_phase78).** A login token is
  bound to a random `csrf_seed` cookie (double submit), and autosave, flag
  ingest and proctoring events carry per-user budgets instead of per-IP ones.
  Access tokens live 30 minutes; `POST /auth/refresh` rotates a single-use
  refresh token and a replay kills the session.
- **Assignment email as a job (test_phase79).** `POST /teacher/api/create_exam`
  enqueues an `assignment_email` fan-out job in 50-recipient chunks instead of
  holding a request thread open on SMTP.
- **ENVIRONMENT=production on the live service.** Render masks the SECRET_KEY
  value, so the app's own boot gate decided: the deploy succeeded, which proves
  the key is not one of the five known defaults and is at least 32 characters.
  Verified live afterwards: `/health` ok, `/health/ready` ready, `/docs`,
  `/redoc` and `/openapi.json` 404, `/metrics` live.
- **One API contract (test_phase80).** `require_auth` answers a JSON caller
  with 401 and keeps the 303 for a page; create answers 201 with `Location`; a
  queued bulk import answers 202 with its poll URL; legacy `/api/...` paths
  carry `Deprecation` and `Link` headers; the published schema is `/api/v1`
  only; `page_size` is capped at 200. Three older tests that asserted the old
  200 on create now assert 201.
- **CSP nonce and a local TensorFlow.js (test_phase81).** A nonce per response,
  carried by all 30 inline script blocks; `script-src` drops `'unsafe-inline'`
  for script elements; tfjs and coco-ssd are served from `/static/vendor/tfjs`.
- **Schema drift check (test_phase82).** `scripts/check_schema_drift.py`
  compares the models with a database and fails on a missing table or column.
  Run against the migrated staging Postgres it reports "Schema matches the
  models". Wiring it into `.github/workflows/ci-cd.yml` (after
  `python -m migrations.run_migrations`) still needs a GitHub token with the
  `workflow` scope, so that step is not in this push.
- **Auth except visibility (test_phase83).** The 10 swallowing broad excepts in
  `routers/auth_r.py` log at debug level; the one that re-raises was left alone.

Remaining from the audit list, with the reason: inline handler attributes are
still allowed by CSP (72 of them, each needs a listener); MediaPipe is still a
CDN import (no ES module in the npm tarball); the other routers' broad excepts
and the two large router files are untouched; super-admin MFA and self-service
password reset are not built; there is no upload storage backend because
uploads are read into memory and never written; the worker is still poll-based.


---

## Cycle 46 - the worker actually runs, and the queue is visible

Found by the senior-developer pass, not by the audit: the background worker is
a separate process and the live deployment never started one. Everything the
worker drains - assignment email, result-release fan-outs above 100 candidates,
bulk imports above the inline limit, the 24h/1h reminders, expired-session
finalisation - was queued and never processed. The features were built and did
nothing.

- **In-process worker (test_phase86, 12 tests).** `WORKER_IN_PROCESS=true` runs
  the same loop on a daemon thread inside the app, behind the same PostgreSQL
  advisory lock as the standalone worker, so two processes can never both run
  jobs. Off by default; the flag is never on inside the test suite. A failing
  cycle logs and continues instead of killing the thread.
- **The queue is observable.** `/metrics` gained `examproctor_jobs{kind,status}`
  (read from the database at scrape time, so it is right whichever process runs
  the worker) and `examproctor_worker_running`. `GET /admin/jobs` returns the
  counts plus the newest jobs with status, progress and last error, restricted
  to a super admin.
- **Live verification.** WORKER_IN_PROCESS=true was set on the Render service,
  and a real assignment email job was created and watched moving from queued to
  done with its notifications written (evidence in the deploy record).

Remaining: the worker still cannot run while a free instance is asleep, so a
job queued at 3 AM is processed when the next request wakes the service. A paid
worker service (or a cron that runs one cycle) is the durable answer and is a
money decision for the owner.

---

## Cycle 47 - the duplicate service is suspended

A second Render service, `proctor_exam` (srv-d7tetiegvqtc73clgapg,
https://proctor-exam.onrender.com), also auto-deployed this repo. Its
DATABASE_URL points at a Render Postgres that no longer accepts connections, so
every push since the first audit pass produced a "deploy failed for proctor_exam"
email - one per commit, on top of the real deploy on the live service
(exam-proctor-cl7j, srv-dbpagnnf3r2c73fjcv8g). A real failure on the live
service would have been one more email in that noise.

The duplicate is now suspended in Render (reversible: the service page has
"Resume service"; suspension keeps the config and the service is not billed).
Nothing in the repo references proctor-exam.onrender.com, and the live service is
untouched and healthy afterwards.
