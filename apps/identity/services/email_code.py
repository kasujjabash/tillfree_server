"""Codes sent by email: a second step for people without an authenticator app.

It proves less than the app does, because whoever reads the mailbox can also reset the
password. The access domain decides who may use it (staff, never owners or support).
Signing in is only the password: a code is asked once on each browser, which is then
remembered for ``CODE_LIFETIME``, also when people who share a computer sign out and in.
"""

import hmac
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext_lazy as _

from apps.audit.public import record
from common.exceptions import BusinessRuleViolation
from common.mail import queue_email

from ..models import AuthSession, OneTimeToken, User
from ..tokens import hash_token, new_opaque_token

CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
CODE_LIFETIME = timedelta(days=30)
_CODE = OneTimeToken.Purpose.EMAIL_CODE
_DEVICE = OneTimeToken.Purpose.DEVICE_TRUST


class InvalidEmailCode(BusinessRuleViolation):
    default_code = "invalid_email_code"
    title = _("The code is incorrect or has expired.")


@dataclass(frozen=True)
class DeviceTrust:
    cookie_name: str
    token: str


def is_fresh(entered_at: datetime | None) -> bool:
    return entered_at is not None and timezone.now() < entered_at + CODE_LIFETIME


def _cookie_name(user_id: UUID) -> str:
    return f"tillfree_device_{user_id.hex}"  # one each: several people share a computer


def _hash(token: OneTimeToken, code: str) -> str:
    # Keyed: a six-digit code could otherwise be guessed from its hash.
    return salted_hmac("identity.email-code", f"{token.pk}:{code}", algorithm="sha256").hexdigest()


@transaction.atomic
def send_code(user: User) -> None:
    """Email a new code. Earlier ones stop working."""
    if not user.email_verified:
        raise BusinessRuleViolation(
            _("Verify your email address first."), code="email_not_verified"
        )
    now = timezone.now()
    OneTimeToken.objects.filter(user=user, purpose=_CODE, used_at__isnull=True).update(used_at=now)
    code = f"{secrets.randbelow(10**6):06d}"
    token = OneTimeToken(
        user=user, purpose=_CODE, expires_at=now + CODE_TTL, data={"email": user.email}
    )
    token.token_hash = _hash(token, code)
    token.save()
    queue_email(
        to=user.email, template="identity/email/email_code", context={"user": user, "code": code}
    )


def verify_code(
    user: User, code: str, *, session_id: UUID, ip_address: str | None = None
) -> DeviceTrust:
    """Mark the session as verified. Returns what lets this browser skip the next code."""
    code = "".join(code.split())
    with transaction.atomic():
        token = (
            OneTimeToken.objects.select_for_update()
            .filter(user=user, purpose=_CODE, used_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        valid = token is not None and token.is_valid() and token.data.get("email") == user.email
        if token is not None and valid:
            now = timezone.now()
            if hmac.compare_digest(token.token_hash, _hash(token, code)):
                token.used_at = now
                token.save(update_fields=["used_at"])
                AuthSession.objects.filter(pk=session_id, user=user).update(email_code_at=now)
                if user.email_verified_at is None:  # the code proves the inbox
                    user.email_verified_at = now
                    user.save(update_fields=["email_verified_at", "updated_at"])
                record(
                    "auth.email_code.accepted",
                    actor_id=user.id,
                    resource_type="auth_session",
                    resource_id=session_id,
                    ip_address=ip_address,
                )
                return _trust_device(user, now)
            attempts = int(token.data.get("attempts", 0)) + 1
            token.data = {**token.data, "attempts": attempts}
            if attempts >= MAX_ATTEMPTS:
                token.used_at = now
            token.save(update_fields=["data", "used_at"])
        record(
            "auth.email_code.failed",
            actor_id=user.id,
            resource_type="user",
            resource_id=user.id,
            ip_address=ip_address,
        )
    # Raised after commit so the attempt counter is kept.
    raise InvalidEmailCode(_("The code is incorrect or has expired."), field="code")


def _trust_device(user: User, now: datetime) -> DeviceTrust:
    raw, token_hash = new_opaque_token()
    devices = OneTimeToken.objects.filter(user=user, purpose=_DEVICE)
    devices.filter(expires_at__lte=now).delete()
    OneTimeToken.objects.create(
        user=user, purpose=_DEVICE, token_hash=token_hash, expires_at=now + CODE_LIFETIME
    )
    return DeviceTrust(cookie_name=_cookie_name(user.id), token=raw)


def recognise_device(session_id: UUID, cookies: Mapping[str, str]) -> None:
    """After signing in: carry over the code this person entered on this browser earlier."""
    session = AuthSession.objects.get(pk=session_id)
    raw = cookies.get(_cookie_name(session.user_id))
    if not raw:
        return
    device = OneTimeToken.objects.filter(
        user_id=session.user_id, purpose=_DEVICE, token_hash=hash_token(raw)
    ).first()
    if device is not None and device.is_valid():
        session.email_code_at = device.expires_at - CODE_LIFETIME  # never extended
        session.save(update_fields=["email_code_at", "updated_at"])
