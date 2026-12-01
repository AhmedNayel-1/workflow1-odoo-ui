"""قاعدة أحمد: تعديل بيانات الموضوع للمنشئ (أو مفوَّضه) فقط، بنفس السلوك في lite والشاشة الكاملة."""
from datetime import timedelta
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from accounts.models import Delegation, User
from subjects.edit_rule import creator_only_edit_ok
from subjects.models import Subject
from tests.test_followup import client


class CreatorEditRule(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def setUp(self):
        self.s = Subject.objects.order_by("id").first()
        self.creator = User.objects.get(username="hr_sec")
        self.other = User.objects.get(username="personnel_gm")
        Subject.objects.filter(id=self.s.id).update(created_by=self.creator, current_owner=self.other, status="IN_PROGRESS", title="عنوان")
        self.s.refresh_from_db()

    def pages(self, user):
        c = client(user.username)
        lite = c.get(f"/followup/subjects/{self.s.id}/").content.decode()
        full = c.get(f"/subjects/{self.s.id}/").content.decode()
        return "dlg-edit" in lite, 'id="action-edit"' in full

    def test_non_creator_has_no_edit_in_both(self):
        self.assertFalse(creator_only_edit_ok(self.other, self.s))
        self.assertEqual(self.pages(self.other), (False, False))

    def test_non_creator_post_refused(self):
        r = client(self.other.username).post(f"/subjects/{self.s.id}/", {"action": "update_meta", "title": "اختراق", "version_lock": self.s.version_lock if hasattr(self.s, "version_lock") else 0})
        self.s.refresh_from_db()
        self.assertEqual(self.s.title, "عنوان")

    def test_lite_and_full_agree_for_creator(self):
        lite, full = self.pages(self.creator)
        self.assertEqual((lite, full), (True, True))

    def test_creator_edit_post_works_without_role_permission(self):
        from accounts.models import UserRoleAssignment
        UserRoleAssignment.objects.filter(user=self.creator).update(is_active=False)
        self.assertTrue(creator_only_edit_ok(self.creator, self.s))
        self.assertEqual(self.pages(self.creator), (True, True))

    def test_delegate_of_creator_allowed(self):
        now = timezone.now()
        Delegation.objects.create(delegator=self.creator, delegate=self.other, delegation_type="ACTING",
                                  allowed_actions=["SUBJECT_EDIT"], valid_from=now - timedelta(days=1), valid_to=now + timedelta(days=1))
        self.assertTrue(creator_only_edit_ok(self.other, self.s))
        Delegation.objects.all().update(is_active=False)
        self.assertFalse(creator_only_edit_ok(self.other, self.s))

    def test_admin_unchanged(self):
        adm = User.objects.filter(is_superuser=True).first()
        self.assertTrue(creator_only_edit_ok(adm, self.s))


class ReopenRule(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_reopen_rule(self):
        from subjects.edit_rule import reopen_rule_ok
        s = Subject.objects.order_by("id").first()
        a, b, c = (User.objects.get(username=n) for n in ("hr_sec", "personnel_gm", "gm_sec"))
        Subject.objects.filter(id=s.id).update(created_by=a, closed_by=b, status="CLOSED")
        s.refresh_from_db()
        self.assertTrue(reopen_rule_ok(a, s))
        self.assertTrue(reopen_rule_ok(b, s))
        self.assertFalse(reopen_rule_ok(c, s))
        self.assertTrue(reopen_rule_ok(User.objects.filter(is_superuser=True).first(), s))

    def test_pages_hide_reopen_for_others(self):
        s = Subject.objects.order_by("id").first()
        a, b, c = (User.objects.get(username=n) for n in ("hr_sec", "personnel_gm", "gm_sec"))
        Subject.objects.filter(id=s.id).update(created_by=a, closed_by=b, status="CLOSED")
        cl = client("gm_sec")
        lite = cl.get(f"/followup/subjects/{s.id}/").content.decode()
        full = cl.get(f"/subjects/{s.id}/").content.decode()
        self.assertNotIn("dlg-reopen", lite)
        self.assertNotIn("يمكن إعادة فتحه", lite)
        self.assertNotIn('id="action-reopen"', full)


class CreatorPostEdit(CreatorEditRule):
    def test_creator_not_holder_can_post_edit_via_lite_and_full(self):
        for n, url in enumerate((f"/followup/subjects/{self.s.id}/do/", f"/subjects/{self.s.id}/")):
            self.s.refresh_from_db()
            t = f"عنوان معدل {n}"
            client(self.creator.username).post(url, {"action": "update_meta", "title": t, "version_lock": getattr(self.s, "version_lock", 0)})
            self.s.refresh_from_db()
            self.assertEqual(self.s.title, t, url)


class EditLogsInLite(CreatorEditRule):
    def test_edit_shows_in_lite_timeline_and_full_log(self):
        from audit.models import ActivityLog
        c = client(self.creator.username)
        c.post(f"/followup/subjects/{self.s.id}/do/", {"action": "update_meta", "title": "عنوان جديد للسجل", "version_lock": self.s.version_lock})
        self.assertTrue(ActivityLog.objects.filter(subject=self.s, action_type="SUBJECT_UPDATED").exists())
        lite = c.get(f"/followup/subjects/{self.s.id}/").content.decode()
        self.assertIn("تعديل بيانات الموضوع", lite)
        self.assertIn("عنوان جديد للسجل", lite)
        self.assertEqual(sum(1 for e in c.get(f"/followup/subjects/{self.s.id}/").context["events"] if e["what"] == "تعديل بيانات الموضوع"), 1)


class DelegationAndDiff(CreatorEditRule):
    def _delegate(self):
        from datetime import timedelta
        from django.utils import timezone
        now = timezone.now()
        Delegation.objects.create(delegator=self.creator, delegate=self.other, delegation_type="ACTING",
                                  allowed_actions=["SUBJECT_EDIT"], valid_from=now - timedelta(days=1), valid_to=now + timedelta(days=1))

    def test_delegate_sees_button_and_can_post_in_both(self):
        self._delegate()
        c = client(self.other.username)
        lite = c.get(f"/followup/subjects/{self.s.id}/").content.decode()
        full = c.get(f"/subjects/{self.s.id}/").content.decode()
        self.assertIn("dlg-edit", lite)
        self.assertIn('id="action-edit"', full)
        self.s.refresh_from_db()
        c.post(f"/subjects/{self.s.id}/", {"action": "update_meta", "title": "بتفويض", "version_lock": self.s.version_lock})
        self.s.refresh_from_db()
        self.assertEqual(self.s.title, "بتفويض")

    def test_full_log_shows_diff(self):
        c = client(self.creator.username)
        c.post(f"/subjects/{self.s.id}/", {"action": "update_meta", "title": "عنوان بعد", "version_lock": self.s.version_lock})
        full = c.get(f"/subjects/{self.s.id}/").content.decode()
        self.assertIn("العنوان: عنوان ← عنوان بعد", full)
