"""عرض سجلات التدقيق بشكل مقروء: من فعل ماذا، على أي كيان، ومتى، وما التغيير (قبل/بعد).
عرض فقط: لا يغيّر ما يُسجَّل ولا الصلاحيات."""
from django.urls import reverse

ACTION_LABELS = {
    # AuditLog
    "LOGIN_SUCCESS": "تسجيل دخول", "LOGOUT": "تسجيل خروج", "DEV_SWITCH_USER": "تبديل مستخدم (وضع التطوير)",
    "DOCUMENT_CREATED": "تسجيل مستند جديد", "DOCUMENT_PREVIEW": "معاينة مستند", "DOCUMENT_EXPORT_PDF": "تصدير مستند PDF",
    "DOCUMENT_VERSION_CREATED": "إصدار نسخة مستند", "DOCUMENT_VERSION_APPROVED": "اعتماد نسخة مستند",
    "ATTACHMENT_DOWNLOAD": "تنزيل مرفق", "ATTACHMENT_INTEGRITY_FAILED": "فشل فحص سلامة مرفق",
    "UNAUTHORIZED_ATTACHMENT_ACCESS": "محاولة وصول مرفوضة إلى مرفق", "UNAUTHORIZED_DOCUMENT_ACCESS": "محاولة وصول مرفوضة إلى مستند",
    "UNAUTHORIZED_DB_ADMIN_ACCESS": "محاولة وصول مرفوضة لإدارة قاعدة البيانات",
    "SUBJECT_CLOSED": "إغلاق موضوع", "SUBJECT_ACCESS_GRANT": "منح اطلاع استثنائي على موضوع", "SUBJECT_EXPORT_PDF": "تصدير موضوع PDF",
    "DECISION_ISSUED": "إصدار قرار", "USER_CREATED": "إنشاء مستخدم", "USER_DELETED": "حذف مستخدم",
    "USER_DEACTIVATED_PROTECTED": "محاولة إيقاف حساب محمي", "TOGGLE_USER_ACTIVE": "تفعيل/إيقاف مستخدم",
    "ASSIGN_ROLE": "إسناد دور", "REMOVE_ROLE": "إزالة دور", "UPDATE_ROLE_FLAG": "تعديل ضابط دور", "SET_MODULES": "ضبط وحدات المستخدم",
    "CREATE_DELEGATION": "إنشاء تفويض", "REVOKE_DELEGATION": "إلغاء تفويض", "COMPANY_CREATED": "إضافة شركة",
    "ORG_UNIT_MOVED": "نقل وحدة تنظيمية", "USER_UNIT_MOVED": "نقل مستخدم لوحدة أخرى",
    "DB_ADMIN_ADD_TX_TYPE": "إضافة نوع معاملة (إدارة القاعدة)", "DB_ADMIN_DELETE_ROW": "حذف صف (إدارة القاعدة)", "DB_JSON_EXPORT": "تصدير قاعدة البيانات JSON",
    # ActivityLog
    "SUBJECT_CREATED": "إنشاء موضوع", "SUBJECT_UPDATED": "تعديل بيانات موضوع", "SUBJECT_STATUS_CHANGED": "تغيير حالة موضوع",
    "SUBJECT_SUSPENDED": "تعليق موضوع", "SUBJECT_REOPENED": "إعادة فتح موضوع", "SUBJECT_TAKEOVER": "استلام موضوع بالإنابة",
    "SUSPENSION_FULFILLED": "استيفاء ما علّق الموضوع", "DOCUMENT_LINKED": "ربط مستند بموضوع", "DOCUMENT_ATTACHED": "رفع مستند على موضوع",
    "REFERRAL_CREATED": "إحالة موضوع", "REFERRAL_FOR_INFO": "إحالة للعلم", "REFERRAL_RECEIVED": "استلام إحالة",
    "REFERRAL_RESPONDED": "إتمام رد على إحالة", "REFERRAL_RETURNED": "إرجاع إحالة للمُحيل", "REFERRAL_WITHDRAWN": "سحب إحالة",
    "REFERRAL_REPLACED": "استبدال إحالة", "REFERRAL_REASSIGNED": "نقل إحالة لمستلم آخر", "VIEWED_FOR_INFO": "اطلاع (للعلم)",
    "MEMO_CREATED": "إعداد مذكرة", "MEMO_APPROVED": "اعتماد مذكرة", "ANNOTATION_ADDED": "إضافة تأشيرة", "NOTICE_RECORDED": "تسجيل إخطار",
    "OUTGOING_RECORDED": "تسجيل مراسلة صادرة", "OUTGOING_SENT_CONFIRMED": "تأكيد إرسال مراسلة", "OUTGOING_REPLY_RECORDED": "تسجيل ورود رد",
    "DECISION_DRAFTED": "إعداد قرار", "DECISION_DISTRIBUTED": "توزيع قرار", "DECISION_EXECUTION_RECORDED": "تسجيل تنفيذ قرار",
    "COMMITTEE_RESOLUTION": "تسجيل قرار لجنة", "TASK_CREATED": "إسناد مهمة", "TASK_UPDATED": "تحديث مهمة",
    "WORKFLOW_TEMPLATE_APPLIED": "تطبيق مسار عمل", "SLA_ESCALATED": "تصعيد لتجاوز المهلة",
}
KEY_LABELS = {
    "title": "العنوان", "description": "الوصف", "keywords": "الكلمات المفتاحية", "role": "الدور", "unit": "الوحدة", "parent": "الجهة الأم",
    "is_active": "مفعّل", "allowed_modules": "الوحدات المسموحة", "status": "الحالة", "internal_number": "الرقم", "filename": "الملف",
    "document": "المستند", "version": "النسخة", "to_user": "إلى المستخدم", "from_user": "من المستخدم", "delegator": "المُفوِّض",
    "code": "الكود", "flag": "الضابط", "exceptional": "استثنائي", "access_type": "نوع الاطلاع", "tables_exported": "عدد الجداول المصدّرة",
    "decision_number": "رقم القرار", "confidentiality": "السرية", "attachments_count": "عدد المرفقات", "subject_id": "رقم الموضوع", "username": "اسم المستخدم",
}
MODEL_LABELS = {"Subject": "موضوع", "Document": "مستند", "User": "مستخدم", "Attachment": "مرفق", "Decision": "قرار", "OrgUnit": "وحدة تنظيمية",
                "Company": "شركة", "Delegation": "تفويض", "Role": "دور", "DocumentVersion": "نسخة مستند"}
OUTCOMES = {"SUCCESS": "نجحت", "DENIED": "مرفوضة", "ERROR": "خطأ"}


def action_label(code):
    return ACTION_LABELS.get(code, code)


def _val(v):
    if v is True:
        return "نعم"
    if v is False:
        return "لا"
    if v in (None, "", [], {}):
        return "—"
    if isinstance(v, (list, tuple)):
        return "، ".join(str(x) for x in v)
    return str(v)


def changes(before, after, meta_changes=None):
    """قائمة (اسم الحقل، قبل، بعد). قبل = None يعني: لم تُسجَّل قيمة سابقة."""
    out = []
    for k, pair in (meta_changes or {}).items():
        out.append((KEY_LABELS.get(k, k), _val(pair[0]), _val(pair[1])))
    before, after = before or {}, after or {}
    for k in list(before) + [k for k in after if k not in before]:
        out.append((KEY_LABELS.get(k, k), _val(before[k]) if k in before else None, _val(after[k]) if k in after else None))
    return out


def actor_info(user):
    if not user:
        return {"name": "النظام", "role": ""}
    role = getattr(user, "job_display_title", "") or ""
    if not role:
        emp = getattr(user, "employee", None)
        role = getattr(emp, "job_title", "") if emp else ""
    return {"name": user.get_full_name() or user.username, "role": role}


def subject_ref(s):
    return {"label": f"{s.internal_number} — {s.title}", "url": reverse("subjects:subject_detail", args=[s.id])}


def decorate_audit(logs):
    """يضيف لكل سجل تدقيق: المنفِّذ والدور، تسمية العملية، الكيان (مع رابط إن وُجد)، وتفاصيل التغيير."""
    from documents.models import Document
    from subjects.models import Subject
    sid = {int(l.object_id) for l in logs if l.model_name == "Subject" and str(l.object_id).isdigit()}
    did = {int(l.object_id) for l in logs if l.model_name == "Document" and str(l.object_id).isdigit()}
    subs = {s.id: s for s in Subject.objects.filter(id__in=sid)} if sid else {}
    docs = {d.id: d for d in Document.objects.filter(id__in=did)} if did else {}
    for l in logs:
        l.actor = actor_info(l.actor_user)
        l.action_ar = action_label(l.action)
        l.outcome_ar = OUTCOMES.get(l.outcome, l.outcome)
        ent = {"type": MODEL_LABELS.get(l.model_name, l.model_name), "label": "", "url": ""}
        oid = int(l.object_id) if str(l.object_id).isdigit() else None
        if l.model_name == "Subject" and oid in subs:
            r = subject_ref(subs[oid]); ent["label"], ent["url"] = r["label"], r["url"]
        elif l.model_name == "Document" and oid in docs:
            d = docs[oid]; ent["label"] = f"{d.internal_number} — {d.title}"; ent["url"] = reverse("documents:document_detail", args=[d.id])
        elif l.object_id:
            ent["label"] = f"#{l.object_id}"
        l.entity = ent
        l.changes = changes(l.before_state, l.after_state)
    return logs


def decorate_activity(events):
    for e in events:
        e.actor = actor_info(e.actor_user)
        e.action_ar = action_label(e.action_type)
        md = e.metadata_json or {}
        e.changes = changes(None, None, md.get("changes"))
        e.status_ar = md.get("status", "")
        e.subject_ref = subject_ref(e.subject)
    return events
