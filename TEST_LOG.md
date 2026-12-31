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

1. Background worker for email, ServiceNow sync and auto-finalization.
2. Server-side pagination for submissions, users and results tables.
3. Composite indexes for the hot paths.
4. Auth lookup caching in Redis.
5. Trusted-proxy configuration for uvicorn/gunicorn (needed for the rate-limit
   fix to be effective in production).
6. Alembic instead of the hand-rolled migration runner.
7. Pool sizing per worker / pgbouncer if worker count grows.
