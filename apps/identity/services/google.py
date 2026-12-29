"""Continue with Google: the browser gets an ID token from Google and sends it here.

The token's signature, audience, issuer and expiry are checked against Google's published
keys. A Google account is linked to an existing Tillfree account only when both sides have
verified the same email address. Two-step verification still applies afterwards.
"""

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jwt
import structlog
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.audit.public import record
from common.exceptions import BusinessRuleViolation, ConflictError, NotFoundError

from ..models import ExternalIdentity, User, UserManager
from .authentication import LoginResult, finish_first_factor
from .sessions import ClientInfo

logger = structlog.get_logger("tillfree.identity")

JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ["accounts.google.com", "https://accounts.google.com"]


class InvalidGoogleToken(BusinessRuleViolation):
    default_code = "invalid_google_token"
    title = _("Google sign-in did not work. Try again.")


@dataclass(frozen=True)
class GoogleProfile:
    subject: str
    email: str
    full_name: str


@lru_cache(maxsize=1)
def _keys() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(JWKS_URL, cache_keys=True, lifespan=3600, timeout=5)


def signing_key(credential: str) -> Any:
    return _keys().get_signing_key_from_jwt(credential).key


def read_token(credential: str) -> GoogleProfile:
    try:
        claims = jwt.decode(
            credential,
            signing_key(credential),
            algorithms=["RS256"],
            audience=settings.GOOGLE_CLIENT_ID,
            issuer=ISSUERS,
            leeway=30,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        # The reason only: the token itself identifies a person.
        logger.warning("google_token_rejected", reason=type(exc).__name__)
        raise InvalidGoogleToken(_("Google sign-in did not work. Try again.")) from exc
    if claims.get("email_verified") is not True or not claims.get("email"):
        raise InvalidGoogleToken(_("Your Google account has no verified email address."))
    return GoogleProfile(
        subject=str(claims["sub"]),
        email=UserManager.normalize_email(str(claims["email"])),
        full_name=str(claims.get("name", ""))[:200],
    )


def _link(user: User, profile: GoogleProfile, *, ip_address: str | None) -> None:
    ExternalIdentity.objects.create(
        user=user, provider=ExternalIdentity.Provider.GOOGLE, subject=profile.subject
    )
    record(
        "user.google_linked",
        actor_id=user.id,
        resource_type="user",
        resource_id=user.id,
        ip_address=ip_address,
    )


def _user_for(profile: GoogleProfile, *, accept_terms: bool, ip_address: str | None) -> User:
    linked = (
        ExternalIdentity.objects.select_related("user")
        .filter(provider=ExternalIdentity.Provider.GOOGLE, subject=profile.subject)
        .first()
    )
    if linked is not None:
        return linked.user
    user = User.objects.filter(email=profile.email).first()
    if user is not None:
        if not user.email_verified:
            # Someone else may have typed this address: never hand them a linked account.
            raise ConflictError(
                _("Verify the email address of your existing account first, then use Google."),
                code="email_not_verified",
            )
        if ExternalIdentity.objects.filter(
            user=user, provider=ExternalIdentity.Provider.GOOGLE
        ).exists():
            raise ConflictError(
                _("This account is connected to a different Google account."),
                code="google_account_mismatch",
            )
        _link(user, profile, ip_address=ip_address)
        return user
    if not accept_terms:
        raise BusinessRuleViolation(
            _("Accept the Terms and Privacy Policy to create an account."),
            code="terms_required",
            field="accept_terms",
        )
    now = timezone.now()
    user = User.objects.create_user(
        profile.email,
        None,
        full_name=profile.full_name,
        email_verified_at=now,
        terms_accepted_at=now,
        terms_version=settings.TERMS_VERSION,
    )
    record(
        "user.registered",
        actor_id=user.id,
        resource_type="user",
        resource_id=user.id,
        metadata={"provider": "google"},
        ip_address=ip_address,
    )
    _link(user, profile, ip_address=ip_address)
    return user


def sign_in(
    *, credential: str, accept_terms: bool, client: ClientInfo, persistent: bool
) -> LoginResult:
    if not settings.GOOGLE_CLIENT_ID:
        raise NotFoundError(_("Google sign-in is not set up."), code="google_not_configured")
    profile = read_token(credential)  # may fetch Google's keys: not inside a transaction
    with transaction.atomic():
        user = _user_for(profile, accept_terms=accept_terms, ip_address=client.ip_address)
        if not user.is_active:
            raise InvalidGoogleToken(_("Google sign-in did not work. Try again."))
        return finish_first_factor(user, method="google", client=client, persistent=persistent)
