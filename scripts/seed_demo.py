"""
scripts/seed_demo.py
--------------------
Build a clean, realistic demo dataset in one command.

What it creates:
- two organizations ("Northfield University", "Riverbend Institute")
- a super admin (platform), an org admin and an HR user in the first org
- two teachers, two cohorts of students with real-looking names
- a live exam with six questions of mixed types, in progress for a few candidates
- a finished exam with submissions, scores and a couple of proctoring flags
- audit entries for the setup actions, so the audit screen is not empty

Safe by design: it refuses to run against a database that already has
organizations unless `--force` is passed, and `--force` never deletes anything -
it only adds another demo tenant with a suffixed slug.

Usage:
    python scripts/seed_demo.py                     # add the demo dataset
    python scripts/seed_demo.py --force             # add it even if data exists
    python scripts/seed_demo.py --password Demo@12345   # use a fixed password

Every demo account uses the same password (printed at the end, and
`Demo@12345` by default) so a walkthrough does not need a password list.
"""
import argparse
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import auth
import models
from database import SessionLocal, engine
from time_utils import utc_now

FIRST_NAMES = ["Aarav", "Diya", "Ishaan", "Meera", "Kabir", "Ananya", "Rohan", "Sara",
               "Vivaan", "Neha", "Arjun", "Priya", "Dev", "Riya", "Karan", "Tara"]
LAST_NAMES = ["Sharma", "Patel", "Iyer", "Nair", "Reddy", "Bose", "Khan", "Mehta",
              "Gupta", "Rao", "Singh", "Das", "Joshi", "Menon"]


def _name(index: int) -> str:
    return f"{FIRST_NAMES[index % len(FIRST_NAMES)]} {LAST_NAMES[index % len(LAST_NAMES)]}"


def _slugify(value: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "-" for ch in value).strip("-")


def build(db, password: str, suffix: str = ""):
    now = utc_now()
    hashed = auth.get_password_hash(password)
    created = {"organizations": [], "users": [], "groups": [], "exams": []}

    for org_name, city in (("Northfield University", "Pune"), ("Riverbend Institute", "Kochi")):
        org = models.Organization(name=org_name + (" " + suffix if suffix else ""),
                                  slug=_slugify(org_name) + suffix)
        db.add(org)
        db.commit()
        created["organizations"].append(org)

    northfield, riverbend = created["organizations"]

    super_admin = models.User(email=f"platform.admin{suffix}@demo.examproctor.test",
                              name="Platform Admin", role="super_admin",
                              organization_id=northfield.id, password_hash=hashed)
    org_admin = models.User(email=f"org.admin{suffix}@demo.examproctor.test",
                            name="Priya Deshmukh", role="org_admin",
                            organization_id=northfield.id, password_hash=hashed)
    hr_user = models.User(email=f"hr{suffix}@demo.examproctor.test",
                          name="Rahul Verma (Placements)", role="hr",
                          organization_id=northfield.id, password_hash=hashed)
    db.add_all([super_admin, org_admin, hr_user])
    db.commit()
    created["users"] += [super_admin, org_admin, hr_user]

    teachers = []
    for index, (org, title) in enumerate(((northfield, "Dr. Kavita Menon"),
                                          (riverbend, "Prof. Suresh Iyer"))):
        teacher = models.User(email=f"teacher{index + 1}{suffix}@demo.examproctor.test",
                              name=title, role="teacher", organization_id=org.id,
                              password_hash=hashed)
        db.add(teacher)
        db.commit()
        teachers.append(teacher)
        created["users"].append(teacher)

    cohorts = []
    for index, (teacher, org, cohort_name, size) in enumerate((
            (teachers[0], northfield, "B.Tech CSE - Semester 5", 24),
            (teachers[1], riverbend, "B.Sc Data Science - Semester 3", 16))):
        group = models.Group(name=cohort_name, teacher_id=teacher.id, organization_id=org.id)
        db.add(group)
        db.commit()
        created["groups"].append(group)
        students = []
        for student_index in range(size):
            student = models.User(
                email=f"student{index + 1}.{student_index + 1}{suffix}@demo.examproctor.test",
                name=_name(index * 7 + student_index), role="student", organization_id=org.id,
                password_hash=hashed,
            )
            db.add(student)
            db.flush()
            db.add(models.GroupMember(group_id=group.id, student_email=student.email, student_id=student.id))
            students.append(student)
        db.commit()
        cohorts.append((group, students, teacher))
        created["users"] += students

    def make_exam(teacher, group, title, start_offset, end_offset, questions, duration=45):
        exam = models.Exam(title=title, group_id=group.id, creator_id=teacher.id,
                           organization_id=group.organization_id,
                           start_time=now + timedelta(minutes=start_offset),
                           end_time=now + timedelta(minutes=end_offset),
                           duration_minutes=duration, passing_marks=len(questions) * 2 * 0.4,
                           default_marks=2.0, timer_type="overall",
                           instructions="Answer every question. The timer starts when you open the paper.")
        db.add(exam)
        db.flush()
        built = []
        for text, options in questions:
            question = models.Question(exam_id=exam.id, text=text, marks=2.0)
            db.add(question)
            db.flush()
            for option_text, is_correct in options:
                db.add(models.Option(question_id=question.id, text=option_text, is_correct=is_correct))
            built.append(question)
        db.commit()
        created["exams"].append(exam)
        return exam, built

    live_exam, live_questions = make_exam(
        teachers[0], cohorts[0][0], "Data Structures - Mid Semester", -10, 50,
        [("Which data structure gives O(1) average lookup by key?",
          [("Hash map", True), ("Linked list", False), ("Binary search tree", False), ("Stack", False)]),
         ("What is the worst-case time complexity of quicksort?",
          [("O(n log n)", False), ("O(n^2)", True), ("O(n)", False), ("O(log n)", False)]),
         ("Which traversal of a binary search tree yields sorted output?",
          [("Pre-order", False), ("In-order", True), ("Post-order", False), ("Level-order", False)]),
         ("A stack follows which discipline?",
          [("FIFO", False), ("LIFO", True), ("Priority", False), ("Random", False)]),
         ("Which of these is a self-balancing tree?",
          [("AVL tree", True), ("Binary heap", False), ("Trie", False), ("Graph", False)]),
         ("What does a hash collision require?",
          [("A larger key", False), ("A resolution strategy", True), ("A second index", False), ("Nothing", False)])],
    )

    finished_exam, finished_questions = make_exam(
        teachers[0], cohorts[0][0], "Algorithms - Unit Test 1", -240, -120,
        [("Which sorting algorithm is stable by default?",
          [("Merge sort", True), ("Quicksort", False), ("Heap sort", False), ("Selection sort", False)]),
         ("Dijkstra's algorithm fails with which input?",
          [("Negative weights", True), ("Positive weights", False), ("Cycles", False), ("Self loops", False)]),
         ("Big-O of binary search on a sorted array?",
          [("O(log n)", True), ("O(n)", False), ("O(n log n)", False), ("O(1)", False)]),
         ("Which structure backs a breadth-first search?",
          [("Queue", True), ("Stack", False), ("Heap", False), ("Set", False)])],
    )

    # Live attempts: a few candidates are part-way through the live exam.
    for offset, student in enumerate(cohorts[0][1][:6]):
        db.add(models.ExamSession(
            exam_id=live_exam.id, student_id=student.id, attempt_number=1, status="in_progress",
            started_at=now - timedelta(minutes=5 + offset),
            overall_deadline=now + timedelta(minutes=40 - offset),
        ))
    db.commit()

    # Finished attempts: 20 submissions with a spread of scores, and two flags.
    for index, student in enumerate(cohorts[0][1]):
        if index >= 20:
            break
        score = round(min(8.0, 2.0 * (index % 5)), 1)
        submission = models.Submission(exam_id=finished_exam.id, student_id=student.id, score=score,
                                       submitted_at=now - timedelta(minutes=150 - index))
        db.add(submission)
        db.flush()
        session = models.ExamSession(
            exam_id=finished_exam.id, student_id=student.id, attempt_number=1, status="submitted",
            started_at=now - timedelta(minutes=240), overall_deadline=now - timedelta(minutes=120),
            submitted_at=now - timedelta(minutes=150 - index), score=score,
        )
        db.add(session)
        db.flush()
        for question_index, question in enumerate(finished_questions):
            correct = question_index < int(score // 2)
            option = db.query(models.Option).filter_by(question_id=question.id, is_correct=correct).first()
            if option:
                db.add(models.StudentAnswer(submission_id=submission.id, exam_session_id=session.id,
                                            question_id=question.id, selected_option_id=option.id))
        if index in (2, 7):
            db.add(models.CheatFlag(exam_id=finished_exam.id, student_id=student.id,
                                    description="Switched away from the exam tab" if index == 2
                                    else "Phone visible in the camera frame",
                                    severity="medium" if index == 2 else "high",
                                    timestamp=now - timedelta(minutes=200 - index)))
    db.commit()
    finished_exam.results_released = True
    db.commit()

    # A few audit entries so the governance screen is not empty on a fresh demo.
    try:
        from modules.admin.service import AdminService
        AdminService.log_audit(db=db, action="demo.seed", entity_type="platform",
                               entity_id=str(northfield.id), actor_id=super_admin.id,
                               org_id=northfield.id, metadata={"exams": 2, "students": 40})
    except Exception:
        db.rollback()

    return created, teachers, cohorts, live_exam, finished_exam


def main():
    parser = argparse.ArgumentParser(description="Seed a realistic demo dataset for ExamProctor.")
    parser.add_argument("--password", default="Demo@12345", help="Password for every demo account.")
    parser.add_argument("--force", action="store_true", help="Add the dataset even if data already exists.")
    args = parser.parse_args()

    models.Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        existing = db.query(models.Organization).count()
        if existing and not args.force:
            print(f"[ABORT] This database already has {existing} organization(s).")
            print("        Re-run with --force to add a second demo tenant (nothing is deleted).")
            return 1

        suffix = "" if not existing else "-2"
        created, teachers, cohorts, live_exam, finished_exam = build(db, args.password, suffix)
        print("\nDemo dataset ready.\n")
        print(f"  organizations : {', '.join(o.name for o in created['organizations'])}")
        print(f"  users         : {len(created['users'])}")
        print(f"  cohorts       : {', '.join(g.name for g in created['groups'])}")
        print(f"  live exam     : {live_exam.title}")
        print(f"  finished exam : {finished_exam.title} (results released)")
        print("\n  Sign in with any of these, password: " + args.password)
        print(f"    platform admin : platform.admin{suffix}@demo.examproctor.test")
        print(f"    org admin      : org.admin{suffix}@demo.examproctor.test")
        print(f"    HR / placements: hr{suffix}@demo.examproctor.test")
        for index, teacher in enumerate(teachers, 1):
            print(f"    teacher {index}       : {teacher.email}")
        print(f"    candidates     : student1.1{suffix}@demo.examproctor.test ... (one per student)")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
