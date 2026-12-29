"""Proving a phone number with a code sent by SMS. Only a verified number can be used to
sign in, and only one account can have a number verified."""

import hmac
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext_lazy as _

from apps.audit.public import record
from common.exceptions import BusinessRuleViolation, ConflictError
from common.sms import queue_sms

from ..models import OneTimeToken, User

CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
_PURPOSE = OneTimeToken.Purpose.PHONE_VERIFICATION


class InvalidPhoneCode(BusinessRuleViolation):
    default_code = "invalid_phone_code"
    title = _("The code is incorrect or has expired.")


def _hash(token: OneTimeToken, code: str) -> str:
    # Keyed: a six-digit code could otherwise be guessed from its hash.
    return salted_hmac("identity.phone-code", f"{token.pk}:{code}", algorithm="sha256").hexdigest()


def cancel_codes(user: User) -> None:
    OneTimeToken.objects.filter(user=user, purpose=_PURPOSE, used_at__isnull=True).update(
        used_at=timezone.now()
    )


@transaction.atomic
def send_code(user: User) -> None:
    if not user.email_verified:  # each message costs money: no throwaway accounts
        raise BusinessRuleViolation(
            _("Verify your email address first."), code="email_not_verified"
        )
    if not user.phone:
        raise BusinessRuleViolation(
            _("Add a phone number first."), code="phone_required", field="phone"
        )
    if user.phone_verified_at is not None:
        raise ConflictError(_("This phone number is already verified."), code="already_verified")
    cancel_codes(user)
    code = f"{secrets.randbelow(10**6):06d}"
    token = OneTimeToken(
        user=user,
        purpose=_PURPOSE,
        expires_at=timezone.now() + CODE_TTL,
        data={"phone": user.phone, "attempts": 0},
    )
    token.token_hash = _hash(token, code)
    token.save()
    queue_sms(
        to=user.phone,
        message=_("Your Tillfree code is %(code)s. Do not share it with anyone.") % {"code": code},
    )


def verify_code(user: User, code: str, *, ip_address: str | None = None) -> User:
    with transaction.atomic():
        token = (
            OneTimeToken.objects.select_for_update()
            .filter(user=user, purpose=_PURPOSE, used_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        valid = token is not None and token.is_valid() and token.data.get("phone") == user.phone
        if (
            token is not None
            and valid
            and hmac.compare_digest(token.token_hash, _hash(token, code))
        ):
            token.used_at = timezone.now()
            token.save(update_fields=["used_at"])
            if User.objects.filter(phone=user.phone, phone_verified_at__isnull=False).exists():
                raise ConflictError(
                    _("This phone number belongs to another account."),
                    code="phone_taken",
                    field="phone",
                )
            user.phone_verified_at = timezone.now()
            user.save(update_fields=["phone_verified_at", "updated_at"])
            record(
                "user.phone_verified",
                actor_id=user.id,
                resource_type="user",
                resource_id=user.id,
                ip_address=ip_address,
            )
            return user
        if token is not None and valid:
            attempts = int(token.data["attempts"]) + 1
            token.data = {**token.data, "attempts": attempts}
            if attempts >= MAX_ATTEMPTS:
                token.used_at = timezone.now()
            token.save(update_fields=["data", "used_at"])
    # Raised after commit so the attempt counter is kept.
    raise InvalidPhoneCode(_("The code is incorrect or has expired."))
