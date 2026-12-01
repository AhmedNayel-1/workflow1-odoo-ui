from django.core.paginator import Paginator
from core.pagination import page_size
from django.db.models import Q
from django.contrib import messages
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from accounts.models import User
from accounts.services import PermissionService
from audit.services import AuditService
from committees.models import Committee, CommitteeAgendaItem
from core.models import (
    ConfidentialityLevel,
    DocumentType,
    MemoRecipientRef,
    MemoTypeRef,
    PriorityLevel,
    SuspensionReason,
    SystemSequence,
    TransactionType,
)
from core.pdf_utils import build_institutional_pdf_bytes, pdf_http_response
from decisions.models import Decision
from documents.models import Document, SubjectDocumentLink
from documents.services import DocumentService
from notifications.models import Notification
from notifications.services import NotificationService
from organization.models import ExternalEntity, OrgUnit, Sector
from workflow.models import Referral, ReferralRecipient, Task, WorkflowTemplateVersion
from subjects import action_access as AA
from workflow.services import WorkflowEngineService, apply_template
from core.models import MemoTypeRef
from .models import SubjectActionFile
from .models import SubjectAction, Annotation, NoticeRecord, OutgoingCorrespondence, Memo, Subject, SubjectAccessGrant, SubjectSuspension
from .guidance import build_subject_guidance
from .services import OptimisticLockError, SubjectService


def build_subject_cards(user, items):
    """يجهّز عناصر الموضوعات (إحالة المستخدم، الإجراء، آخر إجراء…) ويجمعها بحسب الحالة؛ تستعملها قائمة الموضوعات ومهامي."""
    items = list(items)
    for item in items:
        item.current_stage_label = SubjectService.get_current_stage_label(item)
    # الاستلام ثم الإجراء: أي إحالة نشطة موجّهة للمستخدم على كل موضوع معروض
    from django.db.models import Q as _Q
    from workflow.models import ReferralRecipient as _RR
    unit = getattr(user, "current_unit", None)
    mine_q = _Q(target_user=user)
    if unit is not None:
        mine_q |= _Q(target_unit=unit, target_user__isnull=True)
    recs = _RR.objects.filter(
        mine_q, referral__subject__in=[i.id for i in items], is_active_step=True,
        status__in=[_RR.RecipientStatus.PENDING, _RR.RecipientStatus.RECEIVED],
    ).exclude(referral__purpose="FOR_INFO").select_related("referral")
    rec_map = {}
    for r in recs:
        cur = rec_map.get(r.referral.subject_id)
        rank = (r.target_user_id is not None, r.status == _RR.RecipientStatus.PENDING)
        if cur is None or rank > (cur.target_user_id is not None, cur.status == _RR.RecipientStatus.PENDING):
            rec_map[r.referral.subject_id] = r
    info_map = set(_RR.objects.filter(
        mine_q, referral__subject__in=[i.id for i in items], referral__purpose="FOR_INFO",
        referral__is_withdrawn=False, status__in=[_RR.RecipientStatus.PENDING, _RR.RecipientStatus.RECEIVED],
    ).values_list("referral__subject_id", flat=True))
    from subjects import suspension as SU_
    try:
        SU_.send_due_reminders()
    except Exception:
        pass
    groups = {}
    for item in items:
        r = rec_map.get(item.id)
        item.rec_id = r.id if r else ""
        item.rec_pending = bool(r and r.status == _RR.RecipientStatus.PENDING)
        item.is_mine = bool(r)
        item.info_pending = item.id in info_map
        item.self_hold = (not r) and AA.owner_mode(user, item)
        item.returned = AA.returned_info(item) if item.self_hold else None
        item.ret_ack = bool(item.returned) and AA.returned_pending_ack(user, item) is None
        item.can_chain = bool((not r) and (not item.self_hold) and AA.chain_mode(user, item)["contribute"])
        item.sus_list = list(SU_.active_for(item))
        item.sus_tag = " · ".join(x.required_item for x in item.sus_list)[:80]

        item.can_manage_ref = bool(_manageable_recipients(user, item))
        last = item.actions.order_by("-created_at", "-id").first()
        item.last_action = last.label if last else ""
        groups.setdefault(item.status, []).append(item)
    status_labels = dict(Subject.Status.choices)
    return [{"label": status_labels.get(k, k), "items": v, "status": k} for k, v in groups.items()]


@never_cache
@login_required
def subject_list(request):
    """قائمة الموضوعات المصفاة بصلاحية المستخدم ودرجة السرية مع دعم التصفح بالصفحات."""
    qs = Subject.objects.select_related(
        "transaction_type", "sector", "org_unit", "confidentiality", "priority", "current_owner"
    ).prefetch_related("memos", "decisions", "referrals__recipients")
    status_filter = request.GET.get("status")
    sector_filter = request.GET.get("sector")
    if status_filter:
        qs = qs.filter(status=status_filter)
    if sector_filter:
        qs = qs.filter(sector_id=sector_filter)

    visible_subjects = PermissionService.filter_visible_subjects(qs, request.user)
    paginator = Paginator(visible_subjects, page_size(request))
    page_number = request.GET.get("page", 1)
    page_obj = paginator.get_page(page_number)
    sectors = Sector.objects.filter(is_active=True)
    can_create = PermissionService.can_register_subject(request.user)

    card_groups = build_subject_cards(request.user, page_obj.object_list)

    return render(
        request,
        "subjects/subject_list.html",
        {
            "subjects": page_obj.object_list,
            "page_obj": page_obj,
            "paginator": paginator,
            "total_count": paginator.count,
            "sectors": sectors,
            "status_choices": Subject.Status.choices,
            "status_filter": status_filter or "",
            "sector_filter": sector_filter or "",
            "can_create": can_create,
            "card_groups": card_groups,
        },
    )


def _routing_scope(user, sector, conf):
    """نطاق توجيه الوارد للأسفل فقط (الأشخاص والوحدات التابعون لسلطة المستخدم)."""
    own = getattr(user, "current_unit", None)
    probe = Subject(sector=sector, confidentiality=conf, org_unit=own, origin_type=Subject.OriginType.INTERNAL)
    return PermissionService.get_incoming_routing_scope(user, probe)


def _routing_tree(user, sector, conf):
    """شجرة التوجيه: وحدات تحت سلطة المستخدم، وتحت كل وحدة موظفوها المسموح التوجيه إليهم."""
    user_ids, unit_ids, root = _routing_scope(user, sector, conf)
    if not user_ids and not unit_ids:
        return []
    users = list(User.objects.filter(id__in=user_ids).select_related("employee__current_unit"))
    by_unit = {}
    for u in users:
        by_unit.setdefault(u.employee.current_unit_id, []).append(u)
    shown = set(unit_ids) | set(by_unit)
    units = {x.id: x for x in OrgUnit.objects.filter(id__in=set(shown) | ({root.id} if root else set())).select_related("unit_type")}
    # أضف الأسلاف الظاهرة حتى لا تنكسر الشجرة
    for uid in list(shown):
        cur = units[uid].parent_id if uid in units else None
        while cur and root and cur != root.id and cur not in shown:
            o = OrgUnit.objects.filter(id=cur).first()
            if not o:
                break
            units[o.id] = o
            shown.add(o.id)
            cur = o.parent_id
    def node(uid):
        un = units[uid]
        return {
            "unit": un,
            "selectable": uid in unit_ids,
            "users": sorted(by_unit.get(uid, []), key=lambda x: x.get_full_name() or x.username),
            "children": [node(c) for c in sorted((i for i in shown if i in units and units[i].parent_id == uid), key=lambda i: units[i].name)],
        }
    if root and root.id in units:
        n = node(root.id)
        # الجذر هو وحدة المستخدم نفسه: نعرض أبناءه ومستخدميه المسموحين مباشرة
        return [{"unit": None, "selectable": False, "users": n["users"], "children": n["children"]}] if n["users"] else n["children"]
    roots = [i for i in shown if i in units and (units[i].parent_id not in shown)]
    return [node(i) for i in sorted(roots, key=lambda i: units[i].name)]


def _outgoing_unit_ids(user):
    """الوحدات المسموح بها كجهة (وارد منها أو صادر إليها): كل الوحدات النشطة عدا وحدة المستخدم وما تحتها."""
    own = getattr(user, "current_unit", None)
    rows = list(OrgUnit.objects.filter(is_active=True).values_list("id", "parent_id"))
    if not own:
        return {i for i, _ in rows}
    kids = {}
    for i, pid in rows:
        kids.setdefault(pid, []).append(i)
    banned, stack = {own.id}, [own.id]
    while stack:
        for c in kids.get(stack.pop(), []):
            if c not in banned:
                banned.add(c); stack.append(c)
    return {i for i, _ in rows} - banned


@login_required
def subject_create(request):
    """إنشاء موضوع جديد أو إرسال رسالة داخلية ثنائية الوضع."""
    if not PermissionService.can_register_subject(request.user):
        raise PermissionDenied("تسجيل الموضوعات للرؤساء وسكرتاريتهم فقط.")

    if request.method == "POST":
        compose_mode = request.POST.get("compose_mode", "document").strip()
        title = request.POST.get("title", "").strip()
        if not title:
            messages.error(request, "عنوان الموضوع أو الرسالة مطلوب.")
            return redirect("subjects:subject_create")

        if request.POST.get("status", Subject.Status.INCOMING) not in (Subject.Status.NEW, Subject.Status.INCOMING):
            messages.error(request, "حالة الموضوع عند الإنشاء يجب أن تكون جديد أو وارد فقط.")
            return redirect("subjects:subject_create")

        if request.POST.get("direction") == "OUT" and compose_mode != "message" and request.POST.get("wizard") != "1" and not request.POST.get("external_source", "").strip():
            messages.error(request, "اكتب الجهة الموجّه إليها المراسلة الصادرة.")
            return redirect("subjects:subject_create")

        wizard = request.POST.get("wizard") == "1" and compose_mode != "message"
        is_out_wiz = wizard and request.POST.get("direction") == "OUT"
        sent_date = None
        origin_type = origin_unit = origin_external = None
        received_date = None
        route_user_ids = [int(x) for x in request.POST.getlist("route_user_ids") if str(x).isdigit()]
        route_unit_ids = [int(x) for x in request.POST.getlist("route_unit_ids") if str(x).isdigit()]
        if wizard:
            origin_type = request.POST.get("origin_type", "")
            if origin_type == Subject.OriginType.INTERNAL:
                origin_unit = OrgUnit.objects.filter(id=request.POST.get("origin_unit_id") or 0, is_active=True).first()
            elif origin_type == Subject.OriginType.EXTERNAL:
                origin_external = ExternalEntity.objects.filter(id=request.POST.get("origin_external_id") or 0, is_active=True).first()
            if not (origin_unit or origin_external):
                messages.error(request, "اختر الجهة من القائمة (داخلية أو خارجية).")
                return redirect("subjects:subject_create")
            if origin_unit and origin_unit.id not in _outgoing_unit_ids(request.user):
                messages.error(request, ("الصادر يُوجَّه لجهة أعلى أو موازية أو خارجية فقط، وليس لجهة تابعة لك. لم يُحفظ." if is_out_wiz else "الوارد من جهة داخلية يكون من جهة أعلى أو موازية أو من قطاع آخر، وليس من جهة تابعة لك. لم يُحفظ."))
                return redirect("subjects:subject_create")
            if not request.POST.get("transaction_type_id"):
                messages.error(request, "اختر نوع المعاملة.")
                return redirect("subjects:subject_create")
            if not request.POST.get("confidentiality_id") or not request.POST.get("priority_id"):
                messages.error(request, "اختر درجة السرية والأهمية.")
                return redirect("subjects:subject_create")
            from datetime import date as _date
            try:
                if is_out_wiz:
                    sent_date = _date.fromisoformat(request.POST.get("sent_date") or "") if request.POST.get("sent_date") else timezone.localdate()
                    received_date = None
                else:
                    received_date = _date.fromisoformat(request.POST.get("received_date") or "") if request.POST.get("received_date") else timezone.localdate()
            except ValueError:
                messages.error(request, "التاريخ غير صحيح.")
                return redirect("subjects:subject_create")

        _due_raw = request.POST.get("due_date") or ""
        if _due_raw:
            from datetime import date as _dd
            try:
                if _dd.fromisoformat(_due_raw) < timezone.localdate():
                    messages.error(request, "لا يمكن اختيار تاريخ استحقاق في يوم سابق.")
                    return redirect("subjects:subject_create")
            except ValueError:
                messages.error(request, "تاريخ الاستحقاق غير صحيح.")
                return redirect("subjects:subject_create")

        tx_id = request.POST.get("transaction_type_id")
        sector_id = request.POST.get("sector_id")
        org_unit_id = request.POST.get("org_unit_id")
        conf_id = request.POST.get("confidentiality_id")
        prio_id = request.POST.get("priority_id")

        if compose_mode == "message":
            emp_unit = getattr(getattr(request.user, "employee", None), "current_unit", None)
            tx_type = TransactionType.objects.filter(id=tx_id, is_active=True).first() if tx_id else TransactionType.objects.filter(is_active=True).first()
            org_unit = (OrgUnit.objects.filter(id=org_unit_id, is_active=True).first() if org_unit_id else emp_unit) or OrgUnit.objects.filter(is_active=True).first()
            sector = (Sector.objects.filter(id=sector_id, is_active=True).first() if sector_id else (org_unit.sector if org_unit else None)) or Sector.objects.filter(is_active=True).first()
            conf = ConfidentialityLevel.objects.filter(id=conf_id, is_active=True).first() if conf_id else ConfidentialityLevel.objects.order_by("rank").first()
            prio = PriorityLevel.objects.filter(id=prio_id, is_active=True).first() if prio_id else PriorityLevel.objects.order_by("rank").first()
        else:
            tx_type = get_object_or_404(TransactionType, id=tx_id)
            sector = get_object_or_404(Sector, id=sector_id)
            org_unit = get_object_or_404(OrgUnit, id=org_unit_id)
            conf = get_object_or_404(ConfidentialityLevel, id=conf_id)
            prio = get_object_or_404(PriorityLevel, id=prio_id)

        if not PermissionService.user_has_permission(
            request.user, "SUBJECT_CREATE", sector=sector, confidentiality_rank=conf.rank
        ):
            raise PermissionDenied("ليس لديك صلاحية إنشاء موضوع في هذا القطاع أو بهذا المستوى من السرية.")
        route_users = route_units = []
        if wizard and not is_out_wiz and (route_user_ids or route_unit_ids):
            ok_users, ok_units, _root = _routing_scope(request.user, sector, conf)
            if set(route_user_ids) - ok_users or set(route_unit_ids) - ok_units:
                messages.error(request, "التوجيه مسموح فقط لمن هم تحت سلطتك. لم يُحفظ الموضوع.")
                return redirect("subjects:subject_create")
            route_users = list(User.objects.filter(id__in=route_user_ids, is_active=True))
            route_units = list(OrgUnit.objects.filter(id__in=route_unit_ids, is_active=True))
        owner_id = request.POST.get("current_owner_id")
        owner = get_object_or_404(User, id=owner_id) if owner_id else request.user

        # في وضع الرسالة، تحديد أول مستلم من قائمة "إلى" كمالك حالي إذا لم يُختر مالك صريح
        to_user_ids = [int(x) for x in request.POST.getlist("to_user_ids") if str(x).isdigit()]
        cc_user_ids = [int(x) for x in request.POST.getlist("cc_user_ids") if str(x).isdigit()]
        bcc_user_ids = [int(x) for x in request.POST.getlist("bcc_user_ids") if str(x).isdigit()]
        to_unit_ids = [int(x) for x in request.POST.getlist("to_unit_ids") if str(x).isdigit()]

        if compose_mode == "message" and not owner_id and to_user_ids:
            first_to = User.objects.filter(id=to_user_ids[0], is_active=True).first()
            if first_to:
                owner = first_to

        subject = SubjectService.create_subject(
            title=title,
            description=request.POST.get("description", ""),
            transaction_type=tx_type,
            sector=sector,
            org_unit=org_unit,
            confidentiality=conf,
            priority=prio,
            created_by=request.user,
            current_owner=owner,
            applicant_name=request.POST.get("applicant_name", ""),
            external_source=(
                (origin_unit.name if origin_unit else origin_external.name) if wizard
                else request.POST.get("external_source", "") or ("مراسلة داخلية" if compose_mode == "message" else "")
            ),
            keywords=request.POST.get("keywords", ""),
            status=(Subject.Status.NEW if request.POST.get("direction") == "OUT" and compose_mode != "message" else request.POST.get("status", Subject.Status.INCOMING)),
            due_date=request.POST.get("due_date") or None,
            apply_sla_default=not wizard,
            origin_type=origin_type or "",
            origin_unit=origin_unit,
            origin_external=origin_external,
            incoming_number=request.POST.get("incoming_number", "").strip()[:60] if (wizard and not is_out_wiz) else "",
            received_date=received_date,
            direction=("OUT" if is_out_wiz else ("IN" if wizard else "")),
            outgoing_auto_number="",  # يُحدَّد من الرقم الداخلي (OUT-…) داخل الخدمة
            outgoing_paper_number=request.POST.get("outgoing_paper_number", "").strip()[:60] if is_out_wiz else "",
            sent_date=sent_date,
            signer_name=request.POST.get("signer_name", "").strip()[:180] if is_out_wiz else "",
        )

        # موضوع صادر: مراسلة لجهة محددة تطلب بياناً أو رداً؛ تُسجَّل كطلب بانتظار الرد (لا إرسال من النظام)
        if request.POST.get("direction") == "OUT" and compose_mode != "message":
            recipient = subject.external_source.strip() if wizard else request.POST.get("external_source", "").strip()
            oc = OutgoingCorrespondence.objects.create(
                subject=subject, kind=(OutgoingCorrespondence.Kind.RESPONSE if is_out_wiz else OutgoingCorrespondence.Kind.REQUEST), recipient_entity=recipient[:255],
                title=title[:255], notes=request.POST.get("description", "").strip(), recorded_by=request.user, is_origin=True,
                sent_at=(timezone.make_aware(timezone.datetime.combine(sent_date, timezone.datetime.min.time().replace(hour=12))) if is_out_wiz else None),
                sent_marked_by=(request.user if is_out_wiz else None),
            )
            AuditService.record_activity(
                subject=subject, action_type="OUTGOING_RECORDED", actor_user=request.user,
                description=(f"تسجيل صادر رقم {subject.outgoing_auto_number} إلى {oc.recipient_entity}: {oc.title}" if is_out_wiz else f"تجهيز مراسلة صادرة (لم يُسجَّل إرسالها) إلى {oc.recipient_entity}: {oc.title}"),
            )

        # رفع وربط المستندات المبدئية إن وُجدت أثناء الإنشاء
        uploaded_list = request.FILES.getlist("initial_attachment")
        if uploaded_list:
            doc_type_id = request.POST.get("initial_doc_type_id")
            chosen_doc_type = (
                DocumentType.objects.filter(id=doc_type_id, is_active=True).first()
                if doc_type_id
                else DocumentType.objects.filter(is_active=True).first()
            )
            if chosen_doc_type:
                try:
                    DocumentService.register_document(
                        title=request.POST.get("initial_doc_title", "").strip() or uploaded_list[0].name,
                        doc_type=chosen_doc_type,
                        confidentiality=conf,
                        created_by=request.user,
                        summary=subject.description or subject.title,
                        subject=subject,
                        uploaded_files=uploaded_list,
                    )
                except ValidationError as exc:
                    messages.warning(request, f"تم إنشاء الموضوع ولكن تعذر حفظ المرفق: {exc}")

        if compose_mode == "message":
            to_users = list(User.objects.filter(id__in=to_user_ids, is_active=True))
            to_units = list(OrgUnit.objects.filter(id__in=to_unit_ids, is_active=True))
            cc_users = list(User.objects.filter(id__in=cc_user_ids, is_active=True))
            bcc_users = list(User.objects.filter(id__in=bcc_user_ids, is_active=True))
            if to_users or to_units:
                try:
                    WorkflowEngineService.create_referral(
                        subject=subject,
                        referred_by=request.user,
                        routing_mode=Referral.RoutingMode.PARALLEL if (len(to_users) + len(to_units) > 1) else Referral.RoutingMode.DIRECT,
                        purpose=Referral.Purpose.FOR_EXECUTION,
                        notes=request.POST.get("description", "").strip() or title,
                        target_users=to_users or None,
                        target_units=to_units or None,
                        enforce_hierarchy=False,
                    )
                except ValidationError:
                    pass
            info_users = [u for u in (cc_users + bcc_users) if u not in to_users]
            if info_users:
                try:
                    WorkflowEngineService.create_referral(
                        subject=subject,
                        referred_by=request.user,
                        routing_mode=Referral.RoutingMode.PARALLEL,
                        purpose=Referral.Purpose.FOR_INFO,
                        notes="نسخة للاطلاع والعلم",
                        target_users=info_users,
                        enforce_hierarchy=False,
                    )
                except ValidationError:
                    pass
        elif wizard:
            if route_users or route_units:
                try:
                    WorkflowEngineService.create_referral(
                        subject=subject,
                        referred_by=request.user,
                        routing_mode=Referral.RoutingMode.PARALLEL if (len(route_users) + len(route_units)) > 1 else Referral.RoutingMode.DIRECT,
                        purpose=Referral.Purpose.FOR_EXECUTION,
                        notes=request.POST.get("sector_directive", "").strip() or request.POST.get("description", "").strip() or title,
                        target_users=route_users or None,
                        target_units=route_units or None,
                        due_date=subject.due_date,
                        skip_sla_due=True,
                    )
                except ValidationError as exc:
                    messages.warning(request, f"تم إنشاء الموضوع ولكن تعذر التوجيه: {'; '.join(exc.messages)}")
        else:
            # تسجيل توجيه رئيس القطاع المبدئي كإحالة مقفلة للاطلاع فقط إذا أُسند لمدير عام أو وُجد نص توجيه
            sector_directive = request.POST.get("sector_directive", "").strip()
            owner_roles = PermissionService.get_effective_role_codes(owner, sector=sector)
            if owner != request.user and (sector_directive or "GENERAL_MANAGER" in owner_roles):
                sector_head = (
                    User.objects.filter(
                        is_active=True,
                        role_assignments__is_active=True,
                        role_assignments__role__code="SECTOR_HEAD",
                        role_assignments__sector=sector,
                    ).first()
                    or request.user
                )
                try:
                    WorkflowEngineService.create_referral(
                        subject=subject,
                        referred_by=sector_head,
                        routing_mode=Referral.RoutingMode.DIRECT,
                        purpose=Referral.Purpose.FOR_EXECUTION,
                        notes=sector_directive or f"توجيه رئيس القطاع: يُحال إلى {owner} لاتخاذ اللازم وتوجيهه للقسم المختص.",
                        target_users=[owner],
                        enforce_hierarchy=False,
                    )
                except ValidationError:
                    pass

        # تطبيق قالب مسار العمل عند اختياره من نموذج الإنشاء
        tpl_version_id = request.POST.get("workflow_template_version_id")
        if tpl_version_id:
            tpl_version = WorkflowTemplateVersion.objects.filter(
                id=tpl_version_id, is_active=True, template__is_active=True
            ).first()
            if tpl_version:
                try:
                    apply_template(subject, tpl_version, request.user)
                except ValidationError as exc:
                    messages.warning(
                        request,
                        f"تم إنشاء الموضوع ولكن تعذر تطبيق قالب المسار: {'; '.join(exc.messages) if hasattr(exc, 'messages') else exc}",
                    )

        messages.success(request, f"تم {'إرسال الرسالة' if compose_mode == 'message' else 'إنشاء الموضوع'} بنجاح بالرقم الداخلي {subject.internal_number}.")
        return redirect("subjects:subject_detail", subject_id=subject.id)

    _own = getattr(request.user, "current_unit", None)
    _def_sector = Sector.objects.filter(id=_own.sector_id).first() if _own else None
    _def_sector = _def_sector or Sector.objects.filter(is_active=True).first()
    _conf_lo = ConfidentialityLevel.objects.filter(is_active=True).order_by("rank").first()
    return render(
        request,
        "subjects/subject_form.html",
        {
            "routing_tree": _routing_tree(request.user, _def_sector, _conf_lo) if (_def_sector and _conf_lo) else [],
            
            "outgoing_internal": OrgUnit.objects.filter(id__in=_outgoing_unit_ids(request.user)).order_by("code"),
            "start_dir": "OUT" if request.GET.get("dir") == "out" else "IN",
            "external_entities": ExternalEntity.objects.filter(is_active=True),
            "today": timezone.localdate().isoformat(),
            "transaction_types": TransactionType.objects.filter(is_active=True),
            "sectors": Sector.objects.filter(is_active=True),
            "org_units": OrgUnit.objects.filter(is_active=True).select_related("sector"),
            "confidentialities": ConfidentialityLevel.objects.filter(is_active=True),
            "priorities": PriorityLevel.objects.filter(is_active=True),
            "doc_types": DocumentType.objects.filter(is_active=True),
            "users": User.objects.filter(is_active=True),
            "template_versions": WorkflowTemplateVersion.objects.filter(
                is_active=True, template__is_active=True
            ).select_related("template", "template__transaction_type", "template__sector"),
        },
    )


@login_required
def subject_detail(request, subject_id: int):
    """
    صفحة تفاصيل الموضوع — سلسلة محادثة على نمط Gmail مع تجميع المرفقات حسب نوع المستند.
    """
    subject = get_object_or_404(
        Subject.objects.select_related(
            "transaction_type",
            "sector",
            "org_unit",
            "confidentiality",
            "priority",
            "current_owner",
            "created_by",
            "workflow_template_version__template",
        ),
        id=subject_id,
    )
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بالاطلاع على هذا الموضوع أو مستوى سريته.")

    if request.method == "GET":
        # تسجيل أول اطلاع للمحال إليه (لتتبع من استلم ومن اطّلع)
        _own_unit_id = getattr(request.user.current_unit, "id", None)
        _seen = ReferralRecipient.objects.filter(referral__subject=subject, viewed_at__isnull=True).filter(
            Q(target_user=request.user) | Q(target_user__isnull=True, target_unit_id=_own_unit_id) if _own_unit_id else Q(target_user=request.user)
        )
        _seen.update(viewed_at=timezone.now())

    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action in {"update_meta", "add_memo", "suspend", "fulfill_suspension", "close_subject", "add_annotation", "record_notice", "record_outgoing", "mark_outgoing_sent", "mark_outgoing_reply", "upload_attachment", "apply_template"} and not PermissionService.can_act_on_subject(request.user, subject) and not (action == "update_meta" and __import__("subjects.edit_rule", fromlist=["x"]).creator_only_edit_ok(request.user, subject)) and not (action == "fulfill_suspension" and __import__("subjects.edit_rule", fromlist=["x"]).resume_rule_ok(request.user, subject)):
                raise PermissionDenied("هذا الموضوع للاطلاع فقط في مستواك الحالي؛ لا يمكنك تعديل إجراءاته أو إحالات رئيس القطاع.")

            if action == "upload_attachment":
                if not PermissionService.user_has_permission(
                    request.user, "DOCUMENT_CREATE", sector=subject.sector, confidentiality_rank=subject.confidentiality.rank, subject=subject
                ):
                    raise PermissionDenied("ليس لديك صلاحية إرفاق مستندات.")
                uploaded_files = request.FILES.getlist("attachment_file")
                doc_type = (
                    DocumentType.objects.filter(id=request.POST.get("doc_type_id"), is_active=True).first()
                    or DocumentType.objects.filter(is_active=True).first()
                )
                doc_title = request.POST.get("doc_title", "").strip() or (uploaded_files[0].name if uploaded_files else "")
                if not doc_title:
                    raise ValidationError("عنوان المستند أو اختيار الملف مطلوب.")
                if doc_type:
                    doc = DocumentService.register_document(
                        title=doc_title,
                        doc_type=doc_type,
                        confidentiality=subject.confidentiality,
                        created_by=request.user,
                        summary=request.POST.get("doc_summary", "").strip() or subject.title,
                        subject=subject,
                        is_primary_subject=False,
                        relation_type=SubjectDocumentLink.RelationType.SUPPORTING,
                        uploaded_files=uploaded_files,
                    )
                    AuditService.record_activity(
                        subject=subject,
                        action_type="DOCUMENT_ATTACHED",
                        actor_user=request.user,
                        description=f"تم رفع وإرفاق المستند ({doc.internal_number}) تحت تصنيف «{doc_type.name}» ({len(uploaded_files)} ملف).",
                        metadata={"action": "رفع مستند", "status": subject.get_status_display(), "status_code": subject.status, "document_number": doc.internal_number},
                    )
                    messages.success(request, f"تم رفع وإرفاق المستند ({doc.internal_number}) تحت تصنيف «{doc_type.name}» ({len(uploaded_files)} ملف).")

            elif action == "update_meta":
                from subjects.edit_rule import creator_only_edit_ok
                if not creator_only_edit_ok(request.user, subject):
                    raise PermissionDenied("ليس لديك صلاحية تعديل بيانات الموضوع.")
                try:
                    expected_version = int(request.POST.get("version_lock", "0"))
                except (TypeError, ValueError):
                    raise ValidationError("نسخة الموضوع غير صالحة. أعد تحميل الصفحة وحاول مرة أخرى.")
                new_title = request.POST.get("title", subject.title).strip()
                if not new_title:
                    raise ValidationError("عنوان الموضوع مطلوب.")
                SubjectService.update_subject_with_lock(
                    subject.id,
                    expected_version,
                    request.user,
                    title=new_title,
                    description=request.POST.get("description", subject.description),
                    keywords=request.POST.get("keywords", subject.keywords),
                )
                messages.success(request, "تم تحديث بيانات الموضوع.")

            elif action == "add_memo":
                if not PermissionService.user_has_permission(
                    request.user, "MEMO_CREATE", sector=subject.sector, confidentiality_rank=subject.confidentiality.rank, subject=subject
                ):
                    raise PermissionDenied("ليس لديك صلاحية إعداد مذكرة.")
                memo_type_value = request.POST.get("memo_type", Memo.MemoType.PRESENTATION).strip() or Memo.MemoType.PRESENTATION
                if memo_type_value not in Memo.MemoType.values and not MemoTypeRef.objects.filter(code=memo_type_value, is_active=True).exists():
                    raise ValidationError("نوع المذكرة غير صالح.")
                memo_title_value = request.POST.get("memo_title", "").strip()
                memo_body_value = request.POST.get("memo_body", "").strip()
                if not memo_title_value or not memo_body_value:
                    raise ValidationError("عنوان المذكرة ونصها مطلوبان.")
                memo_num = SystemSequence.next_number("MEMO", "MEM")
                directed_sel = request.POST.get("directed_to_select", "").strip()
                directed_custom = request.POST.get("directed_to_custom", "").strip()
                directed_legacy = request.POST.get("directed_to", "").strip()
                if directed_sel == "__CUSTOM__":
                    final_directed_to = directed_custom or directed_legacy or "غير محدد"
                else:
                    final_directed_to = directed_sel or directed_legacy or "رئيس مجلس الإدارة"

                memo = Memo.objects.create(
                    subject=subject,
                    memo_number=memo_num,
                    memo_type=memo_type_value,
                    title=memo_title_value,
                    directed_to=final_directed_to,
                    body=memo_body_value,
                    status=Memo.MemoStatus.DRAFT,
                    author=request.user,
                )
                memo_file = request.FILES.get("memo_attachment")
                if memo_file is not None:
                    memo_doc_type = (
                        DocumentType.objects.filter(code="MEMO_DOC", is_active=True).first()
                        or DocumentType.objects.filter(is_active=True).first()
                    )
                    if memo_doc_type:
                        DocumentService.register_document(
                            title=f"مرفق المذكرة {memo.memo_number}: {memo.title}",
                            doc_type=memo_doc_type,
                            confidentiality=subject.confidentiality,
                            created_by=request.user,
                            summary=memo.body,
                            subject=subject,
                            is_primary_subject=False,
                            relation_type=SubjectDocumentLink.RelationType.SUPPORTING,
                            uploaded_file=memo_file,
                        )
                AuditService.record_activity(
                    subject=subject,
                    action_type="MEMO_CREATED",
                    actor_user=request.user,
                    description=f"تم إعداد {memo.get_memo_type_display()} رقم {memo.memo_number}: {memo.title}",
                    metadata={"action": "إعداد مذكرة العرض", "status": subject.get_status_display(), "status_code": subject.status, "memo_status": memo.get_status_display()},
                )
                # إشعار ذكي لرئيس القطاع / مدير العام بمذكرة الرد الجديدة
                notify_targets = set()
                if subject.created_by_id and subject.created_by_id != request.user.id:
                    notify_targets.add(subject.created_by)
                if subject.current_owner_id and subject.current_owner_id != request.user.id:
                    notify_targets.add(subject.current_owner)
                for tgt in notify_targets:
                    NotificationService.notify(
                        recipient=tgt,
                        subject=subject,
                        category=Notification.Category.REPLY_MEMO,
                        priority=getattr(subject.priority, "code", "NORMAL"),
                        title=f"مذكرة جديدة ({memo.memo_number}) على {subject.internal_number}",
                        message=f"أعد {request.user} {memo.get_memo_type_display()} موجهة إلى: {final_directed_to}",
                        link_url=f"/subjects/{subject.id}/",
                    )
                messages.success(request, f"تم حفظ المذكرة رقم {memo.memo_number}.")

            elif action == "approve_memo":
                if not PermissionService.user_has_permission(
                    request.user, "APPROVAL_GRANT", sector=subject.sector, confidentiality_rank=subject.confidentiality.rank, subject=subject
                ):
                    raise PermissionDenied("ليس لديك صلاحية اعتماد المذكرة.")
                memo = get_object_or_404(Memo, id=request.POST.get("memo_id"), subject=subject)
                if memo.status == Memo.MemoStatus.APPROVED:
                    raise ValidationError("المذكرة معتمدة بالفعل.")
                memo.status = Memo.MemoStatus.APPROVED
                memo.approved_by = request.user
                memo.save(update_fields=["status", "approved_by", "updated_at"])
                AuditService.record_activity(
                    subject=subject,
                    action_type="MEMO_APPROVED",
                    actor_user=request.user,
                    description=f"تم اعتماد المذكرة رقم {memo.memo_number}",
                    metadata={"action": "اعتماد مذكرة العرض", "status": subject.get_status_display(), "status_code": subject.status, "memo_status": memo.get_status_display()},
                )
                notify_targets = {}
                if memo.author_id and memo.author_id != request.user.id:
                    notify_targets[memo.author_id] = memo.author
                if subject.current_owner_id and subject.current_owner_id not in (request.user.id, memo.author_id):
                    notify_targets[subject.current_owner_id] = subject.current_owner
                for target in notify_targets.values():
                    NotificationService.notify(
                        recipient=target,
                        subject=subject,
                        category=Notification.Category.DECISION_TASK,
                        priority=getattr(subject.priority, "code", "NORMAL"),
                        title=f"اكتملت مذكرة العرض {memo.memo_number}",
                        message=f"اعتمد {request.user} المذكرة «{memo.title}» على الموضوع {subject.internal_number}. المرحلة الحالية: {subject.get_status_display()}.",
                        link_url=f"/subjects/{subject.id}/",
                    )
                messages.success(request, "تم اعتماد المذكرة بنجاح.")

            elif action == "add_annotation":
                if not PermissionService.user_has_permission(
                    request.user, "ANNOTATION_CREATE", sector=subject.sector, confidentiality_rank=subject.confidentiality.rank, subject=subject
                ):
                    raise PermissionDenied("ليس لديك صلاحية تسجيل تأشيرة إدارية.")
                doc_id = request.POST.get("document_id") or None
                unit_id = request.POST.get("assigned_unit_id") or None
                ann = Annotation.objects.create(
                    subject=subject,
                    document_id=doc_id,
                    author=request.user,
                    recorded_by=request.user,
                    annotation_text=request.POST.get("annotation_text", "").strip(),
                    required_action=request.POST.get("required_action", "").strip(),
                    assigned_unit_id=unit_id,
                    outcome=(request.POST.get("outcome") if request.POST.get("outcome") in Annotation.Outcome.values else ""),
                    outcome_other=request.POST.get("outcome_other", "").strip()[:255],
                )
                AuditService.record_activity(
                    subject=subject,
                    action_type="ANNOTATION_ADDED",
                    actor_user=request.user,
                    description=f"تأشيرة إدارية: {ann.annotation_text[:120]} — الإجراء المطلوب: {ann.required_action}",
                )
                messages.success(request, "تم تسجيل التأشيرة الإدارية.")

            elif action == "record_notice":
                # تسجيل إخطار تم فعلاً. لا صلاحية جديدة: يكفي أن يكون المستخدم ممن يعملون على الموضوع ويملك صلاحية العمل عليه.
                from django.utils import timezone as _tz
                recipient = request.POST.get("recipient_name", "").strip()
                method = request.POST.get("method", "")
                if not recipient or method not in NoticeRecord.Method.values:
                    raise ValidationError("اكتب اسم المُخطَر واختر وسيلة الإخطار.")
                ann_id = request.POST.get("annotation_id") or None
                ann_obj = Annotation.objects.filter(id=ann_id, subject=subject).first() if ann_id else None
                rec = NoticeRecord.objects.create(
                    subject=subject, annotation=ann_obj, recipient_name=recipient[:255], method=method,
                    method_other=request.POST.get("method_other", "").strip()[:120],
                    notes=request.POST.get("notes", "").strip(), notified_at=_tz.now(), recorded_by=request.user,
                )
                AuditService.record_activity(
                    subject=subject,
                    action_type="NOTICE_RECORDED",
                    actor_user=request.user,
                    description=f"تسجيل إخطار ({rec.get_method_display()}) للمُخطَر: {rec.recipient_name}",
                )
                messages.success(request, "تم تسجيل الإخطار.")

            elif action == "record_outgoing":
                # يوثق مراسلة صادرة تمت فعلاً؛ لا إرسال من النظام ولا موعد ولا إغلاق تلقائي.
                kind = request.POST.get("kind", "")
                if kind not in OutgoingCorrespondence.Kind.values:
                    raise ValidationError("اختر نوع المراسلة الصادرة.")
                entity = request.POST.get("recipient_entity", "").strip()
                title = request.POST.get("title", "").strip()
                parent = None
                if kind == "RESPONSE" and OutgoingCorrespondence.objects.filter(subject=subject, is_origin=True).exists():
                    raise ValidationError("الرد الصادر يخص موضوعاً بدأ بطلب وارد؛ هذا الموضوع بدأ بمراسلة صادرة ولا يوجد طلب وارد للرد عليه.")
                if kind == "FOLLOWUP":
                    parent = OutgoingCorrespondence.objects.filter(id=request.POST.get("parent_id") or 0, subject=subject, kind="REQUEST", sent_at__isnull=False).first()
                    if not parent:
                        raise ValidationError("الاستعجال يجب أن يرتبط بطلب صادر سبق تأكيد إرساله على نفس الموضوع.")
                    entity = entity or parent.recipient_entity
                    title = title or ("استعجال: " + parent.title)
                if not entity or not title:
                    raise ValidationError("اكتب الجهة وموضوع المراسلة.")
                oc = OutgoingCorrespondence.objects.create(
                    subject=subject, kind=kind, parent=parent, recipient_entity=entity[:255], title=title[:255],
                    notes=request.POST.get("notes", "").strip(), recorded_by=request.user,
                )
                sent_now = request.POST.get("sent_confirmed") == "1"
                if sent_now:
                    oc.sent_at = timezone.now(); oc.sent_marked_by = request.user
                    oc.save(update_fields=["sent_at", "sent_marked_by"])
                AuditService.record_activity(
                    subject=subject, action_type="OUTGOING_RECORDED", actor_user=request.user,
                    description=f"{'تسجيل مراسلة صادرة تم إرسالها' if sent_now else 'تجهيز مراسلة صادرة (لم يُسجَّل إرسالها)'} ({oc.get_kind_display()}) إلى {oc.recipient_entity}: {oc.title}",
                )
                messages.success(request, "تم تسجيل المراسلة الصادرة كمرسلة." if sent_now else "تم حفظ المراسلة الصادرة كمسودة؛ سجّل الإرسال بعد إرسالها فعلاً.")

            elif action == "mark_outgoing_sent":
                oc = get_object_or_404(OutgoingCorrespondence, id=request.POST.get("outgoing_id") or 0, subject=subject)
                if oc.sent_at:
                    raise ValidationError("سبق تسجيل إرسال هذه المراسلة.")
                if request.POST.get("sent_confirmed") != "1":
                    raise ValidationError("أكّد أن المراسلة أُرسلت فعلاً قبل تسجيل الإرسال.")
                oc.sent_at = timezone.now(); oc.sent_marked_by = request.user
                oc.save(update_fields=["sent_at", "sent_marked_by"])
                AuditService.record_activity(
                    subject=subject, action_type="OUTGOING_SENT_CONFIRMED", actor_user=request.user,
                    description=f"تأكيد إرسال المراسلة الصادرة ({oc.get_kind_display()}) إلى {oc.recipient_entity}: {oc.title}",
                )
                messages.success(request, "تم تسجيل الإرسال الفعلي للمراسلة.")

            elif action == "mark_outgoing_reply":
                oc = get_object_or_404(OutgoingCorrespondence, id=request.POST.get("outgoing_id") or 0, subject=subject, kind="REQUEST")
                if oc.reply_received_at:
                    raise ValidationError("تم تسجيل الرد على هذا الطلب بالفعل.")
                if not oc.sent_at:
                    raise ValidationError("لا يُسجَّل رد على مراسلة لم يُؤكَّد إرسالها.")
                from django.utils import timezone as _tz
                oc.reply_received_at = _tz.now(); oc.reply_marked_by = request.user
                oc.reply_notes = request.POST.get("reply_notes", "").strip()
                oc.save(update_fields=["reply_received_at", "reply_marked_by", "reply_notes"])
                AuditService.record_activity(
                    subject=subject, action_type="OUTGOING_REPLY_RECORDED", actor_user=request.user,
                    description=f"تسجيل ورود رد/استيفاء من {oc.recipient_entity} على: {oc.title}",
                )
                messages.success(request, "تم تسجيل الرد/الاستيفاء.")

            elif action == "suspend":
                if not PermissionService.user_has_permission(
                    request.user, "SUBJECT_SUSPEND", sector=subject.sector, confidentiality_rank=subject.confidentiality.rank, subject=subject
                ):
                    raise PermissionDenied("ليس لديك صلاحية تعليق الموضوع.")
                reason_ref_id = request.POST.get("reason_ref_id") or None
                reason_ref = SuspensionReason.objects.filter(id=reason_ref_id).first() if reason_ref_id else None
                _cid = request.POST.get("committee_id") or None
                _committee = Committee.objects.filter(id=_cid, is_active=True).first() if _cid else None
                SubjectService.suspend_subject(
                    subject=subject,
                    user=request.user,
                    committee=_committee,
                    reason_ref=reason_ref,
                    reason_details=request.POST.get("reason_details", "").strip(),
                    required_from=request.POST.get("required_from", "").strip(),
                    required_item=request.POST.get("required_item", "").strip(),
                    expected_follow_up_date=request.POST.get("expected_follow_up_date") or None,
                )
                messages.warning(request, "تم تعليق الموضوع لحين استيفاء المطلوب.")

            elif action == "fulfill_suspension":
                if not __import__("subjects.edit_rule", fromlist=["x"]).resume_rule_ok(request.user, subject):
                    raise PermissionDenied("الاستئناف للموظف صاحب الموضوع أو مشرفه أو مديره أو سكرتاريتهم.")
                suspension = get_object_or_404(SubjectSuspension, id=request.POST.get("suspension_id"), subject=subject)
                fulfillment_notes = request.POST.get("fulfillment_notes", "").strip() or "تم استيفاء المطلوب واستئناف العمل"
                resume_status = request.POST.get("resume_status") or Subject.Status.IN_PROGRESS
                fulfill_file = request.FILES.get("fulfillment_attachment")
                if fulfill_file is not None:
                    DocumentService.validate_uploaded_file(fulfill_file)
                SubjectService.fulfill_suspension(
                    suspension=suspension,
                    user=request.user,
                    fulfillment_notes=fulfillment_notes,
                    resume_status=resume_status,
                )
                if fulfill_file is not None:
                    doc_type_id = request.POST.get("fulfillment_doc_type_id")
                    chosen_doc_type = (
                        DocumentType.objects.filter(id=doc_type_id, is_active=True).first()
                        if doc_type_id
                        else DocumentType.objects.filter(is_active=True).first()
                    )
                    if chosen_doc_type:
                        DocumentService.register_document(
                            title=f"مستند استيفاء التعليق: {suspension.required_item}",
                            doc_type=chosen_doc_type,
                            confidentiality=subject.confidentiality,
                            created_by=request.user,
                            summary=fulfillment_notes,
                            subject=subject,
                            is_primary_subject=False,
                            relation_type=SubjectDocumentLink.RelationType.SUPPORTING,
                            uploaded_file=fulfill_file,
                        )
                messages.success(request, "تم تسجيل الاستيفاء" + (" وإرفاق المستند" if fulfill_file is not None else " (دون رفع ملف؛ الإرفاق اختياري)") + " واستئناف مسار الموضوع.")

            elif action == "close_subject":
                exceptional = request.POST.get("exceptional") == "on"
                SubjectService.close_subject(
                    subject=subject,
                    user=request.user,
                    closure_notes=request.POST.get("closure_notes", ""),
                    exceptional=exceptional,
                    outcome=request.POST.get("closure_outcome", ""),
                )
                messages.success(request, "تم إغلاق الموضوع وأرشفته رسمياً.")

            elif action == "reopen_subject":
                SubjectService.reopen_subject(
                    subject=subject,
                    user=request.user,
                    reason=request.POST.get("reopen_reason", ""),
                )
                messages.info(request, "تم إعادة فتح الموضوع مع الاحتفاظ بسجل الإغلاق السابق.")

            elif action == "grant_access":
                if not PermissionService.user_has_permission(
                    request.user, "PERMISSIONS_MANAGE", sector=subject.sector, confidentiality_rank=subject.confidentiality.rank, subject=subject
                ):
                    raise PermissionDenied("ليس لديك صلاحية تعديل استثناءات الوصول.")
                target_user = get_object_or_404(User, id=request.POST.get("target_user_id"))
                access_type = request.POST.get("access_type", SubjectAccessGrant.AccessType.GRANT)
                if access_type not in SubjectAccessGrant.AccessType.values:
                    raise ValidationError("نوع الاستثناء غير صالح.")
                access_reason = request.POST.get("access_reason", "").strip()
                if not access_reason:
                    raise ValidationError("سبب الاستثناء مطلوب.")
                previous_grant = SubjectAccessGrant.objects.filter(subject=subject, user=target_user).first()
                SubjectAccessGrant.objects.update_or_create(
                    subject=subject,
                    user=target_user,
                    defaults={
                        "access_type": access_type,
                        "granted_by": request.user,
                        "reason": access_reason,
                    },
                )
                AuditService.log_audit(
                    actor=request.user,
                    action="SUBJECT_ACCESS_GRANT",
                    model_name="SubjectAccessGrant",
                    object_id=subject.id,
                    before_state={"access_type": previous_grant.access_type, "reason": previous_grant.reason} if previous_grant else {},
                    after_state={"subject_id": subject.id, "target_user_id": target_user.id, "access_type": access_type, "reason": access_reason},
                    reason=access_reason,
                )
                messages.success(request, "تم تحديث استثناء الصلاحية للموضوع.")

            elif action == "apply_template":
                if not PermissionService.user_has_permission(
                    request.user, "REFERRAL_CREATE", sector=subject.sector, confidentiality_rank=subject.confidentiality.rank, subject=subject
                ):
                    raise PermissionDenied("ليس لديك صلاحية تطبيق قالب مسار عمل.")
                tpl_ver = WorkflowTemplateVersion.objects.filter(
                    id=request.POST.get("template_version_id"), is_active=True, template__is_active=True
                ).first()
                created_refs = apply_template(subject, tpl_ver, request.user)
                messages.success(request, f"تم تطبيق قالب مسار العمل وإنشاء {len(created_refs)} إحالة بنجاح.")

        except (ValidationError, OptimisticLockError) as exc:
            messages.error(request, "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc))

        return redirect("subjects:subject_detail", subject_id=subject.id)

    doc_links = list(
        SubjectDocumentLink.objects.filter(subject=subject)
        .select_related("document__doc_type", "document__confidentiality", "document__created_by")
        .prefetch_related("document__versions__attachments")
    )
    doc_links = [link for link in doc_links if PermissionService.can_view_document(request.user, link.document)]
    selected_doc_type = request.GET.get("doc_type", "").strip()

    # تجميع المرفقات حسب نوع المستند (doc_type)
    groups_map = {}
    for link in doc_links:
        dt = link.document.doc_type
        key = str(dt.id)
        if key not in groups_map:
            groups_map[key] = {"doc_type": dt, "links": [], "count": 0}
        groups_map[key]["links"].append(link)
        groups_map[key]["count"] += 1

    all_doc_groups = list(groups_map.values())
    filtered_doc_groups = (
        [g for g in all_doc_groups if str(g["doc_type"].id) == selected_doc_type]
        if selected_doc_type
        else all_doc_groups
    )

    referrals = list(
        Referral.objects.filter(subject=subject)
        .select_related("referred_by")
        .prefetch_related("recipients__target_user", "recipients__target_unit", "recipients__received_by")
        .order_by("created_at")
    )
    for ref_item in referrals:
        recs = list(ref_item.recipients.all())
        ref_item.can_withdraw = (
            not ref_item.is_completed
            and not ref_item.is_withdrawn
            and not any(
                r.received_at is not None
                or r.status
                in (
                    ReferralRecipient.RecipientStatus.RECEIVED,
                    ReferralRecipient.RecipientStatus.RESPONDED,
                    ReferralRecipient.RecipientStatus.VIEWED_ONLY,
                    ReferralRecipient.RecipientStatus.RETURNED,
                )
                for r in recs
            )
        )
    tasks = Task.objects.filter(subject=subject).select_related("assigned_to", "assigned_unit", "assigned_by")
    memos = list(Memo.objects.filter(subject=subject).select_related("author", "approved_by"))
    annotations = Annotation.objects.filter(subject=subject).select_related("author", "assigned_unit", "document")
    committee_items = CommitteeAgendaItem.objects.filter(subject=subject).select_related("meeting__committee")
    decisions = list(
        Decision.objects.filter(subject=subject).prefetch_related(
            "distributions__target_unit", "execution_items__assigned_unit", "execution_items__assigned_user"
        )
    )
    suspensions = list(
        SubjectSuspension.objects.filter(subject=subject).select_related("reason_ref", "suspended_by", "fulfilled_by")
    )
    active_suspension = next((item for item in suspensions if not item.is_fulfilled), None)
    activity_logs = subject.activity_logs.select_related("actor_user", "acting_on_behalf_of").all()
    closure_blockers = SubjectService.validate_closure_requirements(subject)
    # صورة مصغّرة لأحداث السجل التي تذكر مستندا (الربط بالرقم الداخلي، ومن المستندات المسموح للمستخدم برؤيتها فقط)
    import re as _re
    _att_by_no = {}
    for _g in all_doc_groups:
        for _lk in _g["links"]:
            _vs = sorted(_lk.document.versions.all(), key=lambda v: v.version_number, reverse=True)
            _a = next((x for v in _vs for x in v.attachments.all()), None)
            if _a:
                _att_by_no[_lk.document.internal_number] = _a
    activity_logs_shown = list(activity_logs[:25])
    for _lg in activity_logs_shown:
        _m = _re.search(r"DOC-\d{4}-\d+", _lg.description or "")
        _lg.th_att = _att_by_no.get(_m.group(0)) if _m else None
        if _lg.action_type == "SUBJECT_UPDATED":
            from subjects.edit_rule import update_diff_text
            _d = update_diff_text(_lg)
            if _d:
                _lg.description = "تعديل بيانات الموضوع. " + _d

    can_act = PermissionService.can_act_on_subject(request.user, subject)
    rank = subject.confidentiality.rank
    perms = {
        "can_act": can_act,
        "can_edit": __import__("subjects.edit_rule", fromlist=["x"]).creator_only_edit_ok(request.user, subject),
        "can_refer": can_act and subject.status not in {"CLOSED", "COMPLETED", "CANCELLED", "REJECTED"} and PermissionService.user_has_permission(request.user, "REFERRAL_CREATE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_task": can_act and PermissionService.user_has_permission(request.user, "TASK_CREATE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_memo": can_act and PermissionService.user_has_permission(request.user, "MEMO_CREATE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_approve": can_act and PermissionService.user_has_permission(request.user, "APPROVAL_GRANT", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_annotate": can_act and PermissionService.user_has_permission(request.user, "ANNOTATION_CREATE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_resume": __import__("subjects.edit_rule", fromlist=["x"]).resume_rule_ok(request.user, subject),
        "can_suspend": can_act and PermissionService.user_has_permission(request.user, "SUBJECT_SUSPEND", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_decide": can_act and PermissionService.user_has_permission(request.user, "DECISION_CREATE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_approve_decision": PermissionService.user_has_permission(request.user, "DECISION_APPROVE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_close": can_act and (SubjectService.registrant_holds_unrouted(request.user, subject) or AA.head_level(request.user) and PermissionService.user_has_permission(request.user, "SUBJECT_CLOSE", sector=subject.sector, confidentiality_rank=rank, subject=subject)),
        "can_exceptional_close": can_act and PermissionService.user_has_permission(request.user, "SUBJECT_EXCEPTIONAL_CLOSE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_reopen": __import__("subjects.edit_rule", fromlist=["x"]).reopen_rule_ok(request.user, subject),
        "can_manage_access": PermissionService.user_has_permission(request.user, "PERMISSIONS_MANAGE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
        "can_upload_document": can_act and PermissionService.user_has_permission(request.user, "DOCUMENT_CREATE", sector=subject.sector, confidentiality_rank=rank, subject=subject),
    }

    # حساب مسار الـ 5 خطوات التنفيذي للعرض المبسط
    has_sector_or_gm_ref = len(referrals) > 0
    has_sup_or_emp_ref = any(
        any(
            rec.target_user
            and bool(PermissionService.get_effective_role_codes(rec.target_user, sector=subject.sector) & {"SUPERVISOR", "SPECIALIST"})
            for rec in r.recipients.all()
        )
        for r in referrals
    )
    has_memo = len(memos) > 0
    is_closed = subject.status == Subject.Status.CLOSED
    active_step = 5 if is_closed else (4 if (has_memo or has_sup_or_emp_ref) else (3 if has_sector_or_gm_ref else 2))
    out_origin = OutgoingCorrespondence.objects.filter(subject=subject, is_origin=True).first()
    # المسار المسجَّل فعلاً (لا تسلسل إلزامي): كل خطوة تظهر فقط إن وُجد أثرها، ثم الحالة الحالية، ثم الإغلاق
    _rec = [("التسجيل والمرفقات", True)]
    if has_sector_or_gm_ref:
        _rec.append(("الإحالة والتوجيه", True))
    if has_sup_or_emp_ref:
        _rec.append(("التوزيع على المختص", True))
    if len(annotations):
        _rec.append(("تأشيرة / توجيه", True))
    if has_memo:
        _rec.append(("مذكرة", True))
    if len(committee_items):
        _rec.append(("عرض على لجنة", True))
    if len(decisions):
        _rec.append(("قرار", True))
    workflow_steps = [{"id": i + 1, "title": t, "done": True, "current": False} for i, (t, _d) in enumerate(_rec)]
    if not is_closed:
        workflow_steps.append({"id": len(workflow_steps) + 1, "title": "الحالة الحالية: " + subject.get_status_display(), "done": False, "current": True})
    workflow_steps.append({"id": len(workflow_steps) + 1, "title": "الإغلاق والأرشفة", "done": is_closed, "current": is_closed})

    if out_origin and subject.direction == "OUT":
        workflow_steps = [
            {"id": 1, "title": "تسجيل الصادر والإرسال", "done": True, "current": False},
            {"id": 2, "title": "الإغلاق", "done": is_closed, "current": not is_closed},
        ]
    elif out_origin:
        # موضوع بدأ بمراسلة صادرة: مراحله حالة المراسلة نفسها لا مراحل الوارد
        _sent = out_origin.sent_at is not None
        _rep = out_origin.reply_received_at is not None
        workflow_steps = [
            {"id": 1, "title": "تجهيز المراسلة", "done": True, "current": False},
            {"id": 2, "title": "تأكيد الإرسال", "done": _sent, "current": (not is_closed) and not _sent},
            {"id": 3, "title": "انتظار الرد / الاستيفاء", "done": _rep, "current": (not is_closed) and _sent and not _rep},
            {"id": 4, "title": "الإغلاق", "done": is_closed, "current": is_closed or _rep},
        ]

    # إرشاد للموظف المختص عند امتلاك العهدة
    role_codes = PermissionService.get_effective_role_codes(request.user, sector=subject.sector)
    is_specialist_acting = ("SPECIALIST" in role_codes) and can_act and not is_closed
    resume_status_choices = [
        (Subject.Status.IN_PROGRESS, "قيد التنفيذ (استكمال الدراسة)"),
        (Subject.Status.UNDER_REVIEW, "قيد المراجعة"),
        (Subject.Status.AWAITING_APPROVAL, "في انتظار اعتماد"),
    ]

    # بناء مراحل خط السير الجانبي (مفتوح افتراضياً مع من ← إلى)
    workflow_stages = []
    creator_label = (subject.created_by.get_full_name() or subject.created_by.username) if subject.created_by else "السجل العام"
    owner_label = (subject.current_owner.get_full_name() or subject.current_owner.username) if subject.current_owner else (subject.org_unit.name if subject.org_unit else "قيد التعيين")
    stage_num = 1
    if out_origin:
        if out_origin.sent_at is None:
            o_pending, o_what = "بانتظار تأكيد إرسال الخطاب فعلياً", f"تم تجهيز خطاب إلى ({out_origin.recipient_entity}) ولم يُسجَّل إرساله بعد."
        elif subject.direction == "OUT":
            o_pending, o_what = "", f"سُجّل صادر رقم {subject.outgoing_auto_number} إلى ({out_origin.recipient_entity}) بتاريخ {subject.sent_date}."
        elif out_origin.reply_received_at is None:
            o_pending, o_what = f"بانتظار رد/استيفاء من {out_origin.recipient_entity}", f"سُجّل إرسال الخطاب إلى ({out_origin.recipient_entity}) بتاريخ {timezone.localtime(out_origin.sent_at).strftime('%Y-%m-%d %H:%M')}."
        else:
            o_pending, o_what = "", f"وصل رد/استيفاء من ({out_origin.recipient_entity}) بتاريخ {timezone.localtime(out_origin.reply_received_at).strftime('%Y-%m-%d %H:%M')}."
        workflow_stages.append({
            "stage_number": stage_num, "title": "مراسلة صادرة", "from_label": creator_label, "to_label": out_origin.recipient_entity,
            "date": timezone.localtime(subject.created_at).strftime("%Y-%m-%d %H:%M") if subject.created_at else "",
            "what_happened": o_what, "required": ("" if subject.direction == "OUT" else "تأكيد الإرسال الفعلي ثم متابعة الرد."),
            "completed_text": "تم الرد/الاستيفاء", "pending_text": o_pending,
            "status": "completed" if (out_origin.reply_received_at or is_closed or subject.direction == "OUT") else "active",
        })
    else:
      workflow_stages.append(
        {
            "stage_number": stage_num,
            "title": "تسجيل المعاملة وفتح الملف",
            "from_label": subject.external_source or "الوارد العام",
            "to_label": creator_label,
            "date": timezone.localtime(subject.created_at).strftime("%Y-%m-%d %H:%M") if subject.created_at else "",
            "what_happened": f"تم تسجيل الموضوع برقم ({subject.internal_number}) وتصنيف السرية ({subject.confidentiality.name if subject.confidentiality else 'عادي'}).",
            "required": "إرفاق المستندات الداعمة وتحديد أول مسار إحالة.",
            "completed_text": "تم التسجيل وتثبيت الرقم الأرشيفي بنجاح",
            "pending_text": "" if referrals else "بانتظار الإحالة والتوجيه الأول",
            "status": "completed" if (referrals or is_closed) else "active",
        }
    )

    for idx_r, ref in enumerate(referrals):
        stage_num += 1
        rec_list = list(ref.recipients.all())
        rec_names = "، ".join(
            [
                (r.target_user.get_full_name() or r.target_user.username)
                if r.target_user
                else (r.target_unit.name if r.target_unit else "جهة")
                for r in rec_list
            ]
        ) or owner_label
        is_ack = any(r.status == ReferralRecipient.RecipientStatus.RECEIVED for r in rec_list)
        has_next = idx_r < len(referrals) - 1 or has_memo or len(decisions) > 0 or is_closed
        workflow_stages.append(
            {
                "stage_number": stage_num,
                "title": f"إحالة {ref.get_purpose_display()}",
                "from_label": (ref.referred_by.get_full_name() or ref.referred_by.username) if ref.referred_by else creator_label,
                "to_label": rec_names,
                "date": timezone.localtime(ref.created_at).strftime("%Y-%m-%d %H:%M") if ref.created_at else "",
                "what_happened": ref.notes or f"توجيه الموضوع ({ref.get_purpose_display()}) لمتابعة الدراسة والتنفيذ.",
                "required": "الاستلام الرسمي ودراسة المرفقات وإبداء الرأي.",
                "completed_text": "تم التوجيه والاستلام" if (is_ack or has_next) else "تم إرسال الإحالة",
                "pending_text": "" if (is_ack or has_next) else "بانتظار تأكيد الاستلام أو الرد",
                "status": "completed" if (is_ack or has_next) else "active",
            }
        )

    for susp in suspensions:
        stage_num += 1
        workflow_stages.append(
            {
                "stage_number": stage_num,
                "title": f"تعليق استيفاء ({susp.reason_ref.name if susp.reason_ref else 'مستندات'})",
                "from_label": (susp.suspended_by.get_full_name() or susp.suspended_by.username) if susp.suspended_by else owner_label,
                "to_label": (susp.fulfilled_by.get_full_name() or susp.fulfilled_by.username) if susp.fulfilled_by else (susp.required_from or "الجهة الطالبة / المختص"),
                "date": timezone.localtime(susp.suspended_at).strftime("%Y-%m-%d %H:%M") if susp.suspended_at else "",
                "what_happened": susp.reason_details or "إيقاف المسار مؤقتاً لحين استيفاء المطلوب.",
                "required": susp.required_item or "استيفاء المستندات المطلوبة لاستئناف المسار.",
                "completed_text": "تم تسجيل الاستيفاء واستئناف المسار" if susp.is_fulfilled else "تم تعليق المسار بانتظار الاستيفاء",
                "pending_text": "" if susp.is_fulfilled else "بانتظار رفع مستندات الاستيفاء",
                "status": "completed" if susp.is_fulfilled else "waiting",
            }
        )

    for memo in memos:
        stage_num += 1
        workflow_stages.append(
            {
                "stage_number": stage_num,
                "title": f"مذكرة عرض ({memo.get_memo_type_display()})",
                "from_label": (memo.author.get_full_name() or memo.author.username) if memo.author else owner_label,
                "to_label": memo.directed_to or (memo.approved_by.get_full_name() if memo.approved_by else "السلطة المختصة"),
                "date": timezone.localtime(memo.created_at).strftime("%Y-%m-%d %H:%M") if memo.created_at else "",
                "what_happened": (memo.body[:160] + "…") if memo.body and len(memo.body) > 160 else (memo.body or memo.title),
                "required": "مراجعة الرأي والتوصية والاعتماد.",
                "completed_text": f"مذكرة معتمدة ({memo.get_status_display()})" if memo.status == Memo.MemoStatus.APPROVED else f"حالة المذكرة: {memo.get_status_display()}",
                "pending_text": "" if (memo.status == Memo.MemoStatus.APPROVED or is_closed) else "بانتظار الاعتماد أو التعديل",
                "status": "completed" if (memo.status == Memo.MemoStatus.APPROVED or is_closed) else "active",
            }
        )

    for dec in decisions:
        stage_num += 1
        dec_done = dec.status in {"APPROVED", "ISSUED", "DISTRIBUTING", "EXECUTING", "COMPLETED"}
        workflow_stages.append(
            {
                "stage_number": stage_num,
                "title": f"قرار إداري ({dec.decision_number or 'مسودة'})",
                "from_label": owner_label,
                "to_label": "جهات التنفيذ والتوزيع",
                "date": timezone.localtime(dec.created_at).strftime("%Y-%m-%d %H:%M") if dec.created_at else "",
                "what_happened": dec.title,
                "required": "اعتماد القرار وتوزيعه وتأكيد إثبات التنفيذ.",
                "completed_text": f"تم التنفيذ والاعتماد ({dec.get_status_display()})" if dec_done else f"حالة القرار: {dec.get_status_display()}",
                "pending_text": "" if (dec_done or is_closed) else "بانتظار اعتماد أو إثبات تنفيذ القرار",
                "status": "completed" if (dec_done or is_closed) else "active",
            }
        )

    if is_closed:
        stage_num += 1
        workflow_stages.append(
            {
                "stage_number": stage_num,
                "title": "الاعتماد والإغلاق والأرشفة الرسمية",
                "from_label": owner_label,
                "to_label": "الأرشيف الدائم",
                "date": timezone.localtime(subject.closed_at).strftime("%Y-%m-%d %H:%M") if subject.closed_at else "",
                "what_happened": subject.closure_notes or "تم استيفاء جميع المتطلبات وإغلاق الموضوع أرشيفياً.",
                "required": "حفظ السلسلة وسجل التدقيق غير قابل للتعديل.",
                "completed_text": "تم الإغلاق والأرشفة النهائية بنجاح",
                "pending_text": "",
                "status": "completed",
            }
        )

    completed_stages_count = sum(1 for st in workflow_stages if st["status"] == "completed")
    active_stage_pending_text = next(
        (st["pending_text"] for st in reversed(workflow_stages) if st.get("pending_text")),
        "مكتمل ومغلق نهائياً" if is_closed else "قيد المتابعة لدى المالك الحالي",
    )

    pending_recipient = None
    for ref_item in referrals:
        for rec in ref_item.recipients.all():
            if rec.is_active_step and rec.referral.purpose != Referral.Purpose.FOR_INFO and rec.status == ReferralRecipient.RecipientStatus.PENDING and (
                rec.target_user_id == request.user.id
                or (not rec.target_user_id and getattr(request.user.current_unit, "id", None) and rec.target_unit_id == request.user.current_unit.id)
            ):
                pending_recipient = rec
                break
        if pending_recipient:
            break

    # المستلم الذي ما زال له إجراء (قيد الاستلام أو تم استلامه) لقائمة إجراءات الموظف المختص
    actionable_recipient = None
    for ref_item in referrals:
        for rec in ref_item.recipients.all():
            if rec.is_active_step and rec.referral.purpose != Referral.Purpose.FOR_INFO and rec.status in (
                ReferralRecipient.RecipientStatus.PENDING,
                ReferralRecipient.RecipientStatus.RECEIVED,
            ) and (
                rec.target_user_id == request.user.id
                or (not rec.target_user_id and getattr(request.user.current_unit, "id", None) and rec.target_unit_id == request.user.current_unit.id)
            ):
                if actionable_recipient is None or rec.status == ReferralRecipient.RecipientStatus.PENDING:
                    actionable_recipient = rec
    draft_memo = next((m for m in memos if m.status != Memo.MemoStatus.APPROVED), None)

    # مؤشر التنقل يحترم فلاتر قائمة الموضوعات الحالية مع تطبيق نطاق الرؤية نفسه.
    _pager_subjects = Subject.objects.all()
    _pager_status = request.GET.get("status")
    _pager_sector = request.GET.get("sector")
    if _pager_status:
        _pager_subjects = _pager_subjects.filter(status=_pager_status)
    if _pager_sector:
        _pager_subjects = _pager_subjects.filter(sector_id=_pager_sector)
    _vis_ids = list(
        PermissionService.filter_visible_subjects(_pager_subjects, request.user).values_list("id", flat=True)
    )
    pager = None
    if subject.id in _vis_ids:
        _pos = _vis_ids.index(subject.id)
        pager = {
            "pos": _pos + 1,
            "total": len(_vis_ids),
            "prev": _vis_ids[_pos - 1] if _pos > 0 else None,
            "next": _vis_ids[_pos + 1] if _pos + 1 < len(_vis_ids) else None,
        }
    return render(
        request,
        "subjects/subject_detail.html",
        {
            "subject": subject,
            "doc_links": doc_links,
            "all_doc_groups": all_doc_groups,
            "activity_logs_shown": activity_logs_shown,
            "filtered_doc_groups": filtered_doc_groups,
            "selected_doc_type": selected_doc_type,
            "doc_types": DocumentType.objects.filter(is_active=True),
            "referrals": referrals,
            "today_date": timezone.localdate(),
            "pending_recipient": pending_recipient,
            "actionable_recipient": actionable_recipient,
            "fd_holder": __import__("followup.views", fromlist=["x"]).holder_label(subject),
            "fd_finished": subject.status in {"CLOSED", "COMPLETED", "CANCELLED", "REJECTED"},
            "tasks": tasks,
            "memos": memos,
            "draft_memo": draft_memo,
            "annotations": annotations,
            "outgoing_items": OutgoingCorrespondence.objects.filter(subject=subject).select_related("recorded_by", "parent", "reply_marked_by"),
            "open_outgoing_requests": OutgoingCorrespondence.objects.filter(subject=subject, kind="REQUEST", sent_at__isnull=False, reply_received_at__isnull=True),
            "outgoing_kind_choices": [c for c in OutgoingCorrespondence.Kind.choices if not (out_origin and c[0] == "RESPONSE")],
            "notice_records": NoticeRecord.objects.filter(subject=subject).select_related("recorded_by", "annotation"),
            "outcome_choices": Annotation.Outcome.choices,
            "notice_method_choices": NoticeRecord.Method.choices,
            "committee_items": committee_items,
            "decisions": decisions,
            "suspensions": suspensions,
            "active_suspension": active_suspension,
            "activity_logs": activity_logs,
            "closure_blockers": closure_blockers,
            "workflow_steps": workflow_steps,
            **_lite_status_ctx(request.user, subject),
            "pager": pager,
            "guide": build_subject_guidance(
                subject,
                perms,
                pending_recipient=pending_recipient,
                has_memo=has_memo,
                pending_memos=sum(1 for m in memos if m.status != Memo.MemoStatus.APPROVED),
                draft_decisions=sum(1 for d in decisions if d.status == Decision.Status.DRAFT),
                pending_committee_items=sum(1 for ci in committee_items if ci.resolution_type == "PENDING"),
                decisions_count=len(decisions),
                referrals_count=len(referrals),
                docs_count=len(doc_links),
                closure_blockers=closure_blockers,
                active_step=active_step,
                is_closed=is_closed,
            ),
            "workflow_stages": workflow_stages,
            "out_origin": out_origin,
            "completed_stages_count": completed_stages_count,
            "active_stage_pending_text": active_stage_pending_text,
            "is_specialist_acting": is_specialist_acting,
            "perms": perms,
            "org_units": OrgUnit.objects.filter(is_active=True),
            "users": User.objects.filter(is_active=True),
            "suspension_reasons": SuspensionReason.objects.filter(is_active=True),
            "committee_choices": Committee.objects.filter(is_active=True).order_by("name"),
            "resume_status_choices": resume_status_choices,
            "all_documents": Document.objects.all()[:50],
            "memo_types": MemoTypeRef.objects.filter(is_active=True),
            "memo_directed_targets": MemoRecipientRef.objects.filter(is_active=True),
            "template_versions": WorkflowTemplateVersion.objects.filter(
                is_active=True, template__is_active=True
            ).select_related("template", "template__transaction_type", "template__sector"),
            "reassign_candidates": (
                User.objects.filter(is_active=True)
                if (request.user.is_superuser or PermissionService.is_org_wide_manager(request.user))
                else User.objects.filter(is_active=True, employee__current_unit__sector=subject.sector)
            ),
        },
    )


@login_required
def subject_preview_json(request, subject_id: int):
    """بيانات المعاينة الفورية للوحة القراءة الجانبية في صندوق البريد الوارد (Split Reading Panel)."""
    subject = get_object_or_404(
        Subject.objects.select_related(
            "transaction_type",
            "sector",
            "org_unit",
            "confidentiality",
            "priority",
            "current_owner",
            "created_by",
        ),
        id=subject_id,
    )
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بالاطلاع على هذا الموضوع أو مستوى سريته.")

    can_act = PermissionService.can_act_on_subject(request.user, subject)
    pending_rec = (
        ReferralRecipient.objects.filter(
            referral__subject=subject,
            target_user=request.user,
            status=ReferralRecipient.RecipientStatus.PENDING,
            is_active_step=True,
        )
        .select_related("referral")
        .first()
    )

    attachments_data = []
    doc_links = (
        SubjectDocumentLink.objects.filter(subject=subject)
        .select_related("document__doc_type", "document__confidentiality")
        .prefetch_related("document__versions__attachments")
    )
    for link in doc_links:
        if not PermissionService.can_view_document(request.user, link.document):
            continue
        for ver in link.document.versions.all():
            for att in ver.attachments.all():
                download_url = reverse("documents:attachment_download", args=[att.id])
                full_page_url = reverse("documents:attachment_preview", args=[att.id])
                attachments_data.append(
                    {
                        "id": att.id,
                        "filename": att.original_filename,
                        "doc_title": link.document.title,
                        "doc_type": link.document.doc_type.name,
                        "preview_kind": att.preview_kind,
                        "file_size": att.file_size,
                        "preview_url": f"{download_url}?inline=1&mode=stream",
                        "download_url": download_url,
                        "full_page_url": full_page_url,
                    }
                )

    recent_referrals = []
    for ref in subject.referrals.select_related("referred_by").prefetch_related("recipients__target_user", "recipients__target_unit").order_by("-created_at")[:3]:
        targets = [str(r.target_user or r.target_unit) for r in ref.recipients.all()]
        recent_referrals.append(
            {
                "referred_by": str(ref.referred_by),
                "purpose": ref.get_purpose_display(),
                "targets": "، ".join(targets) or "—",
                "notes": ref.notes,
                "created_at": timezone.localtime(ref.created_at).strftime("%Y-%m-%d %H:%M"),
            }
        )

    # ملخص للقراءة فقط بنفس شرط الاطلاع المستخدم في صفحة الموضوع (can_view_subject أعلاه).
    summary_memos = [
        {"number": m.memo_number, "title": m.title, "status": m.get_status_display()}
        for m in subject.memos.order_by("-id")[:3]
    ]
    summary_tasks = [
        {"title": t.title, "who": str(t.assigned_to or t.assigned_unit or "—"), "status": t.get_status_display()}
        for t in Task.objects.filter(subject=subject).select_related("assigned_to", "assigned_unit").order_by("-id")[:3]
    ]
    summary_decisions = [
        {"number": d.decision_number, "title": d.title, "status": d.get_status_display()}
        for d in Decision.objects.filter(subject=subject).order_by("-id")[:3]
    ]
    summary_activity = [
        {
            "text": a.description,
            "who": str(a.actor_user),
            "at": timezone.localtime(a.created_at).strftime("%Y-%m-%d %H:%M"),
        }
        for a in subject.activity_logs.select_related("actor_user").order_by("-created_at", "-id")[:4]
    ]
    summary_counts = {
        "referrals": subject.referrals.count(),
        "tasks": Task.objects.filter(subject=subject).count(),
        "decisions": Decision.objects.filter(subject=subject).count(),
    }

    return JsonResponse(
        {
            "summary_memos": summary_memos,
            "summary_tasks": summary_tasks,
            "summary_decisions": summary_decisions,
            "summary_activity": summary_activity,
            "summary_counts": summary_counts,
            "id": subject.id,
            "internal_number": subject.internal_number,
            "title": subject.title,
            "description": subject.description,
            "status_label": SubjectService.get_current_stage_label(subject),
            "confidentiality": subject.confidentiality.name,
            "is_top_secret": subject.confidentiality.overrides_hierarchy,
            "priority": subject.priority.name,
            "transaction_type": subject.transaction_type.name,
            "sector": subject.sector.name,
            "org_unit": subject.org_unit.name,
            "current_owner": str(subject.current_owner),
            "due_date": str(subject.due_date) if subject.due_date else "غير محدد",
            "is_overdue": subject.is_overdue,
            "can_act": can_act,
            "pending_ref_id": pending_rec.id if pending_rec else None,
            "memos_count": subject.memos.count(),
            "attachments": attachments_data,
            "recent_referrals": recent_referrals,
            "detail_url": reverse("subjects:subject_detail", args=[subject.id]),
            "ack_url": reverse("workflow:referral_respond", args=[pending_rec.id]) if pending_rec else None,
        }
    )


@login_required
def memo_print(request, memo_id: int):
    """قالب طباعة رسمي للمذكرة بالاتجاه العربي RTL."""
    memo = get_object_or_404(Memo.objects.select_related("subject", "author", "approved_by"), id=memo_id)
    if not PermissionService.can_view_subject(request.user, memo.subject):
        raise PermissionDenied("غير مصرح لك بطباعة هذه المذكرة.")
    return render(request, "subjects/memo_print.html", {"memo": memo})


@login_required
def subject_export_pdf(request, subject_id: int):
    """تصدير ملف الموضوع وسلسلة الإحالات والمذكرات والقرارات كملف PDF مؤسسي."""
    subject = get_object_or_404(
        Subject.objects.select_related(
            "transaction_type", "sector", "org_unit", "confidentiality", "priority", "current_owner", "created_by"
        ).prefetch_related("referrals__referred_by", "referrals__recipients__target_user", "memos__author", "decisions"),
        id=subject_id,
    )
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بتصدير هذا الموضوع.")

    ref_lines = []
    for ref in subject.referrals.all():
        tgts = ", ".join(str(r.target_user or r.target_unit) for r in ref.recipients.all()) or "-"
        ref_lines.append(f"{ref.created_at:%Y-%m-%d %H:%M} | {ref.referred_by} -> {tgts} | {ref.notes or '-'}")

    memo_lines = [
        f"{m.memo_number} | {m.title} | To: {m.directed_to} | Status: {m.get_status_display()}"
        for m in subject.memos.all()
    ]
    decision_lines = [
        f"{d.decision_number} | {d.title} | Status: {d.get_status_display()}"
        for d in subject.decisions.all()
    ]

    pdf_bytes = build_institutional_pdf_bytes(
        title=f"Subject {subject.internal_number} - {subject.title}",
        subtitle=f"Sector: {subject.sector.name} | Unit: {subject.org_unit.name}",
        metadata_rows=[
            ("Internal Number", subject.internal_number),
            ("Status", subject.get_status_display()),
            ("Confidentiality", subject.confidentiality.name),
            ("Priority", subject.priority.name),
            ("Current Owner", str(subject.current_owner)),
            ("External Source", subject.external_source or "-"),
            ("Due Date", str(subject.due_date or "-")),
        ],
        sections=[
            {"heading": "Description", "lines": [subject.description or "-"]},
            {"heading": "Referrals History", "lines": ref_lines or ["-"]},
            {"heading": "Memos", "lines": memo_lines or ["-"]},
            {"heading": "Decisions", "lines": decision_lines or ["-"]},
        ],
    )
    AuditService.log_audit(
        actor=request.user,
        action="SUBJECT_EXPORT_PDF",
        model_name="Subject",
        object_id=subject.id,
        after_state={"internal_number": subject.internal_number},
    )
    return pdf_http_response(pdf_bytes, f"subject_{subject.internal_number}.pdf", inline=request.GET.get("inline") == "1")


@login_required
def memo_export_pdf(request, memo_id: int):
    """تصدير مذكرة عرض رسمية إلى ملف PDF مؤسسي مباشر."""
    memo = get_object_or_404(Memo.objects.select_related("subject", "author", "approved_by"), id=memo_id)
    if not PermissionService.can_view_subject(request.user, memo.subject):
        raise PermissionDenied("غير مصرح لك بتصدير هذه المذكرة.")

    pdf_bytes = build_institutional_pdf_bytes(
        title=f"Memo {memo.memo_number} - {memo.title}",
        subtitle=f"Subject: {memo.subject.internal_number} | Directed To: {memo.directed_to}",
        metadata_rows=[
            ("Memo Number", memo.memo_number),
            ("Memo Type", memo.get_memo_type_display()),
            ("Subject", f"{memo.subject.internal_number} - {memo.subject.title}"),
            ("Author", str(memo.author)),
            ("Approved By", str(memo.approved_by or "-")),
            ("Status", memo.get_status_display()),
            ("Date", timezone.localtime(memo.created_at).strftime("%Y-%m-%d %H:%M")),
        ],
        sections=[{"heading": "Memo Body", "lines": (memo.body or "-").splitlines()}],
    )
    return pdf_http_response(pdf_bytes, f"memo_{memo.memo_number}.pdf", inline=request.GET.get("inline") == "1")


def _my_active_recipient(user, subject):
    """الإحالة النشطة الموجّهة للمستخدم على الموضوع (باسمه أولاً ثم لوحدته)."""
    unit = getattr(user, "current_unit", None)
    q = Q(target_user=user)
    if unit is not None:
        q |= Q(target_unit=unit, target_user__isnull=True)
    recs = ReferralRecipient.objects.filter(
        q, referral__subject=subject, is_active_step=True,
        status__in=[ReferralRecipient.RecipientStatus.PENDING, ReferralRecipient.RecipientStatus.RECEIVED],
    ).exclude(referral__purpose=Referral.Purpose.FOR_INFO).select_related("referral")
    return sorted(recs, key=lambda r: (r.target_user_id is None, r.status != ReferralRecipient.RecipientStatus.PENDING))[:1] or [None]


@login_required
def subject_action_options(request, subject_id: int):
    """خيارات نافذة الإجراء + الأشخاص الذين يمكن التوجيه إليهم."""
    from core.models import ActionChoice
    subject = get_object_or_404(Subject, id=subject_id)
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بالوصول للموضوع.")
    targets = []
    try:
        targets = [{"id": u.id, "name": (u.get_full_name() or u.username)}
                   for u in PermissionService.get_allowed_referral_targets(request.user, subject)]
    except Exception:
        targets = []
    rec = _my_active_recipient(request.user, subject)[0]
    can_return = bool(rec is not None and rec.referral.referred_by_id and rec.referral.purpose != Referral.Purpose.FOR_INFO)
    om = rec is None and AA.owner_mode(request.user, subject)
    chain = AA.chain_mode(request.user, subject) if (rec is None and not om) else {"contribute": False, "takeover": False, "holder": ""}
    from subjects import suspension as SU
    from organization.models import OrgUnit
    act = list(SU.active_for(subject))
    my_sus = [x for x in act if rec is not None and x.recipient_id == rec.id]
    can_cancel = bool(act) and SU.can_cancel(request.user, subject, chain)
    sus_mode = bool(my_sus)
    info = [{"item": x.required_item, "from": x.requested_label, "holder": x.holder.get_full_name() or x.holder.username,
             "follow_up": x.follow_up_date.isoformat() if x.follow_up_date else ""} for x in (my_sus or act)]
    # «سري للغاية»: الإرسال للاطلاع لمن يرى الموضوع أصلاً فقط (لا يمنح وصولاً جديداً)
    if subject.confidentiality.overrides_hierarchy:
        _uids = [t["id"] for t in targets]
        _ok = {u.id for u in User.objects.filter(id__in=_uids) if PermissionService.can_view_subject(u, subject)}
        info_targets = [t for t in targets if t["id"] in _ok]
    else:
        info_targets = targets
    from subjects import closing as CL
    return JsonResponse({
        "can_close_now": bool((rec is not None or om) and CL.can_close_here(request.user, subject) and subject.status != Subject.Status.CLOSED),
        "can_req_close": bool(rec is not None and not CL.can_close_here(request.user, subject) and rec.referral.referred_by_id),
        "sus_mode": sus_mode, "sus": info, "can_cancel": can_cancel,
        "can_suspend": bool(rec is not None and not my_sus),
        "people": [{"id": u.id, "name": u.get_full_name() or u.username} for u in User.objects.filter(is_active=True).exclude(id=request.user.id).order_by("first_name", "username")] if rec is not None else [],
        "units": [{"id": u.id, "name": str(u)} for u in OrgUnit.objects.filter(is_active=True).order_by("id")] if rec is not None else [],
        "can_participant": bool(rec is not None and targets),
        "can_info": bool((rec is not None or om) and info_targets and subject.status != Subject.Status.CLOSED),
        "info_targets": info_targets,
        "mode": "chain" if (chain["contribute"] and rec is None and not om) else "full",
        "can_contribute": chain["contribute"], "can_takeover": chain["takeover"], "holder": chain["holder"],
        "choices": [{"id": c.id, "name": c.name, "kind": c.kind} for c in ActionChoice.objects.filter(is_active=True).exclude(kind__in=[ActionChoice.Kind.ROUTE, ActionChoice.Kind.RETURN])],
        "can_return": can_return,
        "targets": targets,
    })


def _save_action_files(action, files):
    import uuid
    from pathlib import Path
    from django.conf import settings as dj
    root = Path(dj.SECURE_STORAGE_ROOT)
    for f in files[:5]:
        if f.size > 10 * 1024 * 1024:
            continue
        rel = Path("subject_actions") / str(action.subject_id) / f"{uuid.uuid4().hex}.bin"
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        with open(root / rel, "wb") as out:
            for chunk in f.chunks():
                out.write(chunk)
        SubjectActionFile.objects.create(action=action, original_filename=f.name[:255], stored_relative_path=str(rel),
                                         file_size=f.size, mime_type=(f.content_type or "")[:120])


@login_required
def subject_action_file(request, file_id: int):
    from pathlib import Path
    from django.conf import settings as dj
    from django.http import FileResponse, Http404
    af = get_object_or_404(SubjectActionFile.objects.select_related("action__subject"), id=file_id)
    if not PermissionService.can_view_subject(request.user, af.action.subject):
        raise PermissionDenied("غير مصرح لك بالوصول للمرفق.")
    root = Path(dj.SECURE_STORAGE_ROOT).resolve()
    target = (root / af.stored_relative_path).resolve()
    if root not in target.parents or not target.is_file():
        raise Http404()
    return FileResponse(open(target, "rb"), as_attachment=True, filename=af.original_filename)


def _my_info_recipients(user, subject):
    """إحالات «للاطلاع» الموجّهة للمستخدم (أو لوحدته) ولم يسجّل اطلاعه عليها بعد."""
    from django.db.models import Q as _Q
    unit = getattr(user, "current_unit", None)
    q = _Q(target_user=user)
    if unit is not None:
        q |= _Q(target_unit=unit, target_user__isnull=True)
    return list(ReferralRecipient.objects.filter(
        q, referral__subject=subject, referral__purpose=Referral.Purpose.FOR_INFO, referral__is_withdrawn=False,
        status__in=[ReferralRecipient.RecipientStatus.PENDING, ReferralRecipient.RecipientStatus.RECEIVED],
    ).select_related("referral"))


@login_required
def subject_quick_action(request, subject_id: int):
    """الإجراء الواحد على الموضوع: اختيار + ملاحظات (+ شخص عند التوجيه)."""
    from core.models import ActionChoice
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "طريقة غير مسموحة."}, status=405)
    subject = get_object_or_404(Subject, id=subject_id)
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بالوصول للموضوع.")
    rec = _my_active_recipient(request.user, subject)[0]
    self_hold = rec is None and AA.owner_mode(request.user, subject)
    pm = request.POST.get("mode")
    from subjects import suspension as SU
    if pm in ("close", "request_close"):
        from subjects import closing as CL
        notes_c = (request.POST.get("notes") or "").strip()
        if rec is None and not self_hold:
            return JsonResponse({"ok": False, "error": "هذا الموضوع غير موجّه إليك حالياً."}, status=403)
        try:
            if pm == "request_close":
                if rec is None or CL.can_close_here(request.user, subject):
                    return JsonResponse({"ok": False, "error": "لديك صلاحية الإغلاق مباشرة."}, status=400)
                CL.request_closure(request.user, subject, rec, notes_c)
            else:
                if not CL.can_close_here(request.user, subject):
                    return JsonResponse({"ok": False, "error": "الإغلاق للمشرف ومن فوقه."}, status=403)
                SubjectService.close_subject(subject=subject, user=request.user, closure_notes=notes_c,
                                             outcome=request.POST.get("outcome", ""))
        except (ValidationError, PermissionDenied) as exc:
            return JsonResponse({"ok": False, "error": "; ".join(getattr(exc, "messages", [str(exc)]))}, status=400)
        return JsonResponse({"ok": True})
    if pm == "unsuspend":
        if not SU.active_for(subject).exists():
            return JsonResponse({"ok": True, "note": "التعليق مُلغى بالفعل."})
        if not SU.can_cancel(request.user, subject, AA.chain_mode(request.user, subject)):
            return JsonResponse({"ok": False, "error": "غير مسموح لك بإلغاء التعليق."}, status=403)
        SU.cancel(request.user, subject)
        return JsonResponse({"ok": True})
    if pm == "suspend":
        if rec is None:
            return JsonResponse({"ok": False, "error": "التعليق متاح لمن بيده خطوة نشطة على الموضوع."}, status=403)
        fu = None
        if request.POST.get("follow_up"):
            try:
                from datetime import date as _d
                fu = _d.fromisoformat(request.POST["follow_up"])
            except ValueError:
                return JsonResponse({"ok": False, "error": "تاريخ المتابعة غير صحيح."}, status=400)
        frm = request.POST.get("from") or ""
        try:
            SU.suspend_step(request.user, subject, rec, request.POST.get("item"),
                            user_id=frm[2:] if frm.startswith("p:") else None, unit_id=frm[2:] if frm.startswith("u:") else None, follow_up=fu)
        except ValidationError as exc:
            return JsonResponse({"ok": False, "error": "; ".join(exc.messages)}, status=400)
        return JsonResponse({"ok": True})
    if pm == "info_ack":
        mine = _my_info_recipients(request.user, subject)
        if not mine:
            return JsonResponse({"ok": True, "note": "تم تسجيل اطلاعك بالفعل."})
        notes_i = (request.POST.get("notes") or "").strip()
        try:
            for r_ in mine:
                WorkflowEngineService.acknowledge_or_complete_recipient(recipient_item=r_, user=request.user, response_notes=notes_i)
        except (ValidationError, PermissionDenied) as exc:
            return JsonResponse({"ok": False, "error": "; ".join(getattr(exc, "messages", [str(exc)]))}, status=400)
        me = request.user.get_full_name() or request.user.username
        for sender in {r_.referral.referred_by for r_ in mine if r_.referral.referred_by_id and r_.referral.referred_by_id != request.user.id}:
            try:
                from notifications.models import Notification
                from notifications.services import NotificationService
                NotificationService.notify(
                    recipient=sender, subject=subject, category=Notification.Category.SYSTEM,
                    priority=getattr(subject.priority, "code", "NORMAL") if subject.priority_id else "NORMAL",
                    title=f"اطّلع {me} على الموضوع {'' if subject.confidentiality.overrides_hierarchy else subject.internal_number}",
                    message="سجّل اطلاعه (للعلم دون تكليف).", link_url=f"/subjects/{subject.id}/",
                )
            except Exception:
                pass
        return JsonResponse({"ok": True})
    if pm == "for_info":
        if (rec is None and not self_hold) or subject.status == Subject.Status.CLOSED:
            return JsonResponse({"ok": False, "error": "الإحالة للاطلاع متاحة لمن الموضوع في عهدته."}, status=403)
        try:
            allowed = {u.id for u in PermissionService.get_allowed_referral_targets(request.user, subject)}
        except Exception:
            allowed = set()
        secret_i = subject.confidentiality.overrides_hierarchy
        if secret_i:
            allowed = {uid for uid in allowed if PermissionService.can_view_subject(User.objects.get(id=uid), subject)}
        ids = [int(x) for x in request.POST.getlist("target_user_ids") if str(x).isdigit() and int(x) in allowed]
        targets_i = list(User.objects.filter(id__in=ids, is_active=True))
        if not targets_i:
            return JsonResponse({"ok": False, "error": "اختر من يُرسَل إليه للاطلاع."}, status=400)
        try:
            WorkflowEngineService.create_referral(
                subject=subject, referred_by=request.user, routing_mode=Referral.RoutingMode.PARALLEL,
                purpose=Referral.Purpose.FOR_INFO, notes=(request.POST.get("notes") or "").strip() or "للاطلاع والعلم",
                target_users=targets_i, grant_explicit_access_for_secret=False,
            )
        except ValidationError as exc:
            return JsonResponse({"ok": False, "error": "; ".join(exc.messages)}, status=400)
        return JsonResponse({"ok": True})
    if rec is not None and pm != "unsuspend" and SU.active_for(subject).filter(recipient=rec).exists():
        return JsonResponse({"ok": False, "error": "خطوتك معلّقة لاستيفاء مستند؛ يُستأنف الموضوع عند رفع المستند أو إلغاء التعليق."}, status=400)
    if pm in ("contribute", "takeover", "ack"):
        notes_in = (request.POST.get("notes") or "").strip()
        if rec is not None or self_hold and pm != "ack":
            return JsonResponse({"ok": False, "error": "هذا الموضوع في عهدتك؛ استخدم الإجراء الكامل."}, status=400)
        if pm == "ack":
            if not (self_hold and AA.returned_pending_ack(request.user, subject)):
                return JsonResponse({"ok": False, "error": "لا يوجد موضوع مرفوض بانتظار الاستلام."}, status=400)
            SubjectAction.objects.create(subject=subject, user=request.user, choice=None, label=AA.LBL_ACK, notes="")
            return JsonResponse({"ok": True})
        ch = AA.chain_mode(request.user, subject)
        if pm == "contribute":
            if not ch["contribute"]:
                return JsonResponse({"ok": False, "error": "غير مسموح لك بالمساهمة في هذا الموضوع."}, status=403)
            files = request.FILES.getlist("files")
            if not notes_in and not files:
                return JsonResponse({"ok": False, "error": "اكتب المعلومة أو أرفق ملفاً."}, status=400)
            act = SubjectAction.objects.create(subject=subject, user=request.user, choice=None, label=AA.LBL_CONTRIB, notes=notes_in)
            _save_action_files(act, files)
            owner = subject.current_owner
            if owner and owner.id != request.user.id:
                try:
                    from notifications.models import Notification
                    from notifications.services import NotificationService
                    NotificationService.notify(
                        recipient=owner, subject=subject, category=Notification.Category.SYSTEM,
                        priority=getattr(subject.priority, "code", "NORMAL") if subject.priority_id else "NORMAL",
                        title=f"مساهمة جديدة على الموضوع {subject.internal_number}",
                        message=f"أضاف {request.user.get_full_name() or request.user.username} معلومة على الموضوع.",
                        link_url=f"/subjects/{subject.id}/",
                    )
                except Exception:
                    pass
            return JsonResponse({"ok": True})
        if not ch["takeover"]:
            return JsonResponse({"ok": False, "error": "غير مسموح لك بتولّي هذا الموضوع."}, status=403)
        try:
            old = AA.take_over(request.user, subject, notes_in)
        except ValidationError as exc:
            return JsonResponse({"ok": False, "error": "; ".join(exc.messages)}, status=400)
        if old and old.id != request.user.id:
            try:
                from notifications.models import Notification
                from notifications.services import NotificationService
                NotificationService.notify(
                    recipient=old, subject=subject, category=Notification.Category.SYSTEM,
                    priority=getattr(subject.priority, "code", "NORMAL") if subject.priority_id else "NORMAL",
                    title=f"تولّى {request.user.get_full_name() or request.user.username} الموضوع {subject.internal_number}",
                    message=f"السبب: {notes_in}", link_url=f"/subjects/{subject.id}/",
                )
            except Exception:
                pass
        return JsonResponse({"ok": True})
    if pm == "addpart":
        if rec is None:
            return JsonResponse({"ok": False, "error": "إضافة مشارك متاحة لمن بيده خطوة نشطة على الموضوع."}, status=403)
        targets = list(User.objects.filter(id__in=request.POST.getlist("target_user_ids"), is_active=True))
        if not targets:
            return JsonResponse({"ok": False, "error": "اختر المشارك المطلوب إضافته."}, status=400)
        prev_owner = subject.current_owner_id
        try:
            WorkflowEngineService.create_referral(
                subject=subject, referred_by=request.user,
                routing_mode=Referral.RoutingMode.PARALLEL if len(targets) > 1 else Referral.RoutingMode.DIRECT,
                purpose=Referral.Purpose.FOR_EXECUTION, notes=(request.POST.get("notes") or "").strip() or "إضافة مشارك",
                target_users=targets,
            )
        except ValidationError as exc:
            return JsonResponse({"ok": False, "error": "; ".join(exc.messages)}, status=400)
        Subject.objects.filter(id=subject.id).update(current_owner_id=prev_owner)
        SubjectAction.objects.create(subject=subject, user=request.user, choice=None, label=AA.LBL_PARTICIPANT,
                                     notes=(request.POST.get("notes") or "").strip(), target_user=targets[0])
        return JsonResponse({"ok": True})
    if rec is None and not self_hold:
        return JsonResponse({"ok": False, "error": "هذا الموضوع غير موجّه إليك حالياً."}, status=403)
    if request.POST.get("mode") == "route":
        choice = ActionChoice.objects.filter(kind=ActionChoice.Kind.ROUTE, is_active=True).first()
    elif request.POST.get("mode") == "return":
        choice = (ActionChoice.objects.filter(kind=ActionChoice.Kind.RETURN, is_active=True).first()
                  or ActionChoice.objects.filter(kind=ActionChoice.Kind.RETURN).first()
                  or ActionChoice.objects.create(name="إرجاع للمحيل", kind=ActionChoice.Kind.RETURN))
    else:
        choice = ActionChoice.objects.filter(id=request.POST.get("choice_id"), is_active=True).exclude(kind=ActionChoice.Kind.ROUTE).first()
    if choice is None:
        return JsonResponse({"ok": False, "error": "اختر الإجراء."}, status=400)
    notes = (request.POST.get("notes") or "").strip()
    target = None
    try:
        if self_hold:
            if choice.kind == ActionChoice.Kind.RETURN:
                return JsonResponse({"ok": False, "error": "لا يوجد محيل لإرجاع الموضوع إليه."}, status=400)
        elif rec.status == ReferralRecipient.RecipientStatus.PENDING:
            WorkflowEngineService.acknowledge_or_complete_recipient(recipient_item=rec, user=request.user, complete=False)
            rec.refresh_from_db()
        text = f"{choice.name}" + (f": {notes}" if notes else "")
        if self_hold and choice.kind != ActionChoice.Kind.ROUTE:
            pass
        elif choice.kind == ActionChoice.Kind.RETURN:
            if not notes:
                return JsonResponse({"ok": False, "error": "اكتب سبب الإرجاع في الملاحظات."}, status=400)
            WorkflowEngineService.reject_or_return_recipient(recipient_item=rec, user=request.user, reason=notes)
        elif choice.kind == ActionChoice.Kind.ROUTE:
            targets = list(User.objects.filter(id__in=request.POST.getlist("target_user_ids"), is_active=True))
            units = list(OrgUnit.objects.filter(id__in=request.POST.getlist("target_unit_ids"), is_active=True))
            target = targets[0] if targets else None
            if not targets and not units:
                return JsonResponse({"ok": False, "error": "اختر الشخص المطلوب التوجيه إليه."}, status=400)
            if not PermissionService.user_has_permission(
                request.user, "REFERRAL_CREATE", sector=subject.sector,
                confidentiality_rank=subject.confidentiality.rank, subject=subject,
            ) or not PermissionService.can_act_on_subject(request.user, subject):
                raise PermissionDenied("ليس لديك صلاحية توجيه الموضوع.")
            WorkflowEngineService.create_referral(
                subject=subject, referred_by=request.user,
                routing_mode=Referral.RoutingMode.PARALLEL if (len(targets) + len(units)) > 1 else Referral.RoutingMode.DIRECT,
                purpose=Referral.Purpose.FOR_EXECUTION, notes=notes, target_users=targets, target_units=units,
            )
            try:  # بعد التوجيه تنتهي خطوتي فلا يبقى زر الإجراء عندي
                if rec is None:
                    raise ValidationError("no step")
                rec.refresh_from_db()
                WorkflowEngineService.acknowledge_or_complete_recipient(
                    recipient_item=rec, user=request.user, response_notes="وجّه الموضوع إلى " + "، ".join([(t.get_full_name() or t.username) for t in targets] + [u.name for u in units]),
                    complete=True,
                )
            except ValidationError:
                pass
        elif choice.kind == ActionChoice.Kind.EXECUTE:
            WorkflowEngineService.acknowledge_or_complete_recipient(
                recipient_item=rec, user=request.user, response_notes=text, complete=True,
            )
        act = SubjectAction.objects.create(subject=subject, user=request.user, choice=choice, label=choice.name,
                                           notes=notes, target_user=target)
        _save_action_files(act, request.FILES.getlist("files"))
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)}, status=400)
    return JsonResponse({"ok": True})


def _manageable_recipients(user, subject):
    """المستلمون الذين لم ينفّذوا بعد في إحالات يحق للمستخدم سحبها أو استبدالها."""
    out = []
    refs = subject.referrals.filter(is_completed=False, is_withdrawn=False).exclude(purpose=Referral.Purpose.FOR_INFO).select_related("referred_by", "subject__confidentiality", "subject__sector")
    for ref in refs:
        if not WorkflowEngineService.can_manage_referral(user, ref):
            continue
        for rc in ref.recipients.select_related("target_user", "target_unit"):
            if rc.status in (ReferralRecipient.RecipientStatus.PENDING, ReferralRecipient.RecipientStatus.RECEIVED, ReferralRecipient.RecipientStatus.WAITING_TURN):
                out.append((ref, rc))
    return out


@login_required
def subject_referrals_manage(request, subject_id: int):
    """سحب إحالة أو استبدال مستلمها (إحالة بديلة) مع سبب إجباري."""
    subject = get_object_or_404(Subject, id=subject_id)
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بالوصول للموضوع.")
    items = _manageable_recipients(request.user, subject)
    if request.method != "POST":
        try:
            targets = [{"id": u.id, "name": (u.get_full_name() or u.username)} for u in PermissionService.get_allowed_referral_targets(request.user, subject)]
        except Exception:
            targets = []
        return JsonResponse({
            "items": [{"referral_id": r.id, "recipient_id": c.id, "name": (c.target_user.get_full_name() or c.target_user.username) if c.target_user_id else str(c.target_unit),
                       "status": c.get_status_display(), "purpose": r.get_purpose_display()} for r, c in items],
            "targets": targets,
        })
    reason = (request.POST.get("reason") or "").strip()
    mode = request.POST.get("mode")
    try:
        if mode == "withdraw":
            ref = next((r for r, c in items if r.id == int(request.POST.get("referral_id") or 0)), None)
            if ref is None:
                raise PermissionDenied("لا يمكنك سحب هذه الإحالة.")
            WorkflowEngineService.withdraw_referral(referral=ref, user=request.user, reason=reason)
        elif mode == "replace":
            rc = next((c for r, c in items if c.id == int(request.POST.get("recipient_id") or 0)), None)
            if rc is None:
                raise PermissionDenied("لا يمكنك استبدال هذا المستلم.")
            new_user = User.objects.filter(id=request.POST.get("new_user_id"), is_active=True).first()
            WorkflowEngineService.replace_recipient(recipient_item=rc, new_user=new_user, user=request.user, reason=reason, notes=request.POST.get("notes", ""))
        else:
            return JsonResponse({"ok": False, "error": "اختر سحب الإحالة أو الإحالة البديلة."}, status=400)
    except PermissionDenied as exc:
        return JsonResponse({"ok": False, "error": str(exc) or "غير مسموح."}, status=403)
    except (ValidationError, ValueError) as exc:
        return JsonResponse({"ok": False, "error": "; ".join(exc.messages) if hasattr(exc, "messages") else "بيانات غير صحيحة."}, status=400)
    return JsonResponse({"ok": True})


@login_required
def subject_timeline_json(request, subject_id: int):
    """ملخص الإجراءات والملاحظات مرتبة بالأحداث وتاريخها (لمن له صلاحية الاطلاع)."""
    subject = get_object_or_404(Subject, id=subject_id)
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بالوصول للموضوع.")
    ev = []
    nm = lambda u: (u.get_full_name() or u.username) if u else "—"
    role = lambda u: ((getattr(u, "job_display_title", "") or (u.employee.job_title if getattr(u, "employee", None) else "")) if u else "")
    act_list = list(subject.actions.all())
    for a in subject.actions.select_related("user", "target_user", "choice").prefetch_related("files"):
        txt = a.label + (f" ← {nm(a.target_user)}" if a.target_user_id else "")
        if a.choice_id and a.choice.kind == "RETURN":
            txt = f"رُفض من {nm(a.user)} ({role(a.user)}) وأُعيد للمحيل"
        ev.append((a.created_at, a.user, txt, ("السبب: " + a.notes) if (a.choice_id and a.choice.kind == "RETURN" and a.notes) else a.notes, [{"name": f.original_filename, "url": reverse("subjects:subject_action_file", args=[f.id])} for f in a.files.all()]))
    for r in subject.referrals.select_related("referred_by").prefetch_related("recipients__target_user", "recipients__target_unit"):
        tg = "، ".join(nm(x.target_user) if x.target_user_id else str(x.target_unit) for x in r.recipients.all())
        ev.append((r.created_at, r.referred_by, f"إحالة إلى {tg}، للغرض: {r.get_purpose_display()}", r.notes or "", []))
        for x in r.recipients.all():
            if r.purpose == Referral.Purpose.FOR_INFO:
                if x.status == ReferralRecipient.RecipientStatus.VIEWED_ONLY and x.responded_at:
                    ev.append((x.responded_at, x.target_user, "اطّلع على الموضوع (للعلم)", "" if x.response_notes == "تم الاطلاع للعلم" else x.response_notes, []))
                continue
            if x.received_at:
                ev.append((x.received_at, x.target_user, "استلم الموضوع", "", []))
            if x.responded_at and x.status not in (ReferralRecipient.RecipientStatus.WITHDRAWN, ReferralRecipient.RecipientStatus.RETURNED) and not any(
                aa.user_id == x.target_user_id and abs((aa.created_at - x.responded_at).total_seconds()) < 10 for aa in act_list
            ):
                ev.append((x.responded_at, x.target_user, "أنهى خطوته", x.response_notes, []))
            elif x.responded_at and x.status == ReferralRecipient.RecipientStatus.RETURNED and not subject.actions.filter(user=x.target_user, choice__kind="RETURN").exists():
                ev.append((x.responded_at, x.target_user, f"رُفض من {nm(x.target_user)} ({role(x.target_user)}) وأُعيد للمحيل", "السبب: " + (x.response_notes or ""), []))
    from audit.models import ActivityLog
    for lg in ActivityLog.objects.filter(subject=subject, action_type__in=["REFERRAL_WITHDRAWN", "REFERRAL_REPLACED"]).select_related("actor_user"):
        md = lg.metadata_json or {}
        if lg.action_type == "REFERRAL_WITHDRAWN":
            ev.append((lg.created_at, lg.actor_user, "سحب الإحالة", md.get("reason", ""), []))
        else:
            ev.append((lg.created_at, lg.actor_user, f"إحالة بديلة: من {md.get('old', '')} إلى {md.get('new', '')}", md.get("reason", ""), []))
    ev.sort(key=lambda e: e[0])
    return JsonResponse({"events": [
        {"at": timezone.localtime(e[0]).strftime("%Y-%m-%d %H:%M"), "who": nm(e[1]), "role": role(e[1]), "what": e[2], "notes": e[3], "files": e[4]} for e in ev]})

@login_required
def suspension_request(request, subject_id: int):
    """صفحة المطلوب منه: يرى المطلوب فقط ويستطيع إرسال «طلب إلغاء التعليق» لصاحب الخطوة."""
    from subjects import suspension as SU
    subject = get_object_or_404(Subject, id=subject_id)
    mine = [x for x in SU.active_for(subject) if SU.can_supply(request.user, x)]
    if not mine:
        raise PermissionDenied("لا يوجد طلب مستند موجّه إليك.")
    sent = False
    if request.method == "POST":
        SU.request_cancel(request.user, subject)
        sent = True
    secret = subject.confidentiality.overrides_hierarchy
    return render(request, "subjects/suspension_request.html", {
        "items": mine, "number": "" if secret else subject.internal_number, "sent": sent})


def _lite_status_ctx(user, subject):
    """شريط الحالة بنمط «متابعة إدارية»: الحالات التي مر بها الموضوع ومدّتها + خيارات التغيير اليدوي (نفس منطق lite)."""
    from followup.views import _status_steps, _status_options
    steps, more = _status_steps(subject)
    return {"fd_steps": steps, "fd_steps_more": more, "fd_status_options": _status_options(user, subject)}


@login_required
@require_POST
def subject_set_status(request, subject_id):
    """تغيير الحالة يدوياً من شريط الحالة: نفس transition_subject بنفس فحوصات lite."""
    from followup.views import _status_options, MANUAL_TAG
    from subjects.services import transition_subject
    subject = get_object_or_404(Subject, id=subject_id)
    if not PermissionService.can_view_subject(request.user, subject):
        raise PermissionDenied("غير مصرح لك بالوصول للموضوع.")
    back = redirect("subjects:subject_detail", subject_id=subject.id)
    new = request.POST.get("status", "")
    opt = next((o for o in _status_options(request.user, subject) if o["code"] == new), None)
    if opt is None:
        messages.error(request, "لا يمكنك تغيير الحالة إلى هذه الحالة.")
        return back
    if opt["blocked"]:
        messages.error(request, "توجد خطوات إحالة مفتوحة. أنهِها أو اسحبها أولا.")
        return back
    old = subject.get_status_display()
    try:
        transition_subject(subject, new, request.user, f"{MANUAL_TAG} من {old} إلى {opt['label']}")
    except ValidationError as e:
        messages.error(request, "; ".join(e.messages))
        return back
    messages.success(request, f"تم تغيير الحالة إلى {opt['label']}.")
    return back
