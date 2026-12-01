from django.db import migrations


def grant(apps, schema_editor):
    """يمنح «متابعة إدارية» لمن لم تُحدَّد له قائمة تطبيقات (NULL) مع الإبقاء على الافتراضي.
    من حدّد له المدير قائمة لا يُمس. آمن للتكرار."""
    from core.app_registry import APPS
    User = apps.get_model("accounts", "User")
    keys = [a["key"] for a in APPS if a.get("default")] + ["followup"]
    User.objects.filter(allowed_modules__isnull=True, is_superuser=False).update(
        allowed_modules=",".join(dict.fromkeys(keys)))


class Migration(migrations.Migration):
    dependencies = [("accounts", "0004_user_allowed_modules")]
    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
