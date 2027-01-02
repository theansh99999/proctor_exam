# ExamProctor — User guide

What each role can do, in the order a person actually does it. If something is
missing or awkward, it is listed at the end rather than hidden.

Sign in at `/login` with the email and password an administrator gave you. The
first account on a fresh install is created with `python scripts/seed_super_admin.py`;
`python scripts/seed_demo.py` builds a full demo dataset with one account per role.

---

## 1. Platform admin (`super_admin`)

The platform owner. Everything an organization admin can do, plus the platform
itself.

- **Dashboard** (`/admin/dashboard`) — platform-wide counts and recent activity.
- **Organizations** (`/admin/organizations`) — create an organization, change its
  status (an inactive organization's candidates are blocked from assessments),
  search and page through the list.
- **Users** (`/admin/users`) — create any user in any organization, change a
  role, activate or deactivate an account, reset a password, import users from a
  CSV (up to 5 MB, `.csv`, header row must include `email`).
- **Results** (`/admin/results`) — results across every organization.
- **Audit logs** (`/admin/audit-logs`) — every sensitive action with actor,
  organization, entity and IP. Entries are append-only; nothing in the product
  deletes them.

## 2. Organization admin (`org_admin`)

Runs one organization. Lands on `/admin/organizations`, which shows only their
own organization.

- Create and manage users inside their organization: teachers, candidates and
  HR/placements users.
- Cannot create organizations, cannot touch another organization, and cannot
  grant `super_admin` or `org_admin` — both are refused by the API, not just
  hidden in the UI.
- Sees results and audit logs scoped to their own organization.
- Imports cohorts from CSV (same limits as the platform import).

## 3. Teacher / examiner (`teacher`, and `hr`, which behaves as an examiner)

Runs classes and assessments.

1. **Create a group** on the dashboard, then add candidates one at a time or paste
   a CSV (`email,name,password`; a missing name is derived from the address, a
   missing password gets the standard default).
2. **Create an assessment** (`/teacher/question-bank` and the exam editor): pick
   the group, the window, the duration, and add questions — single choice,
   multiple select, true/false, short answer, descriptive or code stub. Times are
   entered in your browser's local time and stored as UTC, so what you pick is
   what candidates in your timezone see.
3. **Monitor a live exam** (`/teacher/exam/{id}/monitor`): who is in progress,
   who submitted, live proctoring events over a WebSocket.
4. **Review integrity flags** (`/teacher/exam/{id}/student/{id}/flags`): each flag
   shows what was detected and when; dismissing or upholding it is recorded with
   your name and the time.
5. **Grade and release**: descriptive answers are graded by hand; results stay
   hidden from candidates until you release them (`/teacher/exam/{id}/release_results`).
6. **Export** a CSV of an exam's results (`/teacher/exam/{id}/export/csv`).

HR/placements users use the same screens: they can build cohorts, run
assessments and see results for the classes they own.

## 4. Candidate (`student`)

- **Dashboard** (`/student/dashboard`) — the assessments assigned to you, with
  their windows.
- **Instructions page** before an exam, then the exam itself: one question at a
  time (or all at once, depending on the paper), a timer for the paper or per
  question, answers saved as you go.
- **Proctoring**: if the assessment has it enabled, the browser asks for camera
  and microphone access and records tab switches, looking away and a phone in
  frame. Flags go to the examiner for review; they never change your marks
  automatically.
- **Report** (`/student/my_report/{id}`) — your result, once the examiner
  releases it.

Self-registration on `/register` creates a candidate account only; teachers and
administrators are created by an administrator.

---

## Retakes and attempts

A candidate can sit an assessment more than once when the assessment's attempt
policy allows it. Each attempt is stored separately:

- the first attempt's result is never overwritten;
- the dashboard shows the latest attempt;
- the examiner's result pages and exports can tell attempts apart.

**Signing out** now actually ends the session: the token from that browser is
rejected immediately, not in two hours. A password reset by an administrator
signs the account out everywhere, so anyone holding an old session has to sign in
again with the new password.

## Limits worth knowing

1. **HR users cannot import users.** Import is an organization-admin action, so
   an HR user gets 403 from the import endpoint. Either an org admin imports the
   cohort, or the permission changes — that is a decision, not a bug to work
   around.
2. **There is no self-service password reset.** Only an organization admin can
   reset a password. A candidate who forgets theirs must ask their administrator.
3. **No server-side pagination on large tables yet.** The teacher dashboard and a
   few lists render the whole cohort into the page and paginate in the browser;
   that is fine for a class, not for thousands.
4. **Camera and phone detection** are implemented and tested at the logic and
   settings level, but not verified against real hardware in this environment.
5. **Email** needs SMTP credentials in the environment; without them the app runs
   and logs that it skipped the email instead of failing.
