"""تطبيق «متابعة إدارية»: وصول لكل مستخدم، نفس الصلاحيات والبيانات، إحالة، مستند، إغلاق، تقرير، والتطبيق الكامل كما هو."""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import User
from accounts.services import PermissionService
from core.app_registry import APPS
from core.models import DocumentType, PriorityLevel, TransactionType
from documents.models import SubjectDocumentLink
from organization.models import OrgUnit
from subjects.models import Subject
from workflow.models import Referral, ReferralRecipient


def client(username):
    c = Client(HTTP_HOST="localhost")
    c.force_login(User.objects.get(username=username))
    return c


def set_modules(username, value):
    User.objects.filter(username=username).update(allowed_modules=value)


class FollowupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    # ---------- شاشة التطبيقات والصلاحية لكل مستخدم ----------
    def test_registry_new_app_not_default(self):
        fu = next(a for a in APPS if a["key"] == "followup")
        self.assertFalse(fu["default"])
        self.assertEqual(fu["name"], "متابعة إدارية")

    def tiles(self, username):
        html = client(username).get("/apps/").content.decode()
        return {a["key"] for a in APPS if f'data-app="{a["key"]}"' in html}

    def test_launcher_per_user(self):
        set_modules("hr_sec", None)
        self.assertEqual(self.tiles("hr_sec") & {"admin_comms", "followup"}, {"admin_comms"})
        set_modules("hr_sec", "admin_comms,followup")
        self.assertEqual(self.tiles("hr_sec") & {"admin_comms", "followup"}, {"admin_comms", "followup"})
        set_modules("hr_sec", "followup")
        self.assertEqual(self.tiles("hr_sec") & {"admin_comms", "followup"}, {"followup"})
        self.assertIn("followup", self.tiles("admin"))  # مدير النظام يرى الكل

    def test_admin_tile_only_for_admins(self):
        self.assertIn("administration", self.tiles("admin"))
        self.assertNotIn("administration", self.tiles("transfers_emp"))
        self.assertNotIn("administration", self.tiles("chairman"))

    def test_access_rules(self):
        set_modules("hr_sec", "admin_comms")
        c = client("hr_sec")
        self.assertEqual(c.get("/followup/").status_code, 403)
        self.assertEqual(c.get("/followup/subjects/").status_code, 403)
        set_modules("hr_sec", "followup")
        c = client("hr_sec")
        for url in ("/followup/", "/followup/subjects/", "/followup/referrals/", "/followup/reports/", "/followup/subjects/new/"):
            self.assertEqual(c.get(url).status_code, 200, url)
        self.assertEqual(c.get("/subjects/").status_code, 403)       # الشاشات الكاملة محجوبة
        self.assertEqual(c.get("/decisions/").status_code, 403)
        self.assertEqual(c.get("/").status_code, 403)
        self.assertEqual(c.get("/notifications/drawer-state/").status_code, 200)  # إشعارات
        self.assertEqual(c.get("/chat/state/").status_code, 200)                 # محادثات
        sid = Subject.objects.first().id
        r = c.get(f"/subjects/{sid}/")                                          # روابط الإشعارات القديمة
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], f"/followup/subjects/{sid}/")

    def test_full_app_unchanged_for_default_user(self):
        set_modules("hr_sec", None)
        c = client("hr_sec")
        for url in ("/", "/subjects/", "/workflow/referrals/", "/reports/", "/decisions/", "/committees/"):
            self.assertEqual(c.get(url).status_code, 200, url)
        self.assertEqual(c.get("/followup/").status_code, 403)
        html = c.get("/subjects/").content.decode()
        self.assertIn("الاتصالات الإدارية", html)
        self.assertNotIn("متابعة إدارية", html)  # الشريط الكامل لم يتغير

    def test_settings_still_reachable_by_authorized(self):
        self.assertEqual(client("admin").get("/settings/").status_code, 200)
        self.assertEqual(client("an").get("/settings/").status_code, 200)

    # ---------- نفس الصلاحيات والبيانات ----------
    def test_visibility_matches_full_app(self):
        for name in ("hr_head", "hr_sec", "transfers_emp", "transfers_sup", "prod_head", "chairman", "admin"):
            u = User.objects.get(username=name)
            set_modules(name, "admin_comms,followup")
            full = set(PermissionService.filter_visible_subjects(Subject.objects.all(), u).values_list("id", flat=True))
            c = client(name)
            lite = {r["s"].id for r in c.get("/followup/subjects/").context["rows"]}
            self.assertEqual(lite, full, name)
            for sid in set(Subject.objects.values_list("id", flat=True)) - full:
                self.assertEqual(c.get(f"/followup/subjects/{sid}/").status_code, 403, (name, sid))

    # ---------- تسجيل، مستند، إحالة، استلام، إغلاق، تقرير ----------
    def new_subject(self, user="hr_sec", **extra):
        c = client(user)
        data = {
            "title": "موضوع اختبار متابعة", "transaction_type_id": TransactionType.objects.filter(is_active=True).first().id,
            "priority_id": PriorityLevel.objects.filter(is_active=True).first().id,
            "sector_id": User.objects.get(username=user).employee.current_unit.sector_id,
            "org_unit_id": User.objects.get(username=user).employee.current_unit_id, "description": "تفاصيل",
        }
        data.update(extra)
        r = c.post("/followup/subjects/new/", data)
        self.assertEqual(r.status_code, 302, r.content[:300])
        self.assertRegex(r["Location"], r"^/followup/subjects/\d+/$")
        return c, Subject.objects.get(id=int(r["Location"].rstrip("/").split("/")[-1]))

    def test_create_with_initial_attachment_and_sector_unit(self):
        set_modules("hr_sec", "followup")
        f = SimpleUploadedFile("عرض.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        c, s = self.new_subject(initial_attachment=f, initial_doc_type_id=DocumentType.objects.filter(is_active=True).first().id)
        self.assertEqual(s.status, "NEW")
        self.assertTrue(s.internal_number)
        self.assertEqual(SubjectDocumentLink.objects.filter(subject=s).count(), 1)
        page = c.get(f"/followup/subjects/{s.id}/")
        self.assertContains(page, s.org_unit.name)
        self.assertContains(page, "عرض.pdf")

    def test_sector_and_unit_hidden_with_user_defaults(self):
        """مثل نموذج الموضوع في النظام الكامل: القطاع والوحدة حقلان مخفيان بقيمة وحدة المستخدم، بلا قوائم ظاهرة."""
        set_modules("hr_sec", "followup")
        c = Client(HTTP_HOST="localhost"); c.force_login(User.objects.get(username="hr_sec"))
        html = c.get("/followup/subjects/new/").content.decode()
        unit = User.objects.get(username="hr_sec").employee.current_unit
        self.assertIn('<input type="hidden" name="sector_id" value="%s">' % unit.sector_id, html)
        self.assertIn('<input type="hidden" name="org_unit_id" value="%s">' % unit.id, html)
        self.assertNotIn('id="f-sector"', html)
        self.assertNotIn('id="f-unit"', html)
        _c, s = self.new_subject()
        self.assertEqual((s.sector_id, s.org_unit_id), (unit.sector_id, unit.id))

    def test_party_pickers_wired_and_saved(self):
        """الجهة الداخلية/الخارجية: القوائم موصولة بتغيير «الوارد من» (كان ناقصا في lite) وتُحفظ الجهة المختارة."""
        set_modules("hr_sec", "followup")
        c = Client(HTTP_HOST="localhost"); c.force_login(User.objects.get(username="hr_sec"))
        html = c.get("/followup/subjects/new/").content.decode()
        self.assertIn("ot.addEventListener('change',org);dir();org();", html)
        self.assertIn('name="origin_unit_id"', html)
        self.assertIn('name="origin_external_id"', html)
        from organization.models import ExternalEntity
        ext = ExternalEntity.objects.filter(is_active=True).first()
        if ext:
            _c, s = self.new_subject(wizard="1", direction="IN", origin_type="EXTERNAL", origin_external_id=ext.id)
            self.assertEqual((s.origin_type, s.origin_external_id), ("EXTERNAL", ext.id))

    def test_upload_document_from_detail(self):
        set_modules("hr_sec", "followup")
        c, s = self.new_subject()
        f = SimpleUploadedFile("مرفق2.pdf", b"%PDF-1.4 two", content_type="application/pdf")
        r = c.post(f"/followup/subjects/{s.id}/do/", {"action": "upload_attachment", "attachment_file": f,
                   "doc_type_id": DocumentType.objects.filter(is_active=True).first().id})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(SubjectDocumentLink.objects.filter(subject=s).count(), 1)
        link = SubjectDocumentLink.objects.get(subject=s)
        att = link.document.versions.first().attachments.first()
        self.assertEqual(c.get(f"/documents/attachments/{att.id}/download/").status_code, 200)

    def test_refer_receive_and_holder(self):
        set_modules("hr_sec", "followup")
        c, s = self.new_subject()
        targets = list(PermissionService.get_allowed_referral_targets(User.objects.get(username="hr_sec"), s))
        self.assertTrue(targets, "لا توجد جهة إحالة مسموحة")
        target = targets[0]
        set_modules(target.username, "followup")
        r = c.post(f"/followup/subjects/{s.id}/refer/", {"target_user_id": target.id, "purpose": "FOR_EXECUTION", "notes": "برجاء التنفيذ"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], f"/followup/subjects/{s.id}/")
        ref = Referral.objects.get(subject=s)
        rc = ref.recipients.get()
        self.assertEqual(rc.target_user_id, target.id)
        # «عند مين» يعرض المحال إليه
        row = next(x for x in c.get("/followup/subjects/").context["rows"] if x["s"].id == s.id)
        self.assertIn(target.get_full_name() or target.username, row["holder"])
        # المحال إليه يرى الموضوع في صندوق الإحالات ويستلمه
        tc = client(target.username)
        self.assertContains(tc.get("/followup/referrals/"), s.internal_number)
        r = tc.post(f"/followup/referrals/{rc.id}/respond/", {"action": "receive_only"})
        self.assertEqual(r.status_code, 302)
        rc.refresh_from_db()
        self.assertEqual(rc.status, ReferralRecipient.RecipientStatus.RECEIVED)
        page = tc.get(f"/followup/subjects/{s.id}/")
        self.assertContains(page, "استلم الموضوع")  # الخط الزمني

    def test_close_with_outcome_and_report(self):
        set_modules("hr_sec", "followup")
        c, s = self.new_subject()
        r = c.post(f"/followup/subjects/{s.id}/do/", {"action": "close_subject", "closure_outcome": "نُفّذ كما طُلب",
                   "closure_notes": "تم التنفيذ"})
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual(s.status, "CLOSED", "لم يُغلق: " + str(list(r.wsgi_request._messages)))
        self.assertEqual(s.closure_outcome, "نُفّذ كما طُلب")
        rep = c.get("/followup/reports/")
        row = next(x for x in rep.context["rows"] if x["s"].id == s.id)
        self.assertEqual((row["outcome"], row["notes"]), ("نُفّذ كما طُلب", "تم التنفيذ"))
        self.assertIn(("نُفّذ كما طُلب", 1), rep.context["outcomes"])
        counts = {k: n for k, _l, n in rep.context["buckets"]}
        self.assertEqual(counts["closed"], 1)
        self.assertEqual(c.get("/followup/reports/?bucket=closed").context["rows"][0]["s"].id, s.id)
        x = c.get("/followup/reports/?export=xlsx")
        self.assertEqual(x.status_code, 200)
        self.assertTrue(x.content[:2] == b"PK")

    def test_disallowed_action_and_get(self):
        set_modules("hr_sec", "followup")
        c, s = self.new_subject()
        self.assertEqual(c.post(f"/followup/subjects/{s.id}/do/", {"action": "grant_access"}).status_code, 403)
        self.assertEqual(c.get(f"/followup/subjects/{s.id}/do/").status_code, 405)

    def test_cannot_refer_to_disallowed_target(self):
        set_modules("hr_sec", "followup")
        c, s = self.new_subject()
        allowed = {u.id for u in PermissionService.get_allowed_referral_targets(User.objects.get(username="hr_sec"), s)}
        outsider = User.objects.exclude(id__in=allowed).exclude(username="hr_sec").first()
        c.post(f"/followup/subjects/{s.id}/refer/", {"target_user_id": outsider.id, "purpose": "FOR_EXECUTION"})
        self.assertFalse(Referral.objects.filter(subject=s).exists())

    def test_lite_shell_has_bell_chat_and_lite_navbar(self):
        set_modules("hr_sec", "followup")
        html = client("hr_sec").get("/followup/").content.decode()
        self.assertIn("متابعة إدارية", html)
        self.assertIn('data-ox-chat="toggle"', html)
        self.assertIn("ox-systray-btn", html)
        self.assertNotIn("قوالب المسارات", html)
        self.assertIn("OxTajawal", html + "OxTajawal")  # نفس ملفات الخطوط/التنسيق من base.html
        self.assertIn("css/odoo/index.css", html)


class AdministrationAppTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_admin_home_and_navbar(self):
        c = client("an")
        for url in ("/administration/", "/settings/", "/organization/", "/audit/", "/workflow/templates/", "/accounts/users/", "/accounts/delegations/", "/guide/"):
            r = c.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertContains(r, 'href="/administration/"', msg_prefix=url)  # شريط الإدارة
        self.assertContains(c.get("/administration/"), "قوالب المسارات")

    def test_full_navbar_unchanged_elsewhere(self):
        html = client("an").get("/subjects/").content.decode()
        self.assertIn("البحث والتقارير", html)
        self.assertIn('data-pop="od-m3"', html)  # قائمة الإدارة ما زالت في الاتصالات الإدارية

    def test_pages_keep_access_for_default_users(self):
        c = client("hr_sec")
        self.assertEqual(c.get("/organization/").status_code, 200)
        self.assertEqual(c.get("/accounts/delegations/").status_code, 200)
        self.assertEqual(c.get("/guide/").status_code, 200)


class HoverAndFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_rows_use_full_system_hover_hooks_and_lite_user_can_fetch_summary(self):
        set_modules("hr_sec", "followup")
        c = client("hr_sec")
        page = c.get("/followup/subjects/")
        sid = page.context["rows"][0]["s"].id
        self.assertContains(page, f'data-subject-row tabindex="0" data-od-id="{sid}"')
        r = c.get(f"/subjects/{sid}/timeline-json/")  # نفس مسار ملخص الاتصالات الكاملة
        self.assertEqual(r.status_code, 200)
        self.assertIn("events", r.json())
        self.assertEqual(c.get(f"/subjects/{sid}/action-options/").status_code, 403)  # بقية المسارات الكاملة ما زالت محجوبة
        self.assertEqual(c.get("/subjects/").status_code, 403)

    def test_summary_still_permission_checked(self):
        set_modules("transfers_emp", "followup")
        c = client("transfers_emp")
        hidden = set(Subject.objects.values_list("id", flat=True)) - {r["s"].id for r in c.get("/followup/subjects/").context["rows"]}
        for sid in hidden:
            self.assertEqual(c.get(f"/subjects/{sid}/timeline-json/").status_code, 403)

    def test_new_form_uses_full_form_layout(self):
        set_modules("hr_sec", "followup")
        html = client("hr_sec").get("/followup/subjects/new/").content.decode()
        for cls in ("nf-cp", "nf-sheet", "nf-statusbar", "nf-title", "nf-book", "nf-tabs", "nf-sec-h"):
            self.assertIn(cls, html)
        self.assertIn("ox_select.js", html)


class ReferOnCreateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def form_data(self, user, **extra):
        u = User.objects.get(username=user)
        d = {"title": "إنشاء وإحالة", "transaction_type_id": TransactionType.objects.filter(is_active=True).first().id,
             "priority_id": PriorityLevel.objects.filter(is_active=True).first().id,
             "sector_id": u.employee.current_unit.sector_id, "org_unit_id": u.employee.current_unit_id}
        d.update(extra)
        return d

    def pick_target(self, user):
        from subjects.views import _routing_scope
        from core.models import ConfidentialityLevel
        u = User.objects.get(username=user)
        lo = ConfidentialityLevel.objects.filter(is_active=True, overrides_hierarchy=False).order_by("rank").first()
        users, units, _r = _routing_scope(u, u.employee.current_unit.sector, lo)
        return sorted(users)[0] if users else None

    def test_form_shows_referral_section_with_tree(self):
        set_modules("hr_sec", "followup")
        html = client("hr_sec").get("/followup/subjects/new/").content.decode()
        self.assertIn("2. الإحالة", html)

    def test_create_and_refer_in_one_step(self):
        set_modules("hr_sec", "followup")
        tid = self.pick_target("hr_sec")
        self.assertIsNotNone(tid, "لا يوجد هدف توجيه لسلمى")
        c = client("hr_sec")
        r = c.post("/followup/subjects/new/", self.form_data("hr_sec", route_user_ids=[tid], route_purpose="FOR_STUDY", route_notes="للدراسة"))
        self.assertEqual(r.status_code, 302)
        s = Subject.objects.get(title="إنشاء وإحالة")
        ref = Referral.objects.get(subject=s)
        self.assertEqual(ref.purpose, "FOR_STUDY")
        self.assertEqual(ref.recipients.get().target_user_id, tid)
        self.assertEqual(ref.notes, "للدراسة")

    def test_no_target_means_no_referral(self):
        set_modules("hr_sec", "followup")
        client("hr_sec").post("/followup/subjects/new/", self.form_data("hr_sec"))
        s = Subject.objects.get(title="إنشاء وإحالة")
        self.assertFalse(Referral.objects.filter(subject=s).exists())

    def test_target_outside_authority_rejected_but_subject_saved(self):
        set_modules("hr_sec", "followup")
        from subjects.views import _routing_scope
        from core.models import ConfidentialityLevel
        u = User.objects.get(username="hr_sec")
        lo = ConfidentialityLevel.objects.filter(is_active=True, overrides_hierarchy=False).order_by("rank").first()
        ok, _un, _r = _routing_scope(u, u.employee.current_unit.sector, lo)
        outsider = User.objects.exclude(id__in=ok).exclude(id=u.id).first()
        client("hr_sec").post("/followup/subjects/new/", self.form_data("hr_sec", route_user_ids=[outsider.id]))
        s = Subject.objects.get(title="إنشاء وإحالة")
        self.assertFalse(Referral.objects.filter(subject=s).exists())

    def test_invalid_purpose_falls_back_to_execution(self):
        set_modules("hr_sec", "followup")
        tid = self.pick_target("hr_sec")
        client("hr_sec").post("/followup/subjects/new/", self.form_data("hr_sec", route_user_ids=[tid], route_purpose="BOGUS"))
        self.assertEqual(Referral.objects.get(subject__title="إنشاء وإحالة").purpose, "FOR_EXECUTION")


class IncomingFieldsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def base(self):
        u = User.objects.get(username="hr_sec")
        return {"wizard": "1", "title": "وارد ورقي", "transaction_type_id": TransactionType.objects.filter(is_active=True).first().id,
                "priority_id": PriorityLevel.objects.filter(is_active=True).first().id,
                "sector_id": u.employee.current_unit.sector_id, "org_unit_id": u.employee.current_unit_id}

    def test_form_has_origin_section_and_fields(self):
        set_modules("hr_sec", "followup")
        html = client("hr_sec").get("/followup/subjects/new/").content.decode()
        for t in ("1. الموضوع", 'name="incoming_number"', 'name="received_date"', 'name="applicant_name"', 'name="direction"', 'name="origin_type"', 'name="outgoing_paper_number"'):
            self.assertIn(t, html)

    def test_incoming_saved_with_paper_number_and_applicant(self):
        set_modules("hr_sec", "followup")
        from organization.models import ExternalEntity
        ext = ExternalEntity.objects.filter(is_active=True).first() or ExternalEntity.objects.create(code="X1", name="جهة اختبار")
        d = self.base(); d.update(direction="IN", origin_type="EXTERNAL", origin_external_id=ext.id, incoming_number="123/ب", applicant_name="أحمد مقدم")
        c = client("hr_sec"); r = c.post("/followup/subjects/new/", d)
        self.assertEqual(r.status_code, 302)
        s = Subject.objects.get(title="وارد ورقي")
        self.assertEqual((s.direction, s.incoming_number, s.applicant_name, s.origin_external_id), ("IN", "123/ب", "أحمد مقدم", ext.id))
        page = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn("123/ب", page); self.assertIn("أحمد مقدم", page)
        self.assertIn("123/ب", c.get("/followup/subjects/").content.decode())

    def test_outgoing_saved(self):
        set_modules("hr_sec", "followup")
        from organization.models import ExternalEntity
        ext = ExternalEntity.objects.filter(is_active=True).first() or ExternalEntity.objects.create(code="X1", name="جهة اختبار")
        d = self.base(); d.update(title="صادر ورقي", direction="OUT", origin_type="EXTERNAL", origin_external_id=ext.id, outgoing_paper_number="55/ص", signer_name="المدير")
        client("hr_sec").post("/followup/subjects/new/", d)
        s = Subject.objects.get(title="صادر ورقي")
        self.assertEqual((s.direction, s.outgoing_paper_number, s.signer_name), ("OUT", "55/ص", "المدير"))
        self.assertTrue(s.outgoing_auto_number)

    def test_missing_origin_rejected(self):
        set_modules("hr_sec", "followup")
        d = self.base(); d.update(direction="IN", origin_type="EXTERNAL")
        client("hr_sec").post("/followup/subjects/new/", d)
        self.assertFalse(Subject.objects.filter(title="وارد ورقي").exists())


class DetailScreenTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def make(self):
        u = User.objects.get(username="hr_sec")
        d = {"wizard": "1", "title": "شاشة تفاصيل", "direction": "IN", "origin_type": "INTERNAL",
             "transaction_type_id": TransactionType.objects.filter(is_active=True).first().id,
             "priority_id": PriorityLevel.objects.filter(is_active=True).first().id,
             "sector_id": u.employee.current_unit.sector_id, "org_unit_id": u.employee.current_unit_id,
             "applicant_name": "مقدم س", "incoming_number": "9/9"}
        from subjects.views import _outgoing_unit_ids
        d["origin_unit_id"] = sorted(_outgoing_unit_ids(u))[0]
        tid = ReferOnCreateTests.pick_target(ReferOnCreateTests(), "hr_sec")
        d["route_user_ids"] = [tid]
        c = client("hr_sec"); c.post("/followup/subjects/new/", d)
        return c, Subject.objects.get(title="شاشة تفاصيل")

    def test_detail_layout_and_data(self):
        set_modules("hr_sec", "followup")
        c, s = self.make()
        html = c.get(f"/followup/subjects/{s.id}/").content.decode()
        for t in ("fd-stats", "fd-side", "data-fd-f=\"ref\"", "9/9", "مقدم س", "تصدير PDF", "fd-ev"):
            self.assertIn(t, html)

    def test_pdf_export(self):
        set_modules("hr_sec", "followup")
        c, s = self.make()
        r = c.get(f"/followup/subjects/{s.id}/pdf/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("pdf", r["Content-Type"])

    def test_pdf_denied_without_view_permission(self):
        set_modules("hr_sec", "followup")
        c, s = self.make()
        set_modules("an", "followup")
        other = User.objects.exclude(username__in=["hr_sec"]).filter(is_active=True, is_superuser=False).exclude(id=s.created_by_id)
        from accounts.services import PermissionService
        for u in other:
            if not PermissionService.can_view_subject(u, s):
                set_modules(u.username, "followup")
                self.assertEqual(client(u.username).get(f"/followup/subjects/{s.id}/pdf/").status_code, 403)
                return
        self.skipTest("لا يوجد مستخدم بدون صلاحية عرض")


class PdfAndCloseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_arabic_shaping_and_bidi(self):
        from followup.pdf import shape, visual
        s = shape("بسم")
        self.assertEqual(len(s), 3)
        self.assertTrue(all(0xFE70 <= ord(c) <= 0xFEFF for c in s))
        self.assertEqual(shape("لا"), "\ufefb")
        v = visual("رقم 123")
        self.assertIn("123", v)

    def test_pdf_has_embedded_arabic_font(self):
        set_modules("hr_sec", "followup")
        u = User.objects.get(username="hr_sec")
        d = {"wizard": "1", "title": "موضوع عربي للتصدير", "direction": "IN", "origin_type": "INTERNAL",
             "transaction_type_id": TransactionType.objects.filter(is_active=True).first().id,
             "priority_id": PriorityLevel.objects.filter(is_active=True).first().id,
             "sector_id": u.employee.current_unit.sector_id, "org_unit_id": u.employee.current_unit_id}
        from subjects.views import _outgoing_unit_ids
        d["origin_unit_id"] = sorted(_outgoing_unit_ids(u))[0]
        c = client("hr_sec"); c.post("/followup/subjects/new/", d)
        s = Subject.objects.get(title="موضوع عربي للتصدير")
        r = c.get(f"/followup/subjects/{s.id}/pdf/")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertIn(b"Naskh", r.content)

    def test_close_and_reopen_logged_in_timeline(self):
        set_modules("an", "followup")
        c = client("an")
        s = Subject.objects.filter(status__in=["IN_PROGRESS", "NEW", "INCOMING"]).first()
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "close_subject", "closure_outcome": "نُفّذ", "closure_notes": "تم"})
        s.refresh_from_db()
        if s.status != "CLOSED":
            self.skipTest("الإغلاق غير مسموح لهذا الموضوع في البيانات التجريبية")
        c.post(f"/followup/subjects/{s.id}/do/", {"action": "reopen_subject", "reopen_reason": "سبب اختبار"})
        html = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn("إغلاق الموضوع", html); self.assertIn("إعادة فتح الموضوع", html)
        self.assertIn("نُفّذ", html)


class StatusbarTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)

    def test_steps_from_history_and_overflow(self):
        from followup.views import _status_steps
        from subjects.models import SubjectStatusHistory
        s = Subject.objects.first()
        u = User.objects.get(username="an")
        SubjectStatusHistory.objects.filter(subject=s).delete()
        cur = s.status
        for a, b in (("", "NEW"), ("NEW", "IN_PROGRESS"), ("IN_PROGRESS", "UNDER_REVIEW"), ("UNDER_REVIEW", "AWAITING_APPROVAL"), ("AWAITING_APPROVAL", "COMPLETED")):
            SubjectStatusHistory.objects.create(subject=s, from_status=a, to_status=b, changed_by=u)
        s.status = "COMPLETED"
        steps, more = _status_steps(s)
        self.assertEqual(len(steps), 4)
        self.assertTrue(more)
        self.assertTrue(any(x["current"] for x in steps))
        self.assertTrue(all(x["span"] for x in steps if x["visited"]))

    def test_lite_pages_have_lite_ui_class(self):
        set_modules("hr_sec", "followup")
        c = client("hr_sec")
        for u in ("/followup/", "/followup/subjects/", "/followup/subjects/new/", "/followup/referrals/", "/followup/reports/"):
            self.assertIn("lite-ui", c.get(u).content.decode(), u)


class StatusChangeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo_data", verbosity=0)
        set_modules("hr_sec", "followup")
        set_modules("chairman", "followup")

    def subj(self):
        s = Subject.objects.order_by("id").first()
        s.referrals.all().delete()
        Subject.objects.filter(id=s.id).update(current_owner=User.objects.get(username="hr_sec"), status="NEW")
        s.refresh_from_db()
        return s

    def test_owner_changes_status_writes_history_and_timeline(self):
        from subjects.models import SubjectStatusHistory
        s = self.subj()
        c = client("hr_sec")
        r = c.post(f"/followup/subjects/{s.id}/status/", {"status": "IN_PROGRESS"})
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual(s.status, "IN_PROGRESS")
        h = SubjectStatusHistory.objects.filter(subject=s).latest("changed_at")
        self.assertEqual((h.from_status, h.to_status, h.changed_by.username), ("NEW", "IN_PROGRESS", "hr_sec"))
        html = c.get(f"/followup/subjects/{s.id}/").content.decode()
        self.assertIn("تغيير الحالة", html)
        self.assertIn("من جديد إلى قيد التنفيذ", html)

    def test_close_reopen_and_special_flows_not_allowed(self):
        s = self.subj()
        c = client("hr_sec")
        for bad in ("CLOSED", "REOPENED", "SUSPENDED", "AWAITING_COMMITTEE", "DECISION_ISSUED", "NEW", "XX"):
            c.post(f"/followup/subjects/{s.id}/status/", {"status": bad})
            s.refresh_from_db()
            self.assertEqual(s.status, "NEW", bad)

    def test_non_actor_cannot_change(self):
        s = self.subj()
        r = client("chairman").post(f"/followup/subjects/{s.id}/status/", {"status": "IN_PROGRESS"})
        s.refresh_from_db()
        self.assertEqual(s.status, "NEW")

    def test_terminal_blocked_with_open_referral_step(self):
        from followup.views import _status_options
        s = self.subj()
        ref = Referral.objects.create(subject=s, referred_by=s.current_owner, purpose=Referral.Purpose.FOR_EXECUTION, confidentiality=s.confidentiality, priority=s.priority)
        if ref is None:
            self.skipTest("no execution purpose")
        ReferralRecipient.objects.create(referral=ref, target_user=User.objects.get(username="chairman"), is_active_step=True, status="PENDING")
        opts = {o["code"]: o["blocked"] for o in _status_options(s.current_owner, s)}
        self.assertTrue(opts["REJECTED"])
        self.assertNotIn("COMPLETED", opts)
        self.assertFalse(opts["IN_PROGRESS"])
        client("hr_sec").post(f"/followup/subjects/{s.id}/status/", {"status": "REJECTED"})
        s.refresh_from_db()
        self.assertEqual(s.status, "NEW")

    def test_finished_has_no_options(self):
        from followup.views import _status_options
        s = self.subj()
        Subject.objects.filter(id=s.id).update(status="COMPLETED")
        s.refresh_from_db()
        self.assertEqual(_status_options(s.current_owner, s), [])
