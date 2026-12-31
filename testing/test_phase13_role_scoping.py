"""
testing/test_phase13_role_scoping.py
------------------------------------
Role scoping for assessment analytics.

A teacher-level user (teacher, examiner, hr) must only read analytics and
results for assessments they own: ones they created or that belong to one of
their groups. The organization head (org_admin) reads the whole organization,
and super_admin reads everything. Cross-organization reads stay blocked.
"""
import os
os.environ["TESTING"] = "1"

import unittest

from modules.analytics.service import _can_view_exam


class FakeGroup:
    def __init__(self, teacher_id):
        self.teacher_id = teacher_id


class FakeExam:
    def __init__(self, creator_id=None, organization_id=1, group=None):
        self.creator_id = creator_id
        self.organization_id = organization_id
        self.group = group


class FakeUser:
    def __init__(self, user_id=1, role="examiner", organization_id=1):
        self.id = user_id
        self.role = role
        self.organization_id = organization_id


class TestAnalyticsRoleScoping(unittest.TestCase):
    def test_teacher_sees_an_exam_they_created(self):
        user = FakeUser(user_id=7, role="examiner")
        self.assertTrue(_can_view_exam(user, FakeExam(creator_id=7)))

    def test_teacher_sees_an_exam_in_their_own_group(self):
        user = FakeUser(user_id=7, role="teacher")
        self.assertTrue(_can_view_exam(user, FakeExam(creator_id=99, group=FakeGroup(7))))

    def test_teacher_cannot_see_another_teachers_exam_in_the_same_organization(self):
        user = FakeUser(user_id=7, role="examiner")
        exam = FakeExam(creator_id=99, group=FakeGroup(99))
        self.assertFalse(_can_view_exam(user, exam))

    def test_hr_carries_teacher_powers(self):
        user = FakeUser(user_id=7, role="hr")
        self.assertTrue(_can_view_exam(user, FakeExam(creator_id=7)))
        self.assertFalse(_can_view_exam(user, FakeExam(creator_id=99, group=FakeGroup(99))))

    def test_organization_head_sees_every_exam_in_the_organization(self):
        head = FakeUser(user_id=3, role="org_admin")
        self.assertTrue(_can_view_exam(head, FakeExam(creator_id=99, group=FakeGroup(99))))

    def test_cross_organization_reads_are_blocked(self):
        head = FakeUser(user_id=3, role="org_admin", organization_id=1)
        self.assertFalse(_can_view_exam(head, FakeExam(creator_id=99, organization_id=2)))

    def test_super_admin_sees_everything(self):
        admin = FakeUser(user_id=1, role="super_admin", organization_id=None)
        self.assertTrue(_can_view_exam(admin, FakeExam(creator_id=99, organization_id=2)))


if __name__ == "__main__":
    unittest.main()
