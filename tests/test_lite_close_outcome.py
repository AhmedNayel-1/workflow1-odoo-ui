"""نتيجة الإغلاق إجبارية (الخدمة المشتركة) وتظهر في جدول lite."""
from django.core.management import call_command
from django.core.exceptions import ValidationError
from django.test import TestCase

from tests.test_followup import FollowupTests, set_modules


class LiteCloseOutcome(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def setUp(self):
        set_modules("hr_sec", "followup")
        self.c, self.s = FollowupTests().new_subject()

    def post(self, outcome):
        return self.c.post(f"/followup/subjects/{self.s.id}/do/", {"action": "close_subject", "closure_outcome": outcome, "closure_notes": "ن"})

    def test_empty_refused_then_service_refuses_too(self):
        self.post("  ")
        self.s.refresh_from_db()
        self.assertNotEqual(self.s.status, "CLOSED")
        from subjects.services import SubjectService
        from accounts.models import User
        with self.assertRaises(ValidationError):
            SubjectService.close_subject(subject=self.s, user=User.objects.get(username="hr_sec"), closure_notes="ن", outcome=" ")

    def test_outcome_shown_in_lite_table(self):
        self.post("اكتمل التنفيذ")
        self.s.refresh_from_db()
        self.assertEqual(self.s.status, "CLOSED")
        html = self.c.get("/followup/subjects/?status=CLOSED").content.decode()
        self.assertIn("النتيجة: اكتمل التنفيذ", html)


class NoCompletedShortcut(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_completed_not_offered_and_refused(self):
        from followup.views import _status_options
        set_modules("hr_sec", "followup")
        c, s = FollowupTests().new_subject()
        self.assertNotIn("COMPLETED", [o["code"] for o in _status_options(s.current_owner, s)])
        c.post(f"/followup/subjects/{s.id}/status/", {"status": "COMPLETED"})
        s.refresh_from_db()
        self.assertNotEqual(s.status, "COMPLETED")
        self.assertNotIn(">مكتمل<", c.get(f"/followup/subjects/{s.id}/").content.decode().split('class="fd-more"')[1].split("</form>")[0] if 'class="fd-more"' in c.get(f"/followup/subjects/{s.id}/").content.decode() else "")
