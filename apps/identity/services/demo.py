"""Accounts for trying Tillfree on a developer's computer. Refused outside development."""

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from common.crypto import encrypt

from ..models import TOTPDevice, User

DEMO_DOMAIN = "demo.tillfree.test"  # .test can never receive real email


def ensure_demo_user(
    name: str, *, full_name: str, password: str, totp_secret: str | None = None
) -> User:
    """Create the account, or reset its password and two-step key."""
    if not settings.DEBUG:
        raise ImproperlyConfigured("Demo accounts exist only in development.")
    email = f"{name}@{DEMO_DOMAIN}"
    user = User.objects.filter(email=email).first() or User(email=email)
    validate_password(password, user=user)
    user.full_name, user.is_active = full_name, True
    user.email_verified_at = user.email_verified_at or timezone.now()
    user.set_password(password)
    user.save()
    TOTPDevice.objects.filter(user=user).delete()
    if totp_secret:
        TOTPDevice.objects.create(
            user=user, encrypted_secret=encrypt(totp_secret), confirmed_at=timezone.now()
        )
    return user
