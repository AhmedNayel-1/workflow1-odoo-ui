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


class CloseOutcomeMandatory(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def setUp(self):
        from tests.test_followup import set_modules
        set_modules("hr_sec", "followup,admin_comms")
        self.c, self.s = FollowupTests().new_subject()

    def close(self, url, outcome):
        self.s.refresh_from_db()
        return self.c.post(url, {"action": "close_subject", "closure_outcome": outcome, "closure_notes": "ن", "version_lock": self.s.version_lock}, follow=False)

    def test_full_refuses_empty_outcome_server_side(self):
        for o in ("", "   "):
            self.close(f"/subjects/{self.s.id}/", o)
            self.s.refresh_from_db()
            self.assertNotEqual(self.s.status, "CLOSED")
        page = self.c.get(f"/subjects/{self.s.id}/", follow=True).content.decode()
        self.assertIn('name="closure_outcome" placeholder="نتيجة الإغلاق (إجباري)" required', page)

    def test_full_close_with_outcome_then_shown_in_card_and_table(self):
        r = self.close(f"/subjects/{self.s.id}/", "نُفّذ بالكامل")
        self.s.refresh_from_db()
        self.assertEqual(self.s.status, "CLOSED", [str(m) for m in r.wsgi_request._messages])
        self.assertEqual(self.s.closure_outcome, "نُفّذ بالكامل")
        detail = self.c.get(f"/subjects/{self.s.id}/").content.decode()
        self.assertIn("نُفّذ بالكامل", detail)
        lst = self.c.get("/subjects/?status=CLOSED").content.decode()
        self.assertIn("النتيجة: نُفّذ بالكامل", lst)
        lite = self.c.get("/followup/subjects/?status=CLOSED").content.decode()
        self.assertIn("النتيجة: نُفّذ بالكامل", lite)

    def test_lite_still_requires_outcome(self):
        self.close(f"/followup/subjects/{self.s.id}/do/", "")
        self.s.refresh_from_db()
        self.assertNotEqual(self.s.status, "CLOSED")


class SpecialistStepBar(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_specialist_holder_gets_same_bar(self):
        from tests.test_followup import set_modules
        from accounts.models import User
        from subjects.models import Subject
        from workflow.models import Referral
        spec = None
        for u in User.objects.filter(is_active=True):
            if u.current_unit and "SPECIALIST" in PermissionService.get_effective_role_codes(u, sector=u.current_unit.sector):
                spec = u
                break
        self.assertIsNotNone(spec, "لا يوجد موظف مختص في البيانات")
        set_modules("hr_sec", "followup,admin_comms")
        c, s = FollowupTests().new_subject()
        owner = User.objects.get(username="hr_sec")
        targets = [t for t in PermissionService.get_allowed_referral_targets(owner, s)]
        t = next((t for t in targets if "SPECIALIST" in PermissionService.get_effective_role_codes(t, sector=s.sector)), None)
        self.assertIsNotNone(t, "لا مختص ضمن جهات الإحالة المسموحة")
        c.post(f"/followup/subjects/{s.id}/refer/", {"target_user_id": t.id, "purpose": "FOR_EXECUTION", "notes": "x"})
        rc = ReferralRecipient.objects.get(referral__subject=s)
        page = client(t.username).get(f"/subjects/{s.id}/").content.decode()
        self.assertIn("specialist-mode", page)
        for txt in ("إنهاء خطوتي", "رفض وإرجاع", 'value="receive_only"', f"/workflow/referrals/{rc.id}/respond/"):
            self.assertIn(txt, page)
        self.assertIn('id="action-specialist-return"', page)

        menu = page.split("data-specialist-action-select>")[1].split("</select>")[0]
        self.assertNotIn('value="receive"', menu)
        self.assertNotIn('value="return"', menu)
        self.assertNotIn("إرجاع للمحيل", menu)
        self.assertIn('value="suspension"', menu)
