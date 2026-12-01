"""اتساق الأزرار مع الصلاحيات: الزر يظهر فقط حيث يقبل السيرفر الإجراء، ويُرفض حيث لا يظهر."""
from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from subjects.models import Subject

from tests.test_followup import client, set_modules


class ButtonsMatchServer(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_seed_enables_followup_for_non_admins(self):
        from core.modules import user_module_keys
        for u in User.objects.filter(is_superuser=False, is_active=True):
            self.assertIn("followup", user_module_keys(u), u.username)

    def reset(self, owner):
        s = Subject.objects.order_by("id").first()
        s.referrals.all().delete()
        s.suspensions.all().delete() if hasattr(s, "suspensions") else None
        Subject.objects.filter(id=s.id).update(current_owner=owner, status="IN_PROGRESS", title="عنوان")
        s.refresh_from_db()
        return s

    def test_buttons_match_server(self):
        users = list(User.objects.filter(is_superuser=False, is_active=True).order_by("username"))
        hr = User.objects.get(username="hr_sec")
        mismatches = []
        for u in users:
            for owner in (u, hr):
                for dlg, payload, check in (
                    ("dlg-suspend", {"action": "suspend", "reason_details": "س", "required_item": "ك"}, lambda s: s.status == "SUSPENDED"),
                    ("dlg-edit", {"action": "update_meta", "title": "جديد", "version_lock": None}, lambda s: s.title == "جديد"),
                    ("dlg-close", {"action": "close_subject", "closure_outcome": "تم", "version_lock": None}, lambda s: s.status == "CLOSED"),
                ):
                    s = self.reset(owner)
                    c = client(u.username)
                    r = c.get(f"/followup/subjects/{s.id}/")
                    shown = r.status_code == 200 and f'id="{dlg}"' in r.content.decode()
                    data = dict(payload)
                    if "version_lock" in data:
                        data["version_lock"] = s.version_lock
                    msgs = []
                    try:
                        rr = c.post(f"/followup/subjects/{s.id}/do/", data, follow=True)
                        msgs = [str(m) for m in rr.context["messages"]] if rr.context else []
                    except Exception:
                        pass
                    s.refresh_from_db()
                    done = check(s)
                    blocked = shown and not done and any(("خطوة مفتوحة" in m or "تعذر الإغلاق" in m) for m in msgs)  # رفض نظيف برسالة سبب
                    if shown != done and r.status_code == 200 and not blocked:
                        mismatches.append((u.username, owner.username, dlg, "shown" if shown else "hidden", "done" if done else "refused"))
        self.maxDiff = None
        self.assertEqual(mismatches, [])
