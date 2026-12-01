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
