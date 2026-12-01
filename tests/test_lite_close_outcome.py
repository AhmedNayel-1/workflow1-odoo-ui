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
