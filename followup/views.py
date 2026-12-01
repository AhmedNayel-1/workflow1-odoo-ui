"""«متابعة إدارية»: واجهة مبسطة فوق نفس بيانات وصلاحيات المنظومة الكاملة.

لا منطق أعمال جديد هنا: القراءة تمر بطبقة الصلاحيات نفسها (filter_visible_subjects / can_view_subject)،
والتنفيذ (إنشاء، إحالة، استلام/رد، رفع مستند، إغلاق) يستدعي نفس الدوال الموجودة في الشاشات الكاملة
بنفس فحوصاتها، ثم يعيد المستخدم لصفحات هذا التطبيق.
"""
import json
import re
from collections import Counter
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.services import PermissionService
from core.models import ConfidentialityLevel
from documents.models import SubjectDocumentLink
from subjects import action_access as AA
from subjects.models import Subject
from subjects.services import SubjectService
from workflow.models import Referral, ReferralRecipient

S = Subject.Status
RS = ReferralRecipient.RecipientStatus

# تجميع الحالات الخمس عشرة في أربع خانات للتقرير.
BUCKETS = (
    ("active", "قيد التنفيذ", {S.NEW, S.INCOMING, S.UNDER_REVIEW, S.IN_PROGRESS, S.AWAITING_APPROVAL,
                               S.AWAITING_COMMITTEE, S.DECISION_ISSUED, S.DISTRIBUTING, S.FINAL_EXECUTION, S.REOPENED}),
    ("suspended", "معلقة", {S.SUSPENDED}),
    ("done", "منتهية", {S.COMPLETED}),
    ("closed", "مغلقة", {S.CLOSED, S.CANCELLED, S.REJECTED}),
)
BUCKET_OF = {st: (key, label) for key, label, sts in BUCKETS for st in sts}
BUCKET_TONE = {"active": "brand", "suspended": "bad", "done": "ok", "closed": "mute"}
FINISHED = {S.CLOSED, S.COMPLETED, S.CANCELLED, S.REJECTED}


def _name(u):
    return (u.get_full_name() or u.username) if u else "—"


def _base_qs(user):
    qs = Subject.objects.select_related(
        "transaction_type", "sector", "org_unit", "confidentiality", "priority", "current_owner"
    ).prefetch_related("referrals__recipients__target_user", "referrals__recipients__target_unit")
    return PermissionService.filter_visible_subjects(qs, user)


def holder_label(subject):
    """«عند مين» الآن: أصحاب الخطوات النشطة، وإلا المالك الحالي، وللمنتهي شرطة."""
    if subject.status in FINISHED:
        return "—"
    names = []
    for r in subject.referrals.all():
        if r.purpose == Referral.Purpose.FOR_INFO:
            continue
        for rc in r.recipients.all():
            if rc.is_active_step:
                names.append(_name(rc.target_user) if rc.target_user_id else str(rc.target_unit))
    return "، ".join(dict.fromkeys(names)) or _name(subject.current_owner)


def _row(s):
    key, label = BUCKET_OF.get(s.status, ("active", s.get_status_display()))
    return {
        "s": s, "holder": holder_label(s), "overdue": bool(s.due_date and s.due_date < timezone.localdate() and s.status not in FINISHED),
        "bucket": key,
    }


def _my_steps(user):
    ids = [u.id for u in AA.eff_users(user)]
    q = Q(target_user_id__in=ids)
    unit = getattr(user, "current_unit", None)
    if unit is not None:
        q |= Q(target_unit=unit, target_user__isnull=True)
    return ReferralRecipient.objects.filter(is_active_step=True).exclude(
        referral__purpose=Referral.Purpose.FOR_INFO).filter(q)


@login_required
def home(request):
    user = request.user
    visible = _base_qs(user)
    steps = _my_steps(user)
    step_subject_ids = set(steps.values_list("referral__subject_id", flat=True))
    mine = visible.filter(Q(id__in=step_subject_ids) | Q(current_owner=user)).exclude(status__in=FINISHED).distinct()
    rows = [_row(s) for s in mine.order_by("-created_at")[:30]]
    today = timezone.localdate()
    ctx = {
        "rows": rows,
        "c_pending": steps.filter(status=RS.PENDING).count(),
        "c_mine": mine.count(),
        "c_overdue": mine.filter(due_date__lt=today).count(),
        "c_sent": Referral.objects.filter(referred_by=user).values("subject").distinct().count(),
    }
    return render(request, "followup/home.html", ctx)


@login_required
def subject_list(request):
    qs = _base_qs(request.user)
    f_status = request.GET.get("status") or ""
    f_sector = request.GET.get("sector") or ""
    f_q = (request.GET.get("q") or "").strip()
    f_who = request.GET.get("who") or ""
    if f_status:
        keys = {k: sts for k, _l, sts in BUCKETS}
        qs = qs.filter(status__in=keys[f_status]) if f_status in keys else qs.filter(status=f_status)
    if f_sector.isdigit():
        qs = qs.filter(sector_id=f_sector)
    if f_q:
        qs = qs.filter(Q(title__icontains=f_q) | Q(internal_number__icontains=f_q) | Q(incoming_number__icontains=f_q) | Q(outgoing_paper_number__icontains=f_q) | Q(applicant_name__icontains=f_q))
    if f_who == "me":
        ids = set(_my_steps(request.user).values_list("referral__subject_id", flat=True))
        qs = qs.filter(Q(id__in=ids) | Q(current_owner=request.user))
    page = Paginator(qs.order_by("-created_at"), 25).get_page(request.GET.get("page", 1))
    from organization.models import Sector
    ctx = {
        "rows": [_row(s) for s in page.object_list], "page_obj": page, "total": page.paginator.count,
        "f_status": f_status, "f_sector": f_sector, "f_q": f_q, "f_who": f_who,
        "buckets": [(k, l) for k, l, _s in BUCKETS], "sectors": Sector.objects.filter(is_active=True),
    }
    return render(request, "followup/list.html", ctx)


@login_required
def inbox(request):
    steps = _my_steps(request.user).select_related(
        "referral__subject", "referral__referred_by").order_by("status", "-id")
    visible_ids = set(_base_qs(request.user).values_list("id", flat=True))
    items = [rc for rc in steps if rc.referral.subject_id in visible_ids]
    return render(request, "followup/inbox.html", {"items": items})


def _document_rows(subject, user):
    rows = []
    links = SubjectDocumentLink.objects.filter(subject=subject).select_related(
        "document__doc_type").order_by("-id")
    for ln in links:
        doc = ln.document
        if not PermissionService.can_view_document(user, doc):
            continue
        ver = doc.versions.order_by("-version_number").first()
        files = list(ver.attachments.all()) if ver else []
        rows.append({"doc": doc, "ver": ver, "files": files})
    return rows


def _doc_files(user, doc):
    """ملفات آخر إصدار للمستند (للمعاينة المصغّرة في الخط الزمني)، بشرط صلاحية الاطلاع على المستند."""
    if not PermissionService.can_view_document(user, doc):
        return []
    ver = doc.versions.order_by("-version_number").first()
    if not ver:
        return []
    return [{"url": reverse("documents:attachment_download", args=[a.id]), "name": a.original_filename} for a in ver.attachments.all()[:3]]


def _timeline(request, subject):
    from subjects.views import subject_timeline_json
    resp = subject_timeline_json(request, subject.id)
    try:
        evs = list(reversed(json.loads(resp.content)["events"]))
        for e in evs:
            w = e.get("what", "")
            e["kind"] = ("doc" if ("مستند" in w or "مرفق" in w or e.get("files")) else
                         "ref" if any(k in w for k in ("إحال", "استلم", "أنهى خطوت", "رُفض", "اطّلع", "سحب")) else "status")
    except (ValueError, KeyError):
        evs = []
    from audit.models import ActivityLog
    logs = list(ActivityLog.objects.filter(subject=subject).filter(
        Q(action_type__in=["SUBJECT_CLOSED", "SUBJECT_REOPENED", "SUBJECT_UPDATED"])
        | Q(action_type="SUBJECT_STATUS_CHANGED", description__contains=MANUAL_TAG))
                .select_related("actor_user").order_by("created_at"))
    last_close = max((lg.id for lg in logs if lg.action_type == "SUBJECT_CLOSED"), default=None)
    for lg in logs:
        who = (lg.actor_user.get_full_name() or lg.actor_user.username) if lg.actor_user else "—"
        if lg.action_type == "SUBJECT_STATUS_CHANGED":
            evs.append({"at": timezone.localtime(lg.created_at).strftime("%Y-%m-%d %H:%M"), "who": who, "role": "",
                        "what": "تغيير الحالة", "notes": lg.description.split(MANUAL_TAG, 1)[1].strip(), "files": [], "kind": "status"})
            continue
        if lg.action_type == "SUBJECT_UPDATED":
            labels = {"title": "العنوان", "description": "الوصف", "keywords": "الكلمات المفتاحية"}
            ch = (lg.metadata_json or {}).get("changes") or {}
            txt = "؛ ".join(f"{labels.get(k, k)}: {(v[0] or '—')} ← {(v[1] or '—')}" for k, v in ch.items() if isinstance(v, (list, tuple)) and len(v) == 2)
            evs.append({"at": timezone.localtime(lg.created_at).strftime("%Y-%m-%d %H:%M"), "who": who, "role": "",
                        "what": "تعديل بيانات الموضوع", "notes": txt or (lg.description or ""), "files": [], "kind": "status"})
            continue
        closed = lg.action_type == "SUBJECT_CLOSED"
        notes = lg.description or ""
        if closed and lg.id == last_close and subject.closure_outcome:
            notes = f"النتيجة: {subject.closure_outcome}. {notes}"
        evs.append({"at": timezone.localtime(lg.created_at).strftime("%Y-%m-%d %H:%M"), "who": who, "role": "",
                    "what": "إغلاق الموضوع" if closed else "إعادة فتح الموضوع", "notes": notes, "files": [], "kind": "status"})
    for ln in SubjectDocumentLink.objects.filter(subject=subject).select_related("document", "linked_by"):
        evs.append({"at": timezone.localtime(ln.linked_at).strftime("%Y-%m-%d %H:%M"),
                    "who": (ln.linked_by.get_full_name() or ln.linked_by.username) if ln.linked_by else "—", "role": "",
                    "what": f"ربط المستند ({ln.document.internal_number})", "notes": ln.document.title, "files": _doc_files(request.user, ln.document), "kind": "doc"})
    evs.sort(key=lambda e: e["at"], reverse=True)
    return evs


MANUAL_TAG = "تغيير يدوي:"
# حالات يجوز تغييرها يدويا من الشريط. الباقي له مساره الخاص (لجنة/قرار/توزيع/تعليق) أو حوار (إغلاق/إعادة فتح).
MANUAL_TARGETS = [S.UNDER_REVIEW, S.IN_PROGRESS, S.AWAITING_APPROVAL, S.COMPLETED, S.REJECTED, S.CANCELLED]
TERMINAL_TARGETS = {S.COMPLETED, S.REJECTED, S.CANCELLED}


def _open_steps(subject):
    return ReferralRecipient.objects.filter(referral__subject=subject, is_active_step=True).exclude(
        referral__purpose=Referral.Purpose.FOR_INFO).count()


def _status_options(user, subject):
    """الحالات المتاحة للتغيير اليدوي: يتطلب حق التصرف في الموضوع، ضمن ALLOWED_TRANSITIONS، والإنهاء ممنوع مع وجود خطوات إحالة مفتوحة."""
    from subjects.services import ALLOWED_TRANSITIONS
    if subject.status in FINISHED or subject.status == S.SUSPENDED or not PermissionService.can_act_on_subject(user, subject):
        return []  # المعلّق يُستأنف بنموذج الاستيفاء فقط
    blocked = _open_steps(subject) > 0
    labels = dict(Subject.Status.choices)
    allowed = ALLOWED_TRANSITIONS.get(subject.status, set())
    return [{"code": c, "label": labels[c], "blocked": blocked and c in TERMINAL_TARGETS}
            for c in MANUAL_TARGETS if c in allowed and c != subject.status]


def _fmt_span(sec):
    m = int(sec // 60)
    if m < 1:
        return "أقل من دقيقة"
    if m < 60:
        return f"{m} د"
    h = m // 60
    if h < 24:
        return f"{h} س"
    return f"{h // 24} يوم"


def _status_steps(subject):
    """خطوات شريط الحالة: الحالات التي مر بها الموضوع فعلاً من SubjectStatusHistory مع المدة في كل حالة."""
    from subjects.models import SubjectStatusHistory
    hist = list(SubjectStatusHistory.objects.filter(subject=subject).order_by("changed_at"))
    now = timezone.now()
    segs = []
    cur, since = subject.status, subject.created_at
    if hist:
        if hist[0].from_status:
            cur = hist[0].from_status
        else:
            cur, since, hist = hist[0].to_status, hist[0].changed_at, hist[1:]
    for h in hist:
        segs.append((cur, (h.changed_at - since).total_seconds()))
        cur, since = h.to_status, h.changed_at
    segs.append((cur, (now - since).total_seconds()))
    order, secs = [], {}
    for st, sec in segs:
        if st not in secs:
            order.append(st)
        secs[st] = secs.get(st, 0) + max(sec, 0)
    labels = dict(Subject.Status.choices)
    steps = [{"code": st, "label": labels.get(st, st), "span": _fmt_span(secs[st]), "current": st == subject.status, "visited": True} for st in order]
    for st in (S.IN_PROGRESS, S.CLOSED):
        if st not in secs:
            steps.append({"code": st, "label": labels.get(st, st), "span": "", "current": False, "visited": False})
    cur_i = next((i for i, x in enumerate(steps) if x["current"]), 0)
    start = max(0, min(cur_i - 2, len(steps) - 4)) if len(steps) > 4 else 0
    return steps[start:start + 4], steps[:start] + steps[start + 4:]


@login_required
def subject_detail(request, subject_id):
    subject = get_object_or_404(
        Subject.objects.select_related("transaction_type", "sector", "org_unit", "confidentiality", "priority",
                                       "current_owner", "created_by"), id=subject_id)
    user = request.user
    if not PermissionService.can_view_subject(user, subject):
        raise PermissionDenied("غير مصرح لك بالوصول للموضوع.")
    rank = subject.confidentiality.rank
    can_act = PermissionService.can_act_on_subject(user, subject)
    finished = subject.status in FINISHED
    perm = lambda code: PermissionService.user_has_permission(
        user, code, sector=subject.sector, confidentiality_rank=rank, subject=subject)
    my_steps = list(_my_steps(user).filter(referral__subject=subject))
    refer_targets = []
    can_refer = False
    if can_act and not finished and perm("REFERRAL_CREATE"):
        try:
            refer_targets = list(PermissionService.get_allowed_referral_targets(user, subject))
            can_refer = bool(refer_targets)
        except Exception:
            can_refer = False
    can_close = (not finished) and can_act and (
        SubjectService.registrant_holds_unrouted(user, subject)
        or (AA.head_level(user) and perm("SUBJECT_CLOSE")))
    bucket_key, bucket_label = BUCKET_OF.get(subject.status, ("active", subject.get_status_display()))
    events = _timeline(request, subject)
    steps, steps_more = _status_steps(subject)
    status_options = _status_options(user, subject)
    from subjects.models import SubjectSuspension
    from core.models import SuspensionReason
    active_sus = SubjectSuspension.objects.filter(subject=subject, is_fulfilled=False).order_by("-id").first() if subject.status == S.SUSPENDED else None
    can_sus_perm = can_act and not finished and perm("SUBJECT_SUSPEND")
    from subjects.edit_rule import creator_only_edit_ok
    can_edit = bool(subject.status != S.CLOSED and creator_only_edit_ok(user, subject))
    ctx = {"can_edit": can_edit, "can_suspend": bool(can_sus_perm and subject.status != S.SUSPENDED and subject.status != S.CLOSED),
        "can_resume": bool(can_sus_perm and active_sus), "active_sus": active_sus,
        "suspension_reasons": SuspensionReason.objects.filter(is_active=True),
        "resume_choices": [(c, dict(Subject.Status.choices)[c]) for c in (S.IN_PROGRESS, S.UNDER_REVIEW, S.AWAITING_APPROVAL, S.AWAITING_COMMITTEE)],"status_options": status_options, "steps": steps, "steps_more": steps_more,
        "subject": subject, "holder": holder_label(subject), "bucket_label": bucket_label,
        "docs": _document_rows(subject, user), "events": events, "finished": finished,
        "referral_count": subject.referrals.count(),
        "n_doc": sum(e["kind"] == "doc" for e in events), "n_ref": sum(e["kind"] == "ref" for e in events),
        "n_status": sum(e["kind"] == "status" for e in events),
        "my_steps": my_steps, "refer_targets": refer_targets, "can_refer": can_refer,
        "purposes": Referral.Purpose.choices, "can_close": can_close,
        "can_upload": can_act and not finished and perm("DOCUMENT_CREATE"),
        "can_reopen": subject.status == S.CLOSED and __import__("subjects.edit_rule", fromlist=["x"]).reopen_rule_ok(user, subject),
        "doc_types": _doc_types(),
        "overdue": bool(subject.due_date and subject.due_date < timezone.localdate() and not finished),
    }
    return render(request, "followup/detail.html", ctx)


def _doc_types():
    from core.models import DocumentType
    return DocumentType.objects.filter(is_active=True)


def _back(subject_id):
    return redirect("followup:detail", subject_id=subject_id)


@login_required
@require_POST
def refer(request, subject_id):
    """إحالة: نفس دالة الإحالة الكاملة بنفس فحوصاتها (من يستطيع الإحالة ولمن)."""
    from workflow.views import referral_create
    post = request.POST.copy()
    post["next"] = reverse("followup:detail", args=[subject_id])
    post.setlist("target_user_ids", [post.get("target_user_id")] if post.get("target_user_id") else [])
    post["routing_mode"] = "TOGETHER"
    request.POST = post
    referral_create(request, subject_id)
    return _back(subject_id)


@login_required
@require_POST
def respond(request, recipient_id):
    """استلام / إنهاء الخطوة / رفض وإرجاع: نفس دالة الرد الكاملة."""
    from workflow.views import referral_respond
    rc = get_object_or_404(ReferralRecipient.objects.select_related("referral"), id=recipient_id)
    post = request.POST.copy()
    post["next"] = reverse("followup:detail", args=[rc.referral.subject_id])
    request.POST = post
    referral_respond(request, recipient_id)
    return redirect(post["next"])


DO_ACTIONS = {"upload_attachment", "close_subject", "reopen_subject", "suspend", "fulfill_suspension", "update_meta"}


@login_required
@require_POST
def subject_do(request, subject_id):
    """رفع مستند / إغلاق / إعادة فتح: تمرّ على نفس معالج الصفحة الكاملة بنفس فحوصاتها."""
    if request.POST.get("action") not in DO_ACTIONS:
        raise PermissionDenied("إجراء غير مسموح.")
    if request.POST.get("action") == "close_subject" and not request.POST.get("closure_outcome", "").strip():
        messages.error(request, "نتيجة الإغلاق إجبارية. اكتب النتيجة ثم أغلق الموضوع.")
        return _back(subject_id)
    from subjects.views import subject_detail as full_detail
    full_detail(request, subject_id)
    return _back(subject_id)


@login_required
def subject_new(request):
    if not PermissionService.can_register_subject(request.user):
        raise PermissionDenied("تسجيل الموضوعات للرؤساء وسكرتاريتهم فقط.")
    if request.method == "POST":
        from subjects.views import subject_create
        post = request.POST.copy()
        post["compose_mode"] = "document"
        post["status"] = S.NEW
        if post.get("direction") == "INT":
            # داخلي بلا اتجاه: نفس مسار الإنشاء العادي في النظام الكامل (بدون جهة)، ويأخذ الرقم INT
            post["direction"] = ""
            post.pop("wizard", None)
        conf = ConfidentialityLevel.objects.filter(is_active=True, overrides_hierarchy=False).order_by("rank").first()
        if conf and not post.get("confidentiality_id"):
            post["confidentiality_id"] = str(conf.id)
        request.POST = post
        resp = subject_create(request)
        m = re.match(r"^/subjects/(\d+)/", getattr(resp, "url", "") or "")
        if m:
            _refer_on_create(request, int(m.group(1)))
            return _back(int(m.group(1)))
        return redirect("followup:create")
    from subjects.views import _routing_tree
    from organization.models import Sector
    own = getattr(request.user, "current_unit", None)
    sector = (Sector.objects.filter(id=own.sector_id).first() if own else None) or Sector.objects.filter(is_active=True).first()
    conf = ConfidentialityLevel.objects.filter(is_active=True, overrides_hierarchy=False).order_by("rank").first()
    tree = _routing_tree(request.user, sector, conf) if (sector and conf) else []
    from subjects.views import _outgoing_unit_ids
    from organization.models import OrgUnit, ExternalEntity
    from django.utils import timezone
    return render(request, "followup/new.html", {
        "routing_tree": tree, "purposes": Referral.Purpose.choices,
        "outgoing_internal": OrgUnit.objects.filter(id__in=_outgoing_unit_ids(request.user)).order_by("code"),
        "external_entities": ExternalEntity.objects.filter(is_active=True),
        "start_dir": "OUT" if request.GET.get("dir") == "out" else "IN",
        "today": timezone.localdate().isoformat(),
    })


def _refer_on_create(request, subject_id):
    """إحالة اختيارية أثناء التسجيل: نفس نطاق التوجيه ونفس خدمة الإحالة المستخدمة في إنشاء الموضوع بالنظام الكامل."""
    from django.core.exceptions import ValidationError
    from subjects.views import _routing_scope
    from workflow.services import WorkflowEngineService
    from accounts.models import User
    from organization.models import OrgUnit
    ids = lambda k: [int(x) for x in request.POST.getlist(k) if str(x).isdigit()]
    uids, unit_ids = ids("route_user_ids"), ids("route_unit_ids")
    if not (uids or unit_ids):
        return
    subject = get_object_or_404(Subject, id=subject_id)
    purpose = request.POST.get("route_purpose") or Referral.Purpose.FOR_EXECUTION
    if purpose not in dict(Referral.Purpose.choices):
        purpose = Referral.Purpose.FOR_EXECUTION
    ok_users, ok_units, _root = _routing_scope(request.user, subject.sector, subject.confidentiality)
    if set(uids) - ok_users or set(unit_ids) - ok_units:
        messages.error(request, "الإحالة مسموحة فقط لمن هم تحت سلطتك. تم إنشاء الموضوع بدون إحالة.")
        return
    users = list(User.objects.filter(id__in=uids, is_active=True))
    units = list(OrgUnit.objects.filter(id__in=unit_ids, is_active=True))
    try:
        WorkflowEngineService.create_referral(
            subject=subject, referred_by=request.user,
            routing_mode=Referral.RoutingMode.PARALLEL if (len(users) + len(units)) > 1 else Referral.RoutingMode.DIRECT,
            purpose=purpose, notes=(request.POST.get("route_notes") or "").strip() or subject.title,
            target_users=users or None, target_units=units or None, due_date=subject.due_date, skip_sla_due=True,
        )
        messages.success(request, "تمت الإحالة.")
    except ValidationError as exc:
        messages.warning(request, f"تم إنشاء الموضوع ولكن تعذرت الإحالة: {'; '.join(exc.messages)}")


@login_required
def report(request):
    """تقرير الموضوعات حسب الحالة، ونتيجة ومبرر الإغلاق للمغلقة."""
    qs = _base_qs(request.user)
    g = request.GET
    d_from, d_to = g.get("date_from") or "", g.get("date_to") or ""
    try:
        if d_from:
            qs = qs.filter(created_at__date__gte=date.fromisoformat(d_from))
        if d_to:
            qs = qs.filter(created_at__date__lte=date.fromisoformat(d_to))
    except ValueError:
        messages.error(request, "تاريخ غير صحيح.")
    f_sector = g.get("sector") or ""
    if f_sector.isdigit():
        qs = qs.filter(sector_id=f_sector)
    f_bucket = g.get("bucket") or ""
    subjects = list(qs.order_by("-created_at"))
    counts = Counter(BUCKET_OF.get(s.status, ("active", ""))[0] for s in subjects)
    if f_bucket:
        subjects = [s for s in subjects if BUCKET_OF.get(s.status, ("active", ""))[0] == f_bucket]
    f_who = (g.get("who") or "").strip()
    rows = []
    for s in subjects:
        key, label = BUCKET_OF.get(s.status, ("active", s.get_status_display()))
        who = holder_label(s)
        if f_who and f_who not in who:
            continue
        outcome = notes = ""
        if key == "closed":
            outcome = s.closure_outcome or s.get_status_display()
            notes = s.closure_notes
        rows.append({
            "s": s, "status": s.get_status_display(), "tone": BUCKET_TONE[key], "who": who,
            "unit": f"{s.sector.name} — {s.org_unit.name}", "closed_at": s.closed_at,
            "outcome": outcome, "notes": notes,
        })
    outcomes = Counter(r["outcome"] for r in rows if r["outcome"])
    if g.get("export") == "xlsx":
        return _report_xlsx(rows)
    from organization.models import Sector
    ctx = {
        "rows": rows, "buckets": [(k, l, counts.get(k, 0)) for k, l, _s in BUCKETS],
        "outcomes": outcomes.most_common(), "sectors": Sector.objects.filter(is_active=True),
        "q": {"date_from": d_from, "date_to": d_to, "sector": f_sector, "bucket": f_bucket, "who": f_who},
        "export_qs": request.GET.urlencode(),
    }
    return render(request, "followup/report.html", ctx)


def _report_xlsx(rows):
    from io import BytesIO
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.sheet_view.rightToLeft = True
    ws.append(["الرقم", "الاتجاه", "الرقم الورقي", "مقدم الطلب", "الموضوع", "الحالة", "القطاع / الوحدة", "عند مين", "تاريخ الإغلاق", "نتيجة الإغلاق", "مبرر الإغلاق"])
    for r in rows:
        ws.append([r["s"].internal_number, {"IN": "وارد", "OUT": "صادر"}.get(r["s"].direction, "داخلي"), r["s"].paper_number, r["s"].applicant_name, r["s"].title, r["status"], r["unit"], r["who"],
                   timezone.localtime(r["closed_at"]).strftime("%Y-%m-%d") if r["closed_at"] else "",
                   r["outcome"], r["notes"]])
    buf = BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="followup_report.xlsx"'
    return resp


@login_required
def subject_pdf(request, subject_id):
    """تصدير PDF عربي (RTL بخط مضمّن). فحص الصلاحية نفسه المستخدم في النظام الكامل."""
    from core.pdf_utils import pdf_http_response
    from audit.services import AuditService
    from .pdf import build_subject_pdf
    subject = get_object_or_404(Subject.objects.select_related(
        "transaction_type", "sector", "org_unit", "confidentiality", "priority", "current_owner", "created_by",
        "origin_unit", "origin_external"), id=subject_id)
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بتصدير هذا الموضوع.")
    d = {"IN": "وارد", "OUT": "صادر"}.get(subject.direction, "داخلي")
    party = subject.origin_unit.name if subject.origin_unit else (subject.origin_external.name if subject.origin_external else "")
    meta = [
        ("الرقم الداخلي", subject.internal_number), ("الحالة", subject.get_status_display()),
        ("الاتجاه", d), (("الصادر إلى" if subject.direction == "OUT" else "الوارد من"), party),
        (subject.paper_number_label, subject.paper_number), ("مقدم الطلب / المعني", subject.applicant_name),
        ("نوع المعاملة", subject.transaction_type.name), ("الأولوية / السرية", f"{subject.priority.name} / {subject.confidentiality.name}"),
        ("عند مين الآن", holder_label(subject)), ("الاستحقاق", str(subject.due_date or "-")),
        ("القطاع / الوحدة", f"{subject.sector.name} - {subject.org_unit.name}"),
        ("تاريخ التسجيل", timezone.localtime(subject.created_at).strftime("%Y-%m-%d %H:%M")),
    ]
    if subject.status == S.CLOSED:
        meta += [("نتيجة الإغلاق", subject.closure_outcome), ("مبرر الإغلاق", subject.closure_notes)]
    events = _timeline(request, subject)
    docs = [f"{r['doc'].internal_number}: {r['doc'].title}" for r in _document_rows(subject, request.user)]
    sections = [
        ("الوصف", [subject.description or "-"]),
        ("المستندات", docs),
        ("سجل النشاط", [f"{e['at']} | {e['who']} | {e['what']}" + (f" | {e['notes']}" if e.get("notes") else "") for e in events]),
    ]
    pdf = build_subject_pdf(f"{subject.internal_number} - {subject.title}", meta, sections)
    try:
        AuditService.log_audit(actor=request.user, action="SUBJECT_EXPORT_PDF", model_name="Subject",
                               object_id=subject.id, after_state={"internal_number": subject.internal_number})
    except Exception:
        pass
    return pdf_http_response(pdf, f"subject_{subject.internal_number}.pdf", inline=request.GET.get("inline") == "1")


@login_required
@require_POST
def subject_status(request, subject_id):
    """تغيير الحالة من الشريط: نفس transition_subject (يتحقق من الانتقال، يكتب السجل والنشاط)، بعد فحص الصلاحية وخطوات الإحالة."""
    from django.core.exceptions import ValidationError
    from subjects.services import transition_subject
    subject = get_object_or_404(Subject, id=subject_id)
    user = request.user
    if not PermissionService.can_view_subject(user, subject):
        raise PermissionDenied("غير مصرح لك بالوصول للموضوع.")
    new = request.POST.get("status", "")
    opt = next((o for o in _status_options(user, subject) if o["code"] == new), None)
    if opt is None:
        messages.error(request, "لا يمكنك تغيير الحالة إلى هذه الحالة.")
        return _back(subject_id)
    if opt["blocked"]:
        messages.error(request, "توجد خطوات إحالة مفتوحة. أنهِها أو اسحبها أولا.")
        return _back(subject_id)
    old = subject.get_status_display()
    try:
        transition_subject(subject, new, user, f"{MANUAL_TAG} من {old} إلى {opt['label']}")
    except ValidationError as e:
        messages.error(request, "; ".join(e.messages))
        return _back(subject_id)
    messages.success(request, f"تم تغيير الحالة إلى {opt['label']}.")
    return _back(subject_id)
