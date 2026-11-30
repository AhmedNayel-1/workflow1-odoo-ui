"""
البيانات المرجعية والترقيم المتزامن الآمن وسجل الأخطاء التقنية.
"""
from django.db import models, transaction
from django.utils import timezone


class ConfidentialityLevel(models.Model):
    """درجات السرية (عادي، سري، سري للغاية، قابلة للتوسع)."""
    code = models.CharField("الكود", max_length=30, unique=True)
    name = models.CharField("المسمى", max_length=100)
    rank = models.PositiveSmallIntegerField(
        "المستوى الرقمي",
        default=1,
        help_text="1=عادي، 2=سري، 3=سري للغاية",
    )
    overrides_hierarchy = models.BooleanField(
        "يمنع الاطلاع الهرمي تلقائياً",
        default=False,
        help_text="إذا فُعّل، يُمنع الاطلاع الهرمي ويُشترط تصريح صريح أو إحالة مباشرة.",
    )
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "درجة سرية"
        verbose_name_plural = "درجات السرية"
        ordering = ["rank", "id"]

    def __str__(self):
        return self.name


class PriorityLevel(models.Model):
    """درجات الأولوية القابلة للتعديل من واجهة الإدارة."""
    code = models.CharField("الكود", max_length=30, unique=True)
    name = models.CharField("المسمى", max_length=100)
    rank = models.PositiveSmallIntegerField("الترتيب", default=1)
    sla_days = models.PositiveSmallIntegerField("مهلة الإنجاز الافتراضية (أيام)", default=7)
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "درجة أولوية"
        verbose_name_plural = "درجات الأولوية"
        ordering = ["rank"]

    def __str__(self):
        return self.name


class TransactionType(models.Model):
    """أنواع المعاملات والموضوعات (نقل، جزاء، علاوة، إسكان، بيان عاجل...)."""
    code = models.CharField("الكود", max_length=50, unique=True)
    name = models.CharField("نوع المعاملة", max_length=150)
    sector = models.ForeignKey(
        "organization.Sector",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="القطاع المختص",
    )
    requires_committee = models.BooleanField("يتطلب عرض على لجنة", default=False)
    requires_decision = models.BooleanField("يتطلب قراراً إدارياً للإغلاق", default=False)
    requires_execution_proof = models.BooleanField("يتطلب إثبات تنفيذ للإغلاق", default=False)
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "نوع معاملة"
        verbose_name_plural = "أنواع المعاملات"
        ordering = ["name"]

    def __str__(self):
        return self.name


class DocumentType(models.Model):
    """أنواع المستندات المرجعية."""
    code = models.CharField("الكود", max_length=50, unique=True)
    name = models.CharField("نوع المستند", max_length=150)
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "نوع مستند"
        verbose_name_plural = "أنواع المستندات"
        ordering = ["name"]

    def __str__(self):
        return self.name


class SuspensionReason(models.Model):
    """أسباب التعليق المرجعية القابلة للتحديث مع حفظ القيم القديمة تاريخياً."""
    code = models.CharField("الكود", max_length=50, unique=True)
    name = models.CharField("سبب التعليق", max_length=200)
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "سبب تعليق"
        verbose_name_plural = "أسباب التعليق"
        ordering = ["name"]

    def __str__(self):
        return self.name


class RetentionPolicy(models.Model):
    """سياسة الاحتفاظ بالمستندات والسجلات وفق لوائح الشركة."""
    code = models.CharField("الكود", max_length=50, unique=True)
    name = models.CharField("اسم السياسة", max_length=150)
    retention_years = models.PositiveSmallIntegerField("مدة الاحتفاظ (سنوات)", default=10)
    allow_auto_disposal = models.BooleanField(
        "يسمح بالإتلاف الآلي",
        default=False,
        help_text="افتراضياً False لمنع الحذف الآلي دون اعتماد رسمي.",
    )
    description = models.TextField("الضوابط والوصف", blank=True)
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "سياسة احتفاظ"
        verbose_name_plural = "سياسات الاحتفاظ"

    def __str__(self):
        return f"{self.name} ({self.retention_years} سنة)"


class SystemSequence(models.Model):
    """
    جدول الترقيم التسلسلي الآمن ضد التزامن (Concurrency-Safe Numbering).
    يستخدم select_for_update داخل معاملة قاعدة بيانات لمنع تكرار الأرقام عند التزاحم.
    """
    key = models.CharField("مفتاح الترقيم", max_length=50)
    year = models.PositiveIntegerField("السنة")
    prefix = models.CharField("البادئة", max_length=20)
    last_number = models.PositiveIntegerField("آخر رقم", default=0)

    class Meta:
        verbose_name = "تسلسل رقمي"
        verbose_name_plural = "التسلسلات الرقمية"
        unique_together = [("key", "year")]

    @classmethod
    def next_number(cls, key: str, prefix: str) -> str:
        current_year = timezone.now().year
        with transaction.atomic():
            seq, _ = cls.objects.select_for_update().get_or_create(
                key=key,
                year=current_year,
                defaults={"prefix": prefix, "last_number": 0},
            )
            seq.last_number += 1
            seq.save(update_fields=["last_number"])
            return f"{seq.prefix}-{current_year}-{seq.last_number:05d}"

    @classmethod
    def next_serial(cls, key: str, prefix: str):
        """يعيد (السنة، الرقم التسلسلي التالي) من العدّاد المقفول، لصيغ ترقيم مركّبة."""
        current_year = timezone.now().year
        with transaction.atomic():
            seq, _ = cls.objects.select_for_update().get_or_create(
                key=key, year=current_year, defaults={"prefix": prefix, "last_number": 0},
            )
            seq.last_number += 1
            seq.save(update_fields=["last_number"])
            return current_year, seq.last_number

    @classmethod
    def sync_all(cls) -> dict:
        """رفع العدادات إلى أعلى رقم موجود فعلاً حتى لا تتصادم الأرقام بعد إدخال بيانات يدوياً أو بالبذر."""
        import re
        from django.apps import apps
        sources = [
            ("SUBJECT", "SUB", "subjects.Subject", "internal_number"),  # الأرقام القديمة SUB-
            ("DOCUMENT", "DOC", "documents.Document", "internal_number"),
            ("DECISION", "DEC", "decisions.Decision", "decision_number"),
            ("MEMO", "MEM", "subjects.Memo", "memo_number"),
        ]
        result = {}
        # أرقام الموضوعات الجديدة: IN/OUT/INT-YYYY-00001، أو IN-<الرقم الورقي>-0001 (عدّاد السنة الحالية)
        subj_model = apps.get_model("subjects.Subject")
        current_year = timezone.now().year
        for pfx in ("IN", "OUT", "INT"):
            best = {}
            for value in subj_model.objects.filter(internal_number__startswith=pfx + "-").values_list("internal_number", flat=True):
                m = re.match(rf"^{pfx}-(\d{{4}})-(\d{{5,}})$", value or "")
                if m:
                    year, num = int(m.group(1)), int(m.group(2))
                else:
                    m = re.match(rf"^{pfx}-.+-(\d{{4,}})$", value or "")
                    if not m:
                        continue
                    year, num = current_year, int(m.group(1))
                best[year] = max(best.get(year, 0), num)
            for year, num in best.items():
                seq, _ = cls.objects.get_or_create(key=f"SUBJECT_{pfx}", year=year, defaults={"prefix": pfx, "last_number": 0})
                if seq.last_number < num:
                    seq.last_number = num
                    seq.save(update_fields=["last_number"])
                    result[f"SUBJECT_{pfx}-{year}"] = num
        for key, prefix, model_label, field in sources:
            model = apps.get_model(model_label)
            best = {}
            for value in model.objects.values_list(field, flat=True):
                m = re.match(rf"^{prefix}-(\d{{4}})-(\d+)$", value or "")
                if m:
                    year, num = int(m.group(1)), int(m.group(2))
                    best[year] = max(best.get(year, 0), num)
            for year, num in best.items():
                seq, _ = cls.objects.get_or_create(key=key, year=year, defaults={"prefix": prefix, "last_number": 0})
                if seq.last_number < num:
                    seq.last_number = num
                    seq.save(update_fields=["last_number"])
                    result[f"{key}-{year}"] = num
        return result


class SystemErrorLog(models.Model):
    """
    سجل الأخطاء التقنية والعمليات غير المكتملة (مثل فشل إشعار أو تكامل)
    بحيث لا يؤدي فشل الإشعار إلى إلغاء إحالة أو قرار صحيح.
    """
    component = models.CharField("المكون", max_length=100)
    operation = models.CharField("العملية", max_length=150)
    error_message = models.TextField("تفاصيل الخطأ")
    reference_type = models.CharField("نوع الكيان", max_length=80, blank=True)
    reference_id = models.CharField("معرّف الكيان", max_length=80, blank=True)
    is_resolved = models.BooleanField("تمت المعالجة", default=False)
    created_at = models.DateTimeField("وقت الحدوث", auto_now_add=True)

    class Meta:
        verbose_name = "سجل أخطاء تقنية"
        verbose_name_plural = "سجل الأخطاء التقنية"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.component}: {self.operation} ({self.created_at:%Y-%m-%d %H:%M})"


class MemoTypeRef(models.Model):
    """أنواع المذكرات الرسمية القابلة للإضافة والتعديل والحذف من الإعدادات."""
    code = models.CharField("الكود", max_length=60, unique=True)
    name = models.CharField("نوع المذكرة", max_length=150)
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "نوع مذكرة مرجعي"
        verbose_name_plural = "أنواع المذكرات المرجعية"
        ordering = ["id"]

    def __str__(self):
        return self.name


class MemoRecipientRef(models.Model):
    """الجهات / المسؤولون الموجه إليهم المذكرات (قابل للتعديل من الإعدادات)."""
    code = models.CharField("الكود", max_length=60, unique=True)
    name = models.CharField("الجهة / المسؤول", max_length=180)
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "جهة موجه إليها مذكرة"
        verbose_name_plural = "الجهات الموجه إليها المذكرات"
        ordering = ["id"]

    def __str__(self):
        return self.name



class ActionChoice(models.Model):
    """خيارات «ماذا فعل الموظف» في نافذة الإجراء، قابلة للتعديل من الإعدادات."""
    class Kind(models.TextChoices):
        NOTE = "NOTE", "تسجيل فقط (يبقى الموضوع عندي)"
        EXECUTE = "EXECUTE", "تنفيذ (إنهاء خطوتي)"
        ROUTE = "ROUTE", "توجيه لشخص"
        RETURN = "RETURN", "إرجاع للمحيل"

    code = models.CharField("الكود", max_length=50, unique=True)
    name = models.CharField("الإجراء", max_length=150)
    kind = models.CharField("النوع", max_length=10, choices=Kind.choices, default=Kind.EXECUTE)
    sort_order = models.PositiveSmallIntegerField("الترتيب", default=10)
    is_active = models.BooleanField("مفعل", default=True)

    class Meta:
        verbose_name = "خيار إجراء"
        verbose_name_plural = "خيارات الإجراءات"
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.name
