def creator_only_edit_ok(user, subject):
    """قاعدة أحمد: يعدّل بيانات الموضوع منشئه، أو من يحمل تفويضاً ساريا منه يشمل SUBJECT_EDIT
    (نموذج Delegation الموجود). المدير (superuser/مدير النظام) يبقى كما هو.
    تحل محل صلاحية SUBJECT_EDIT (قرار أحمد)."""
    if getattr(user, "is_superuser", False) or getattr(user, "is_system_admin", False):
        return True
    cid = subject.created_by_id
    if not cid:
        return False
    if cid == user.id:
        return True
    from accounts.services import PermissionService
    for d in PermissionService.get_active_delegations_for_delegate(user):
        if d.delegator_id != cid or not d.allows("SUBJECT_EDIT"):
            continue
        if subject.confidentiality.overrides_hierarchy and not d.allow_confidential:
            continue
        if d.scope_unit and subject.org_unit_id and subject.org_unit_id not in d.scope_unit.get_descendant_ids():
            continue
        return True
    return False


def reopen_rule_ok(user, subject):
    """إعادة فتح موضوع مغلق: من أغلقه، أو منشئه، أو المدير. تحل محل SUBJECT_REOPEN (قرار أحمد)."""
    if getattr(user, "is_superuser", False) or getattr(user, "is_system_admin", False):
        return True
    return user.id in {subject.closed_by_id, subject.created_by_id} - {None}


RESUME_ROLES = {"SUPERVISOR", "GENERAL_MANAGER", "SECTOR_HEAD", "CHAIRMAN", "SECRETARIAT"}


def resume_rule_ok(user, subject):
    """استئناف موضوع معلّق (قرار أحمد): الموظف صاحب الموضوع، أو مشرفه المباشر (نفس وحدته)، أو أي مدير أعلى منه في الهرم،
    أو سكرتارية أيٍّ منهم (مفوَّض بصلاحية الإحالة). مع بقاء صلاحية SUBJECT_SUSPEND."""
    from accounts.services import PermissionService
    from subjects.action_access import eff_users
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    if getattr(user, "is_superuser", False) or getattr(user, "is_system_admin", False):
        return True
    actors = eff_users(user)  # المستخدم نفسه + من يعمل نيابة عنهم بتفويض نشط
    rank = subject.confidentiality.rank
    if not any(PermissionService.user_has_permission(u, "SUBJECT_SUSPEND", sector=subject.sector, confidentiality_rank=rank, subject=subject) for u in actors):
        return False
    if PermissionService.can_act_on_subject(user, subject):
        return True
    holder = subject.current_owner
    hu = getattr(holder, "current_unit", None)
    if hu is None:
        return False
    for u in actors:
        uu = getattr(u, "current_unit", None)
        if uu is not None and (uu.id == hu.id or uu.is_ancestor_of(hu)) and PermissionService.get_effective_role_codes(u) & RESUME_ROLES:
            return True
    return False


_LABELS = {"title": "العنوان", "description": "الوصف", "keywords": "الكلمات المفتاحية"}


def update_diff_text(log):
    """نص موحّد لسجل SUBJECT_UPDATED: «العنوان: القديم ← الجديد؛ ...». فاضي لو لا تفاصيل."""
    ch = (getattr(log, "metadata_json", None) or {}).get("changes") or {}
    return "؛ ".join(f"{_LABELS.get(k, k)}: {(v[0] or '—')} ← {(v[1] or '—')}"
                     for k, v in ch.items() if isinstance(v, (list, tuple)) and len(v) == 2)
