"""Production. Values come from the environment / secrets manager; unsafe defaults are refused."""

from django.core.exceptions import ImproperlyConfigured

from .base import *

DEBUG = False

if len(SECRET_KEY) < 50 or SECRET_KEY.startswith(("dev-", "testing-")):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be a random value of at least 50 characters."
    )

if not JWT_SIGNING_KEYS:
    raise ImproperlyConfigured("JWT_SIGNING_KEYS must be set in production (kid:secret,...).")
if not FIELD_ENCRYPTION_KEYS:
    raise ImproperlyConfigured("FIELD_ENCRYPTION_KEYS must be set in production (Fernet keys).")
if not DATA_MASTER_KEYS or not LOOKUP_HASH_KEY:
    raise ImproperlyConfigured(
        "DATA_MASTER_KEYS (kid:key,...) and LOOKUP_HASH_KEY must be set in production; "
        "they protect patient data."
    )

if FILE_SCANNER.endswith("NoScanner") and not env_bool("FILES_ALLOW_UNSCANNED", False):
    raise ImproperlyConfigured(
        "Uploaded files must be malware-scanned in production. Configure FILE_SCANNER "
        "(e.g. ClamdScanner) or explicitly accept the risk with FILES_ALLOW_UNSCANNED=true."
    )
if STORAGE_BACKEND.endswith(("InMemoryObjectStorage", "LocalObjectStorage")):
    raise ImproperlyConfigured("STORAGE_BACKEND must be persistent object storage in production.")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "")
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must be set in production.")

# A connection pool is the default under ASGI, where persistent connections are not reused.
DATABASES = {"default": database_config(pool=env_bool("DB_POOL", True))}

# TLS is terminated at the load balancer.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
REST_FRAMEWORK["NUM_PROXIES"] = env_int("DRF_NUM_PROXIES", 1)
SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
SECURE_REDIRECT_EXEMPT = [r"^health/"]  # internal load-balancer probes
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = env_int("DJANGO_HSTS_SECONDS", 60 * 60 * 24 * 30)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = False  # enable once the domain setup is stable
SILENCED_SYSTEM_CHECKS = ["security.W021"]  # the preload decision above is deliberate
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", "")

STORAGES["staticfiles"] = {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"}
