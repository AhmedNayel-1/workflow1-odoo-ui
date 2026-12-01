"""سجل التطبيقات (الوحدات) لشاشة التطبيقات وصلاحية الوصول إليها.

إضافة تطبيق جديد = إدخال واحد هنا:
  key: مفتاح ثابت يُخزَّن في صلاحيات المستخدم.
  name/icon/url_name: ما يظهر على البلاطة ورابط فتحه.
  prefixes: بادئات المسارات (مثل "/archive/") التي تتبع التطبيق وتُحجب عن غير المصرّح لهم.
  shared: تعبيرات نمطية لمسارات مشتركة (إشعارات، محادثات، تنزيل مرفق) يسمح بها لمن يملك التطبيق.
  catch_all: التطبيق الذي يملك كل مسار لا تدّعيه بادئة تطبيق آخر (التطبيق الحالي فقط).
  default: يظهر افتراضياً لمن لم تُحدَّد له قائمة تطبيقات (False للتطبيقات الجديدة حتى يمنحها المدير).
  launcher_check: اسم شرط إضافي لظهور البلاطة على شاشة التطبيقات (اختياري).
"""

APPS = (
    {
        "key": "admin_comms",
        "name": "الاتصالات الإدارية",
        "url_name": "core:dashboard",
        "icon": "inbox",
        "img": "img/odoo-icons/51c263e8.jpg",
        "prefixes": (),
        "catch_all": True,
        "default": True,
    },
    {
        "key": "followup",
        "name": "متابعة إدارية",
        "url_name": "followup:home",
        "icon": "app_followup",
        "prefixes": ("/followup/",),
        "shared": (
            r"^/notifications/",
            r"^/chat/",
            r"^/subjects/\d+/timeline-json/$",
            r"^/documents/attachments/\d+/(download|preview)/$",
        ),
        "default": False,
    },
    {
        "key": "administration",
        "name": "الإدارة",
        "url_name": "core:admin_home",
        "icon": "app_settings",
        "prefixes": ("/administration/", "/settings/", "/db-admin/", "/guide/", "/organization/", "/audit/", "/workflow/templates/"),
        "default": True,
        "launcher_check": "can_open_admin",
    },
)
