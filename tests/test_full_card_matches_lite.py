"""الشاشة الكاملة: كارت الخطوة التالية وشبكة البيانات بنفس نص وترتيب lite، مع الإضافات بعد المشتركة."""
from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from subjects.models import Subject
from tests.test_followup import client


class FullCard(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_card_and_grid(self):
        s = Subject.objects.order_by("id").first()
        gm = User.objects.get(username="personnel_gm")
        Subject.objects.filter(id=s.id).update(current_owner=gm, status="IN_PROGRESS", created_by=User.objects.get(username="hr_sec"))
        html = client("personnel_gm").get(f"/subjects/{s.id}/").content.decode()
        lite = client("personnel_gm").get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn("الموضوع عند <b>", html)
        self.assertIn("إغلاق الموضوع", html.split('fd-act-btns')[1].split('</section>')[0])
        self.assertIn("> إحالة</a>", html.split('fd-act-btns')[1].split('</section>')[0])
        self.assertNotIn("إحالة الموضوع", html.split('fd-act-btns')[1].split('</section>')[0])
        for label in ("نوع المعاملة", "الاستحقاق", "الأولوية / السرية", "الاتجاه", "القطاع / الوحدة", "تاريخ التسجيل", "سجّله"):
            self.assertIn(f"<span>{label}</span>", html, label)
            self.assertIn(f"<span>{label}</span>", lite, label)
        # ترتيب الأزرار المشتركة: إحالة ثم رفع مستند ثم تعليق ثم إغلاق، وبعدها الإضافات
        b = html.split('fd-act-btns')[1].split('</section>')[0]
        pos = [b.find(x) for x in ("> إحالة</a>", "رفع مستند", "تعليق", "إغلاق الموضوع")]
        self.assertEqual(pos, sorted(pos))
        self.assertTrue(all(p >= 0 for p in pos))


class ReferralButton(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_refer_button_opens_referral_dialog_with_recipients(self):
        import re
        from workflow.models import Referral, ReferralRecipient
        s = Subject.objects.order_by("id").first()
        hr_head = User.objects.get(username="hr_head")
        Subject.objects.filter(id=s.id).update(current_owner=hr_head, status="IN_PROGRESS")
        c = client("hr_head")
        html = c.get(f"/subjects/{s.id}/").content.decode()
        card = html.split("fd-act-btns")[1].split("</section>")[0]
        m = re.search(r'<a class="btn primary" href="(/workflow/referrals/create/\d+/)">[^<]*<[^>]*>[^<]*(?:<[^>]*>)*\s*إحالة</a>', card) or re.search(r'href="(/workflow/referrals/create/\d+/)"', card)
        self.assertTrue(m, "زر الإحالة يجب أن يكون رابطاً لصفحة الإحالة")
        href = m.group(1)
        # نفس النمط الذي يلتقطه static/js/referral_popup.js ليفتح النافذة
        self.assertTrue(re.search(r"\/workflow\/referrals\/create\/(\d+)\/?$", href))
        self.assertNotIn("data-confirm", card.split(href)[1].split("</a>")[0])
        part = c.get(href + "?partial=1")
        self.assertEqual(part.status_code, 200)
        body = part.content.decode()
        self.assertIn('name="notes"', body)
        self.assertRegex(body, r'name="(target_user_ids|target_users|recipient_ids|targets)[^"]*"')


class ConfirmGuard(TestCase):
    def test_empty_confirm_does_not_hijack_clicks(self):
        """معالج التأكيد العام لا يلتقط عنصراً بلا رسالة، وإلا يخطف أول ضغطة على «إحالة»."""
        from pathlib import Path
        app = Path("static/js/app.js").read_text(encoding="utf-8")
        self.assertIn('el.tagName !== "FORM" && el.dataset.confirm', app)
        pop = Path("static/js/referral_popup.js").read_text(encoding="utf-8")
        self.assertIn("stopImmediatePropagation", pop)
