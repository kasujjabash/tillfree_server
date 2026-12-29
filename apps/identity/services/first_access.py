"""Temporary passwords: how someone without a working inbox gets in the first time.

Whoever invited them passes the password on. It opens nothing by itself: signing in with it
answers with the invitation's token, and the person then chooses a password of their own.
No account exists until they do.
"""

import secrets
from datetime import datetime

from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from common.crypto import decrypt, encrypt

from ..models import FirstAccess, User

# No letters or digits that are easily confused when read out: I, L, O, 0, 1.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LENGTH = 12


def _clean(typed: str) -> str:
    return "".join(c for c in typed.upper() if c.isalnum())


@transaction.atomic
def issue(*, email: str, token: str, reference: str, expires_at: datetime) -> str:
    """A new password for ``email``; ``reference`` names what it is for, and a new one
    replaces the old. The password is returned once and never stored readable."""
    password = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    FirstAccess.objects.filter(expires_at__lte=timezone.now()).delete()
    FirstAccess.objects.update_or_create(
        reference=reference,
        defaults={
            "email": email,
            "password": make_password(password),
            "token": encrypt(token),
            "expires_at": expires_at,
        },
    )
    return "-".join(password[i : i + 4] for i in range(0, LENGTH, 4))


def redeem(email: str, typed: str) -> str | None:
    """The token behind a temporary password, for someone without an account."""
    password = _clean(typed)
    if len(password) != LENGTH or User.objects.filter(email=email).exists():
        return None
    for row in FirstAccess.objects.filter(email=email, expires_at__gt=timezone.now())[:5]:
        if check_password(password, row.password):
            return decrypt(row.token)
    return None


def withdraw(reference: str) -> None:
    FirstAccess.objects.filter(reference=reference).delete()
