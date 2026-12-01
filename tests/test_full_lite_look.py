"""شاشة الموضوع في الاتصالات الإدارية بنمط «متابعة إدارية»: الوظائف الأصلية باقية + تغيير الحالة من الشريط."""
from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from subjects.models import Subject

from tests.test_followup import client, set_modules


class FullLook(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)
        for u in User.objects.all():
            set_modules(u.username, "admin_comms")

    def subj(self, status="NEW"):
        s = Subject.objects.order_by("id").first()
        Subject.objects.filter(id=s.id).update(current_owner=User.objects.get(username="hr_sec"), status=status)
        s.refresh_from_db()
        return s

    def test_screen_has_status_bar_and_action_card_and_all_forms(self):
        s = self.subj("IN_PROGRESS")
        page = client("hr_sec").get(f"/subjects/{s.id}/").content.decode()
        self.assertIn('class="fd-statusbar"', page)
        self.assertIn('class="fd-panel fd-act"', page)
        for ident in ("action-upload", "action-memo", "action-annotation", "action-task", "action-edit", "action-suspend", "action-close", "action-outgoing", "action-notice"):
            self.assertIn(f'id="{ident}"', page)
            self.assertIn(f'href="#{ident}"', page)
        self.assertNotIn("ox-statusbar", page)

    def test_status_change_from_bar(self):
        s = self.subj("IN_PROGRESS")
        r = client("hr_sec").post(f"/subjects/{s.id}/status/", {"status": "UNDER_REVIEW"})
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual(s.status, "UNDER_REVIEW")

    def test_status_change_not_allowed_target(self):
        s = self.subj("IN_PROGRESS")
        client("hr_sec").post(f"/subjects/{s.id}/status/", {"status": "CLOSED"})
        s.refresh_from_db()
        self.assertEqual(s.status, "IN_PROGRESS")

    def test_suspended_offers_no_manual_status_and_resume_link(self):
        s = self.subj("IN_PROGRESS")
        c = client("hr_sec")
        c.post(f"/subjects/{s.id}/", {"action": "suspend", "reason_details": "ينقص", "required_item": "كشف"})
        s.refresh_from_db()
        self.assertEqual(s.status, "SUSPENDED")
        page = c.get(f"/subjects/{s.id}/").content.decode()
        self.assertIn('href="#action-resume"', page)
        self.assertNotIn('name="status" value="UNDER_REVIEW"', page)
        c.post(f"/subjects/{s.id}/status/", {"status": "UNDER_REVIEW"})
        s.refresh_from_db()
        self.assertEqual(s.status, "SUSPENDED")

    def test_status_endpoint_requires_view_permission(self):
        s = self.subj("IN_PROGRESS")
        outsider = [u.username for u in User.objects.filter(is_superuser=False) if u.username != "hr_sec"]
        from accounts.services import PermissionService
        for name in outsider:
            if not PermissionService.can_view_subject(User.objects.get(username=name), s):
                r = client(name).post(f"/subjects/{s.id}/status/", {"status": "UNDER_REVIEW"})
                self.assertIn(r.status_code, (302, 403))
                s.refresh_from_db()
                self.assertEqual(s.status, "IN_PROGRESS")
                break
