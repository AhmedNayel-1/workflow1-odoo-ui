"""استئناف التعليق (قرار أحمد): الموظف صاحب الموضوع، مشرفه، أي مدير أعلى منه، أو سكرتارية أيٍّ منهم. بنفس السلوك في lite والكامل."""
from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from subjects.edit_rule import resume_rule_ok
from subjects.models import Subject, SubjectSuspension
from subjects.services import SubjectService
from tests.test_followup import client


class ResumeRule(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def setUp(self):
        self.emp = User.objects.get(username="transfers_emp")
        self.s = Subject.objects.order_by("id").first()
        Subject.objects.filter(id=self.s.id).update(current_owner=self.emp, status="IN_PROGRESS")
        self.s.refresh_from_db()
        SubjectService.suspend_subject(subject=self.s, user=self.emp, reason_details="x", required_from="جهة", required_item="مستند")
        self.s.refresh_from_db()

    def u(self, name):
        return User.objects.get(username=name)

    def pages(self, name):
        c = client(name)
        full = c.get(f"/subjects/{self.s.id}/", follow=True).content.decode()
        lite = c.get(f"/followup/subjects/{self.s.id}/").content.decode()
        return 'href="#action-resume"' in full or 'id="action-resume"' in full, 'data-lite-open="dlg-resume"' in lite

    def test_who_can_resume_matrix_and_both_apps_agree(self):
        info = {}
        for name in ("transfers_emp", "transfers_sup", "transfers_sec", "personnel_gm", "gm_sec", "hr_head", "hr_sec", "housing_emp", "penalties_sup"):
            ok = resume_rule_ok(self.u(name), self.s)
            full, lite = self.pages(name)
            info[name] = (ok, full, lite)
            self.assertEqual(full, lite, f"{name}: full={full} lite={lite}")
            self.assertEqual(ok, lite, name)
        self.assertTrue(info["transfers_emp"][0])          # الموظف
        self.assertTrue(info["transfers_sup"][0])          # مشرفه المباشر
        self.assertTrue(info["personnel_gm"][0])           # المدير الأعلى
        self.assertFalse(info["housing_emp"][0])           # موظف آخر بلا صفة
        self.assertFalse(info["penalties_sup"][0])         # مشرف جهة أخرى
        print("RESUME_MATRIX", info)

    def test_post_resume_by_manager_works_and_unrelated_refused(self):
        sus = SubjectSuspension.objects.filter(subject=self.s, is_fulfilled=False).order_by("-id").first()
        r = client("housing_emp").post(f"/subjects/{self.s.id}/", {"action": "fulfill_suspension", "suspension_id": sus.id, "fulfillment_notes": "ن"})
        self.s.refresh_from_db()
        self.assertEqual(self.s.status, "SUSPENDED")
        client("personnel_gm").post(f"/followup/subjects/{self.s.id}/do/", {"action": "fulfill_suspension", "suspension_id": sus.id, "fulfillment_notes": "ن"})
        self.s.refresh_from_db()
        self.assertEqual(self.s.status, "IN_PROGRESS")
        sus.refresh_from_db()
        self.assertEqual(sus.fulfilled_by.username, "personnel_gm")

    def test_needs_suspend_permission(self):
        from unittest import mock
        with mock.patch("accounts.services.PermissionService.user_has_permission", return_value=False):
            self.assertFalse(resume_rule_ok(self.u("personnel_gm"), self.s))
