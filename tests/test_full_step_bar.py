"""شريط الخطوة في الشاشة الكاملة: نفس إجراءات lite (استلام / إنهاء خطوتي / رفض وإرجاع)."""
from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from accounts.services import PermissionService
from tests.test_followup import client
from tests.test_followup import FollowupTests  # noqa  (يعيد استخدام new_subject)
from workflow.models import ReferralRecipient


class FullStepBar(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def setUp(self):
        helper = FollowupTests()
        c, self.s = helper.new_subject()
        owner = User.objects.get(username="hr_sec")
        self.target = list(PermissionService.get_allowed_referral_targets(owner, self.s))[0]
        r = c.post(f"/followup/subjects/{self.s.id}/refer/", {"target_user_id": self.target.id, "purpose": "FOR_EXECUTION", "notes": "x"})
        self.assertEqual(r.status_code, 302)
        self.rc = ReferralRecipient.objects.get(referral__subject=self.s)
        self.tc = client(self.target.username)

    def test_bar_shown_on_full_and_lite_for_holder_only(self):
        full = self.tc.get(f"/subjects/{self.s.id}/").content.decode()
        lite = self.tc.get(f"/followup/subjects/{self.s.id}/").content.decode()
        for page in (full, lite):
            self.assertIn("إنهاء خطوتي", page)
            self.assertIn("رفض وإرجاع", page)
            self.assertIn("receive_only", page)
        other = client("hr_sec").get(f"/subjects/{self.s.id}/").content.decode()
        self.assertNotIn("إنهاء خطوتي", other)

    def test_receive_then_complete_from_full(self):
        r = self.tc.post(f"/workflow/referrals/{self.rc.id}/respond/", {"action": "receive_only", "next": f"/subjects/{self.s.id}/"})
        self.assertEqual(r.status_code, 302)
        self.rc.refresh_from_db()
        self.assertEqual(self.rc.status, ReferralRecipient.RecipientStatus.RECEIVED)
        full = self.tc.get(f"/subjects/{self.s.id}/").content.decode()
        self.assertNotIn('value="receive_only"', full)
        self.assertIn("إنهاء خطوتي", full)
        self.tc.post(f"/workflow/referrals/{self.rc.id}/respond/", {"action": "complete", "next": "/"})
        self.rc.refresh_from_db()
        self.assertNotEqual(self.rc.status, ReferralRecipient.RecipientStatus.RECEIVED)
