"""لا إحالة على موضوع منتهٍ (مغلق / مكتمل / ملغي / مرفوض): لا زر، ورفض من السيرفر في الكامل وlite."""
from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from accounts.services import PermissionService
from subjects.models import Subject
from tests.test_followup import FollowupTests, client, set_modules
from workflow.models import Referral


class NoReferralOnFinished(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def setUp(self):
        set_modules("hr_sec", "followup,admin_comms")
        self.c, self.s = FollowupTests().new_subject()
        owner = User.objects.get(username="hr_sec")
        self.target = list(PermissionService.get_allowed_referral_targets(owner, self.s))[0]

    def attempts(self):
        before = Referral.objects.filter(subject=self.s).count()
        self.c.post(f"/workflow/referrals/create/{self.s.id}/", {"target_user_ids": [self.target.id], "purpose": "FOR_EXECUTION", "routing_mode": "TOGETHER"})
        self.c.post(f"/followup/subjects/{self.s.id}/refer/", {"target_user_id": self.target.id, "purpose": "FOR_EXECUTION"})
        return Referral.objects.filter(subject=self.s).count() - before

    def test_open_subject_still_accepts_referral(self):
        self.assertGreater(self.attempts(), 0)

    def test_finished_states_refused_everywhere_and_button_hidden(self):
        for st in ("CLOSED", "COMPLETED", "CANCELLED", "REJECTED"):
            Subject.objects.filter(id=self.s.id).update(status=st)
            owner_before = Subject.objects.get(id=self.s.id).current_owner_id
            self.assertEqual(self.attempts(), 0, st)
            self.assertEqual(Subject.objects.get(id=self.s.id).current_owner_id, owner_before, st)
            page = self.c.get(f"/subjects/{self.s.id}/", follow=True).content.decode()
            self.assertNotIn(f"/workflow/referrals/create/{self.s.id}/", page, st)
            self.assertEqual(self.c.get(f"/workflow/referrals/create/{self.s.id}/").status_code, 302, st)
