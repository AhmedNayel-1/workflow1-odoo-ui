import importlib
from django.test import TestCase
from django.apps import apps as dj_apps
from django.contrib.auth import get_user_model
from core.modules import user_module_keys


class GrantMigration(TestCase):
    def test_existing_null_users_get_followup(self):
        U = get_user_model()
        a = U.objects.create_user("mig_a", password="x"); a.allowed_modules = None; a.save()
        b = U.objects.create_user("mig_b", password="x"); b.allowed_modules = "administration"; b.save()
        importlib.import_module("accounts.migrations.0005_grant_followup_default").grant(dj_apps, None)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertIn("followup", user_module_keys(a))
        self.assertEqual(b.allowed_modules, "administration")
