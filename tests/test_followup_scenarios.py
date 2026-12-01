"""سيناريوهات شاملة لتطبيق «متابعة إدارية»: الحالات، الأدوار، السرية، الإغلاق، الإحالة، الترقيم، المستندات، التقارير."""
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from accounts.models import Delegation, User
from core.models import ConfidentialityLevel, DocumentType, PriorityLevel, TransactionType
from followup.views import MANUAL_TARGETS, TERMINAL_TARGETS, FINISHED, _status_options
from subjects.models import Subject, SubjectStatusHistory
from subjects.services import ALLOWED_TRANSITIONS
from workflow.models import Referral, ReferralRecipient

from tests.test_followup import client, set_modules

ALL = [s for s in Subject.Status.values]


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)
        for u in User.objects.all():
            set_modules(u.username, "followup")

    def mk(self, owner="hr_sec", status="NEW", conf=None):
        s = Subject.objects.order_by("id").first()
        s.referrals.all().delete()
        upd = dict(current_owner=User.objects.get(username=owner), status=status)
        if conf:
            upd["confidentiality"] = ConfidentialityLevel.objects.get(rank=conf)
        Subject.objects.filter(id=s.id).update(**upd)
        s.refresh_from_db()
        return s

    def post_status(self, user, s, st):
        return client(user).post(f"/followup/subjects/{s.id}/status/", {"status": st})


class TransitionMatrix(Base):
    def test_every_from_to_pair_for_owner(self):
        bad = []
        for frm in ALL:
            for to in ALL:
                s = self.mk(status=frm)
                r = self.post_status("hr_sec", s, to)
                s.refresh_from_db()
                expect = (frm not in FINISHED and frm != "SUSPENDED" and to != frm and to in MANUAL_TARGETS and to in ALLOWED_TRANSITIONS.get(frm, set()))
                changed = s.status == to and to != frm
                if r.status_code not in (302, 403) or changed != expect:
                    bad.append((frm, to, expect, changed, r.status_code))
        self.assertEqual(bad, [])

    def test_history_row_per_change_with_user(self):
        s = self.mk()
        for st in ("UNDER_REVIEW", "IN_PROGRESS", "AWAITING_APPROVAL", "COMPLETED"):
            self.post_status("hr_sec", s, st)
        rows = list(SubjectStatusHistory.objects.filter(subject=s).order_by("changed_at", "id").values_list("from_status", "to_status", "changed_by__username"))
        rows = rows[-4:]
        self.assertEqual(rows, [("NEW", "UNDER_REVIEW", "hr_sec"), ("UNDER_REVIEW", "IN_PROGRESS", "hr_sec"),
                                ("IN_PROGRESS", "AWAITING_APPROVAL", "hr_sec"), ("AWAITING_APPROVAL", "COMPLETED", "hr_sec")])

    def test_completed_then_reopen_via_dialog_only(self):
        s = self.mk(status="COMPLETED")
        c = client("hr_sec")
        self.assertEqual(self.post_status("hr_sec", s, "IN_PROGRESS").status_code, 302)
        s.refresh_from_db(); self.assertEqual(s.status, "COMPLETED")

    def test_open_referral_blocks_terminal_but_not_others(self):
        s = self.mk()
        ref = Referral.objects.create(subject=s, referred_by=s.current_owner, purpose="FOR_EXECUTION", confidentiality=s.confidentiality, priority=s.priority)
        rc = ReferralRecipient.objects.create(referral=ref, target_user=User.objects.get(username="personnel_gm"), is_active_step=True, status="PENDING")
        for t in TERMINAL_TARGETS:
            self.post_status("hr_sec", s, t); s.refresh_from_db()
            self.assertEqual(s.status, "NEW", t)
        self.post_status("hr_sec", s, "UNDER_REVIEW"); s.refresh_from_db()
        self.assertEqual(s.status, "UNDER_REVIEW")
        # بعد إنهاء الخطوة يُسمح
        ReferralRecipient.objects.filter(id=rc.id).update(is_active_step=False, status="RESPONDED")
        self.post_status("hr_sec", s, "COMPLETED"); s.refresh_from_db()
        self.assertEqual(s.status, "COMPLETED")

    def test_for_info_referral_does_not_block(self):
        s = self.mk()
        ref = Referral.objects.create(subject=s, referred_by=s.current_owner, purpose="FOR_INFO", confidentiality=s.confidentiality, priority=s.priority)
        ReferralRecipient.objects.create(referral=ref, target_user=User.objects.get(username="personnel_gm"), is_active_step=True, status="PENDING")
        self.post_status("hr_sec", s, "COMPLETED"); s.refresh_from_db()
        self.assertEqual(s.status, "COMPLETED")

    def test_owner_not_changed_by_status(self):
        s = self.mk()
        self.post_status("hr_sec", s, "IN_PROGRESS"); s.refresh_from_db()
        self.assertEqual(s.current_owner.username, "hr_sec")
        self.assertFalse(Referral.objects.filter(subject=s).exists())

    def test_get_not_allowed(self):
        s = self.mk()
        self.assertEqual(client("hr_sec").get(f"/followup/subjects/{s.id}/status/").status_code, 405)


class Roles(Base):
    def who_can(self, s):
        return {u.username: self.post_status(u.username, s, "IN_PROGRESS").status_code for u in User.objects.all()}

    def changed(self, s):
        s.refresh_from_db(); return s.status == "IN_PROGRESS"

    def test_each_role_on_normal_subject(self):
        out = {}
        for u in User.objects.all():
            s = self.mk()
            self.post_status(u.username, s, "IN_PROGRESS")
            out[u.username] = self.changed(s)
        self.assertTrue(out["hr_sec"], "المالك")
        self.assertTrue(out["admin"] and out["an"], "مدير النظام")
        for name in ("prod_head", "chairman", "transfers_sec", "penalties_emp"):
            self.assertFalse(out[name], f"غير مرتبط: {name}")
        self.last_matrix = out
        print("\nROLES normal:", {k: v for k, v in out.items() if v}, "| denied:", [k for k, v in out.items() if not v])

    def test_supervisor_head_view_only(self):
        s = self.mk()
        self.post_status("hr_head", s, "IN_PROGRESS")
        self.assertFalse(self.changed(s), "رئيس القطاع بدون عهدة لا يغيّر الحالة")
        opts = _status_options(User.objects.get(username="hr_head"), s)
        self.assertEqual(opts, [])

    def test_delegate_secretary_acts_for_owner(self):
        s = self.mk(owner="personnel_gm")
        self.post_status("transfers_sec", s, "IN_PROGRESS")
        before = self.changed(s)
        now = timezone.now()
        Delegation.objects.create(delegator=User.objects.get(username="personnel_gm"), delegate=User.objects.get(username="transfers_sec"),
                                  delegation_type="SECRETARIAT", allowed_actions=["REFERRAL_CREATE"], valid_from=now - timedelta(days=1),
                                  valid_to=now + timedelta(days=1), is_active=True)
        self.post_status("transfers_sec", s, "IN_PROGRESS")
        after = self.changed(s)
        print("\nDELEGATE transfers_sec before/after delegation:", before, after)
        self.assertFalse(before); self.assertTrue(after)

    def test_expired_delegation_denied(self):
        s = self.mk(owner="personnel_gm")
        now = timezone.now()
        Delegation.objects.create(delegator=User.objects.get(username="personnel_gm"), delegate=User.objects.get(username="transfers_sec"),
                                  delegation_type="SECRETARIAT", allowed_actions=["REFERRAL_CREATE"], valid_from=now - timedelta(days=3),
                                  valid_to=now - timedelta(days=1), is_active=True)
        self.post_status("transfers_sec", s, "IN_PROGRESS")
        self.assertFalse(self.changed(s))

    def test_active_referral_recipient_can_act(self):
        s = self.mk()
        ref = Referral.objects.create(subject=s, referred_by=s.current_owner, purpose="FOR_EXECUTION", confidentiality=s.confidentiality, priority=s.priority)
        ReferralRecipient.objects.create(referral=ref, target_user=User.objects.get(username="personnel_gm"), is_active_step=True, status="PENDING")
        self.post_status("personnel_gm", s, "UNDER_REVIEW"); s.refresh_from_db()
        print("\nRECIPIENT personnel_gm status ->", s.status)
        self.assertEqual(s.status, "UNDER_REVIEW")

    def test_no_module_access_denied(self):
        s = self.mk()
        set_modules("hr_sec", "admin_comms")
        self.assertEqual(self.post_status("hr_sec", s, "IN_PROGRESS").status_code, 403)
        s.refresh_from_db(); self.assertEqual(s.status, "NEW")


class Confidential(Base):
    def test_top_secret_hidden_and_unchangeable(self):
        s = self.mk(conf=3)
        res = {}
        for u in User.objects.all():
            can_view = client(u.username).get(f"/followup/subjects/{s.id}/").status_code
            s2 = Subject.objects.get(id=s.id)
            self.post_status(u.username, s, "IN_PROGRESS")
            s.refresh_from_db()
            res[u.username] = (can_view, s.status)
            Subject.objects.filter(id=s.id).update(status="NEW")
            s.refresh_from_db()
        print("\nTOP-SECRET view/status:", {k: v for k, v in res.items() if v[0] == 200 or v[1] != "NEW"}, "| 403:", sum(v[0] == 403 for v in res.values()))
        for k, (view, st) in res.items():
            if view == 403:
                pass
        # من لا يرى الموضوع لا يغيّر حالته
        # (تعاد المحاكاة لأن الحالة أُعيدت بعد كل مستخدم)
        for u in User.objects.all():
            if res[u.username][0] != 200:
                Subject.objects.filter(id=s.id).update(status="NEW")
                r = self.post_status(u.username, s, "IN_PROGRESS")
                s.refresh_from_db()
                self.assertEqual(s.status, "NEW", u.username)
                self.assertEqual(r.status_code, 403, u.username)

    def test_secret_unrelated_user_cannot_see_in_list(self):
        s = self.mk(conf=3)
        rows = client("transfers_sec").get("/followup/subjects/").context["rows"]
        self.assertNotIn(s.id, [x["s"].id for x in rows])
        rows = client("hr_sec").get("/followup/subjects/").context["rows"]
        self.assertIn(s.id, [x["s"].id for x in rows])


class CloseReopen(Base):
    assertEqual = TestCase.assertEqual
    def test_close_requires_outcome_and_reopen_requires_reason(self):
        s = Numbering.make(self, title="للإغلاق", direction="IN", origin_type="EXTERNAL", incoming_number="9/9", applicant_name="س")
        c = client("hr_sec")
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "close_subject", "closure_outcome": "", "closure_notes": ""})
        s.refresh_from_db(); st_empty = s.status
        self.assertEqual(st_empty, "NEW", "النتيجة إجبارية في lite")
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "close_subject", "closure_outcome": "   ", "closure_notes": "x"})
        s.refresh_from_db(); self.assertEqual(s.status, "NEW", "مسافات فقط")
        r = c.post(f"/followup/subjects/{s.id}/do/", {"action": "close_subject", "closure_outcome": "نُفّذ", "closure_notes": ""}, follow=True)
        s.refresh_from_db()
        print("\nCLOSE empty outcome ->", st_empty, "| with outcome ->", s.status)
        self.assertEqual(s.status, "CLOSED")
        # لا تغيير حالة من الشريط بعد الإغلاق
        self.post_status("hr_sec", s, "IN_PROGRESS"); s.refresh_from_db()
        self.assertEqual(s.status, "CLOSED")
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "reopen_subject", "reopen_reason": ""})
        s.refresh_from_db(); st_noreason = s.status
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "reopen_subject", "reopen_reason": "سبب"})
        s.refresh_from_db()
        print("REOPEN empty reason ->", st_noreason, "| with reason ->", s.status)
        self.assertEqual(s.status, "REOPENED")
        # بعد إعادة الفتح يمكن تغيير الحالة
        self.post_status("hr_sec", s, "IN_PROGRESS"); s.refresh_from_db()
        self.assertEqual(s.status, "IN_PROGRESS")
        html = c.get(f"/followup/subjects/{s.id}/").content.decode()
        for t in ("إغلاق الموضوع", "إعادة فتح الموضوع", "تغيير الحالة", "من أُعيد فتحه إلى قيد التنفيذ"):
            self.assertIn(t, html)

    def test_unrelated_cannot_close(self):
        s = self.mk()
        client("transfers_sec").post(f"/followup/subjects/{s.id}/do/", {"action": "close_subject", "closure_outcome": "x", "closure_notes": "x"})
        s.refresh_from_db(); self.assertEqual(s.status, "NEW")

    def test_dialog_buttons_visibility(self):
        s = self.mk()
        html = client("hr_sec").get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn('id="dlg-close"', html)
        self.assertIn("fd-opt", html)
        html = client("prod_head").get(f"/followup/subjects/{s.id}/")
        self.assertIn(html.status_code, (200, 403))
        if html.status_code == 200:
            self.assertNotIn("fd-opt", html.content.decode())


class Numbering(Base):
    def make(self, **kw):
        u = User.objects.get(username="hr_sec")
        from subjects.views import _outgoing_unit_ids
        from organization.models import ExternalEntity
        ext = ExternalEntity.objects.filter(is_active=True).first() or ExternalEntity.objects.create(code="X1", name="جهة")
        d = {"wizard": "1", "title": kw.pop("title"), "transaction_type_id": TransactionType.objects.filter(is_active=True).first().id,
             "priority_id": PriorityLevel.objects.filter(is_active=True).first().id,
             "sector_id": u.employee.current_unit.sector_id, "org_unit_id": u.employee.current_unit_id}
        d.update(kw)
        if d.get("origin_type") == "INTERNAL":
            d["origin_unit_id"] = sorted(_outgoing_unit_ids(u))[0]
        else:
            d["origin_external_id"] = ext.id
        r = client("hr_sec").post("/followup/subjects/new/", d)
        self.assertEqual(r.status_code, 302, r.content[:200])
        return Subject.objects.get(title=d["title"])

    def test_in_out_int_numbers(self):
        a = self.make(title="وارد س", direction="IN", origin_type="EXTERNAL", incoming_number="1/1", applicant_name="س")
        b = self.make(title="صادر س", direction="OUT", origin_type="EXTERNAL", outgoing_paper_number="2/2", signer_name="م")
        c = self.make(title="داخلي س", direction="IN", origin_type="INTERNAL", incoming_number="3/3", applicant_name="س")
        d = self.make(title="داخلي بلا اتجاه", direction="INT", applicant_name="ص")
        self.assertTrue(d.internal_number.startswith("INT-"), d.internal_number)
        self.assertEqual((d.direction, d.status, d.incoming_number), ("", "NEW", ""))
        e = self.make(title="داخلي ثان", direction="INT")
        self.assertNotEqual(d.internal_number, e.internal_number)
        page = client("hr_sec").get(f"/followup/subjects/{d.id}/").content.decode()
        self.assertIn("داخلي", page); self.assertIn(d.internal_number, page)
        form = client("hr_sec").get("/followup/subjects/new/").content.decode()
        self.assertIn('name="direction" value="INT"', form)
        self.assertEqual(client("hr_sec").get(f"/followup/subjects/{d.id}/pdf/").status_code, 200)
        self.assertEqual(client("hr_sec").get("/followup/reports/?export=xlsx").status_code, 200)
        # يمكن تغيير حالته مثل غيره
        self.post_status("hr_sec", d, "IN_PROGRESS"); d.refresh_from_db()
        self.assertEqual(d.status, "IN_PROGRESS")
        d = c
        print("\nNUMBERING:", a.internal_number, b.internal_number, c.internal_number, "| out auto:", b.outgoing_auto_number)
        self.assertTrue(a.internal_number.startswith("IN-"))
        self.assertTrue(b.internal_number.startswith("OUT-") or b.outgoing_auto_number)
        self.assertEqual(len({a.internal_number, b.internal_number, c.internal_number}), 3)


class Surfaces(Base):
    def test_pages_open_for_every_user_and_no_500(self):
        urls = ["/followup/", "/followup/subjects/", "/followup/subjects/new/", "/followup/referrals/", "/followup/reports/",
                "/notifications/", "/chat/state/"]
        bad = []
        for u in User.objects.all():
            c = client(u.username)
            for url in urls:
                r = c.get(url)
                if r.status_code >= 500 or r.status_code == 404:
                    bad.append((u.username, url, r.status_code))
        self.assertEqual(bad, [])

    def test_report_filters_and_xlsx_all_users(self):
        for name in ("hr_sec", "hr_head", "admin", "personnel_gm"):
            c = client(name)
            for q in ("", "?bucket=closed", "?bucket=active", "?q=وارد"):
                self.assertEqual(c.get("/followup/reports/" + q).status_code, 200, (name, q))
            self.assertEqual(c.get("/followup/reports/?export=xlsx").status_code, 200)

    def test_document_upload_and_pdf_after_status_change(self):
        s = self.mk()
        c = client("hr_sec")
        self.post_status("hr_sec", s, "IN_PROGRESS")
        f = SimpleUploadedFile("م.pdf", b"%PDF-1.4 x", content_type="application/pdf")
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "upload_attachment", "attachment_file": f, "doc_type_id": DocumentType.objects.filter(is_active=True).first().id})
        r = c.get(f"/followup/subjects/{s.id}/pdf/")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        self.assertIn("م.pdf", c.get(f"/followup/subjects/{s.id}/").content.decode())

    def test_my_tasks_after_referral_and_inbox(self):
        s = self.mk()
        ref = Referral.objects.create(subject=s, referred_by=s.current_owner, purpose="FOR_EXECUTION", confidentiality=s.confidentiality, priority=s.priority)
        rc = ReferralRecipient.objects.create(referral=ref, target_user=User.objects.get(username="personnel_gm"), is_active_step=True, status="PENDING")
        c = client("personnel_gm")
        self.assertContains(c.get("/followup/referrals/"), s.internal_number)
        self.assertContains(c.get("/followup/"), s.internal_number)
        c.post(f"/followup/referrals/{rc.id}/respond/", {"action": "complete", "response_notes": "تم"})
        rc.refresh_from_db(); print("\nRESPOND complete ->", rc.status)
        self.assertNotEqual(rc.status, "PENDING")


class DropdownOnFinished(Base):
    def test_closed_subject_dropdown_offers_reopen(self):
        s = Numbering.make(self, title="مغلق للقائمة", direction="IN", origin_type="EXTERNAL", incoming_number="8/8", applicant_name="س")
        c = client("hr_sec")
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "close_subject", "closure_outcome": "x"})
        html = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn("إعادة فتح...", html)
        self.assertNotIn("قيد التنفيذ</button>", html.split('class="fd-more-pop"')[1].split("</div></div>")[0])


class CloseOutcomeMandatory(Base):
    def test_message_and_dialog_markup(self):
        s = Numbering.make(self, title="لرسالة الإغلاق", direction="IN", origin_type="EXTERNAL", incoming_number="7/7", applicant_name="س")
        c = client("hr_sec")
        r = c.post(f"/followup/subjects/{s.id}/do/", {"action": "close_subject", "closure_outcome": "", "closure_notes": "x"}, follow=True)
        self.assertIn("نتيجة الإغلاق إجبارية", " ".join(str(m) for m in r.context["messages"]))
        s.refresh_from_db(); self.assertEqual(s.status, "NEW")
        html = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn('name="closure_outcome" required', html)


class FileThumbs(Base):
    def test_filter_kinds(self):
        from followup.templatetags.lite_files import file_kind, file_ext
        self.assertEqual(file_kind("a.PNG"), "img"); self.assertEqual(file_kind("x", "image/jpeg"), "img")
        self.assertEqual(file_kind("a.pdf"), "pdf"); self.assertEqual(file_kind("a.docx"), "word")
        self.assertEqual(file_kind("a.xlsx"), "excel"); self.assertEqual(file_kind("a.bin"), "file")
        self.assertEqual(file_ext("عرض.pdf"), "PDF")

    def test_detail_shows_thumbs_for_image_and_pdf_and_timeline(self):
        s = self.mk()
        c = client("hr_sec")
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
        for name, data, mime in (("صورة.png", png, "image/png"), ("عقد.pdf", b"%PDF-1.4 x", "application/pdf")):
            c.post(f"/followup/subjects/{s.id}/do/", {"action": "upload_attachment", "attachment_file": SimpleUploadedFile(name, data, content_type=mime),
                   "doc_type_id": DocumentType.objects.filter(is_active=True).first().id})
        html = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn('class="th th-lg" src="/documents/attachments/', html)
        self.assertIn("th-k th-pdf", html)                                  # أيقونة PDF
        self.assertIn('class="fd-file"', html)
        tl = html.split('id="fd-tl"')[1]
        self.assertIn('fd-ev-file', tl)
        self.assertIn('class="th" src="/documents/attachments/', tl)
        self.assertIn("thumbs.js", html)
        self.assertIn("data-lite-thumbs", html)

    def test_new_form_has_thumb_input(self):
        html = client("hr_sec").get("/followup/subjects/new/").content.decode()
        self.assertIn("data-lite-thumbs", html)
        self.assertIn("thumbs.js", html)


class PdfThumbWiring(Base):
    def test_pdfjs_static_and_hooks(self):
        import os
        from django.conf import settings
        for f in ("pdf.min.js", "pdf.worker.min.js", "LICENSE"):
            self.assertTrue(os.path.exists(os.path.join(settings.BASE_DIR, "static/vendor/pdfjs", f)), f)
        s = Subject.objects.order_by("id").first()
        Subject.objects.filter(id=s.id).update(current_owner=User.objects.get(username="hr_sec"), status="NEW")
        c = client("hr_sec")
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "upload_attachment", "attachment_file": SimpleUploadedFile("ع.pdf", b"%PDF-1.4 x", content_type="application/pdf"),
               "doc_type_id": DocumentType.objects.filter(is_active=True).first().id})
        html = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn("vendor/pdfjs/pdf.min.js", html)
        self.assertIn('data-pdf="/documents/attachments/', html)
        self.assertIn('class="fld up-field"', html)
        self.assertIn('class="nf-f nf-wide up-field"', c.get("/followup/subjects/new/").content.decode())


class ThumbJsRobust(TestCase):
    def test_js_has_fallbacks(self):
        import os
        from django.conf import settings
        js = open(os.path.join(settings.BASE_DIR, "static/js/thumbs.js"), encoding="utf8").read()
        for token in ("oxs-btn oxf-btn", "dataset.oxf", "rd.onerror", "img.onerror", "naturalWidth", "new Blob", "addEventListener('input'", "setTimeout(run", "iconFor"):
            self.assertIn(token, js)


class SuspendResume(Base):
    def test_suspend_and_resume_from_lite(self):
        s = Numbering.make(self, title="للتعليق", direction="IN", origin_type="EXTERNAL", incoming_number="5/5", applicant_name="س")
        c = client("hr_sec")
        page = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn('data-lite-open="dlg-suspend"', page)
        self.assertNotIn('id="dlg-resume"', page)
        r = c.post(f"/followup/subjects/{s.id}/do/", {"action": "suspend", "reason_details": "ينقص مستند", "required_item": "كشف", "required_from": "الشؤون"}, follow=True)
        s.refresh_from_db()
        print("\nSUSPEND ->", s.status)
        self.assertEqual(s.status, "SUSPENDED")
        from subjects.models import SubjectSuspension
        sus = SubjectSuspension.objects.get(subject=s, is_fulfilled=False)
        page = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn('id="dlg-resume"', page)
        self.assertNotIn('id="dlg-suspend"', page)
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "fulfill_suspension", "suspension_id": sus.id, "resume_status": "IN_PROGRESS", "fulfillment_notes": "تم"})
        s.refresh_from_db(); sus.refresh_from_db()
        print("RESUME ->", s.status)
        self.assertEqual(s.status, "IN_PROGRESS")
        self.assertTrue(sus.is_fulfilled)

    def test_edit_meta_from_lite(self):
        s = Numbering.make(self, title="قبل", direction="IN", origin_type="EXTERNAL", incoming_number="6/6", applicant_name="س")
        c = client("hr_sec")
        page = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn('id="dlg-edit"', page)
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "update_meta", "version_lock": s.version_lock, "title": "بعد", "description": "وصف جديد", "keywords": "ك1"}, follow=True)
        s.refresh_from_db()
        self.assertEqual((s.title, s.description, s.keywords), ("بعد", "وصف جديد", "ك1"))
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "update_meta", "version_lock": 0, "title": "قديم"}, follow=True)
        s.refresh_from_db()
        self.assertEqual(s.title, "بعد")

    def test_suspend_without_permission_denied(self):
        s = Numbering.make(self, title="تعليق ممنوع", direction="IN", origin_type="EXTERNAL", incoming_number="4/4", applicant_name="س")
        from accounts.models import User
        outsiders = [u.username for u in User.objects.filter(is_superuser=False)[:12] if u.username != "hr_sec"]
        denied = 0
        for name in outsiders:
            set_modules(name, "followup")
            c = client(name)
            c.post(f"/followup/subjects/{s.id}/do/", {"action": "suspend", "reason_details": "x"})
            s.refresh_from_db()
            if s.status == "SUSPENDED":
                self.fail(f"{name} علّق موضوعا لا يخصه")
            denied += 1
        self.assertTrue(denied)
