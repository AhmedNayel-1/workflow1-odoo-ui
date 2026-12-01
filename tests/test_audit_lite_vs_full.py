"""مراجعة: كل إجراء في lite يجب أن يوجد في الشاشة الكاملة بنفس القاعدة."""
from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from subjects.models import Subject
from tests.test_followup import client

PAIRS = [("can_close", "can_close"), ("can_edit", "can_edit"), ("can_suspend", "can_suspend"),
         ("can_resume", None), ("can_reopen", "can_reopen"), ("can_refer", "can_refer"), ("can_upload", "can_upload_document")]


class Audit(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def run_state(self, status, owner_name, creator_name="hr_sec", closed_by=None):
        s = Subject.objects.order_by("id").first()
        s.referrals.all().delete()
        owner = User.objects.get(username=owner_name)
        Subject.objects.filter(id=s.id).update(current_owner=owner, status=status, created_by=User.objects.get(username=creator_name),
                                               closed_by=User.objects.get(username=closed_by) if closed_by else None)
        out = []
        for u in User.objects.filter(is_superuser=False, is_active=True).order_by("username"):
            c = client(u.username)
            rl = c.get(f"/followup/subjects/{s.id}/")
            rf = c.get(f"/subjects/{s.id}/")
            if rl.status_code != 200 or rf.status_code != 200:
                continue
            lc, fp = rl.context, rf.context["perms"]
            for a, b in PAIRS:
                if b is None:
                    continue
                lv = bool(lc[a]); fv = bool(fp[b])
                if status == "CLOSED" and a not in ("can_reopen",):
                    continue
                if status != "CLOSED" and a == "can_reopen":
                    continue
                if status == "SUSPENDED" and a == "can_suspend":
                    continue  # الزر نفسه يُخفى أثناء التعليق في الاثنين، ويظهر «استئناف» بدله بنفس الشرط
                if lv != fv:
                    out.append((status, owner_name, u.username, a, "lite", lv, "full", fv))
        return out

    def test_audit(self):
        res = []
        for st in ("IN_PROGRESS", "CLOSED", "SUSPENDED"):
            for ow in ("personnel_gm", "hr_sec", "transfers_sup"):
                res += self.run_state(st, ow, closed_by="personnel_gm")
        for r in res:
            print("MISMATCH", r)
        self.assertEqual(res, [])
