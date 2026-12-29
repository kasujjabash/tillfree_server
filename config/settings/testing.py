"""Automated tests. Uses the same PostgreSQL roles and RLS policies as production."""

from .base import *

DEBUG = False
SECRET_KEY = "testing-only-secret-key-" + "x" * 40
JWT_SIGNING_KEYS, FIELD_ENCRYPTION_KEYS = fill_dev_keys(SECRET_KEY)
JWT_ACTIVE_KEY_ID = "dev"
DATA_MASTER_KEYS, LOOKUP_HASH_KEY = fill_dev_data_keys(SECRET_KEY)
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
FRONTEND_URL = "https://app.test"
STORAGE_BACKEND = "apps.documents.storage.InMemoryObjectStorage"
FILE_SCANNER = "apps.documents.inspection.NoScanner"
SMS_BACKEND = "apps.notifications.sms.ConsoleSmsGateway"
ALLOWED_HOSTS = ["testserver", "localhost"]
APP_ENVIRONMENT = "testing"

# Fast hashing in tests only; production uses Argon2id (see base.py).
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

CELERY_BROKER_URL = "memory://"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

API_DOCS_ENABLED = True

# A throwaway tenant-scoped model used to prove the tenancy machinery end to end.
INSTALLED_APPS = [*INSTALLED_APPS, "tests.tenancy_app"]

MIDDLEWARE = [m for m in MIDDLEWARE if not m.startswith("whitenoise.")]

# The 5 s API statement timeout is right for production but too tight for creating and
# migrating the test database on slow machines.
DATABASES["default"]["OPTIONS"]["options"] = (
    "-c statement_timeout=120000 -c idle_in_transaction_session_timeout=120000"
)

LOGGING = build_logging_config(json_logs=False, level="WARNING")
