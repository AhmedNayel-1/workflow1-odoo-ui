"""إحالة «للاطلاع»: لا إجراءات للمستلم في الكامل ولا في lite."""
from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from accounts.services import PermissionService
from tests.test_followup import FollowupTests, client
from workflow.models import ReferralRecipient


class FyiReferralReadOnly(TestCase):
    """إحالة «للاطلاع»: المستلم يرى الموضوع بلا شريط خطوة ولا زر إتمام/تأكيد استلام، في الكامل وlite."""
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_fyi_recipient_gets_no_step_actions_in_both(self):
        from tests.test_followup import set_modules
        from workflow.models import Referral
        set_modules("hr_sec", "followup,admin_comms")
        c, s = FollowupTests().new_subject()
        owner = User.objects.get(username="hr_sec")
        t = list(PermissionService.get_allowed_referral_targets(owner, s))[0]
        c.post(f"/followup/subjects/{s.id}/refer/", {"target_user_id": t.id, "purpose": "FOR_INFO", "notes": "للعلم"})
        rc = ReferralRecipient.objects.get(referral__subject=s)
        self.assertEqual(rc.referral.purpose, Referral.Purpose.FOR_INFO)
        tc = client(t.username)
        full = tc.get(f"/subjects/{s.id}/", follow=True).content.decode()
        lite = tc.get(f"/followup/subjects/{s.id}/").content.decode()
        for name, page in (("full", full), ("lite", lite)):
            self.assertNotIn(f"/referrals/{rc.id}/respond/", page, name)
            self.assertNotIn(f"/referrals/{rc.id}/reject/", page, name)
            self.assertNotIn("وصلتك إحالة على هذا الموضوع", page, name)
            self.assertNotIn("إنهاء خطوتي", page)
            self.assertNotIn("إتمام الرد", page)
            self.assertNotIn("إحالة بانتظار إجراء منك", page)

    def test_execution_referral_still_has_actions(self):
        from tests.test_followup import set_modules
        set_modules("hr_sec", "followup,admin_comms")
        c, s = FollowupTests().new_subject()
        owner = User.objects.get(username="hr_sec")
        t = list(PermissionService.get_allowed_referral_targets(owner, s))[0]
        c.post(f"/followup/subjects/{s.id}/refer/", {"target_user_id": t.id, "purpose": "FOR_EXECUTION", "notes": "x"})
        full = client(t.username).get(f"/subjects/{s.id}/", follow=True).content.decode()
        self.assertIn("إنهاء خطوتي", full)
