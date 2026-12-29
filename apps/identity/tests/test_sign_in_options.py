"""Registration rules, phone sign-in, "Keep me signed in" and Google."""

import re
import time
from datetime import timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.utils import timezone

from apps.identity.models import AuthSession, ExternalIdentity, OneTimeToken, User
from apps.identity.services import google
from apps.identity.services.phone import MAX_ATTEMPTS
from apps.notifications.sms import ConsoleSmsGateway
from conftest import PASSWORD, totp_now

pytestmark = pytest.mark.django_db

PHONE = "+256712345678"
LOGIN, REGISTER, GOOGLE = (f"/api/v1/auth/{p}/" for p in ("login", "register", "google"))


def _verified(make_user, email="user@example.com", **extra):
    return make_user(email, phone=PHONE, phone_verified_at=timezone.now(), **extra)


def _login(api, identifier, **extra):
    return api.post(LOGIN, {"identifier": identifier, "password": PASSWORD, **extra}, format="json")


# ------------------------------------------------------------------ registration
@pytest.mark.parametrize(
    "password", ["Short-9a", "alllowercase-99", "ALLUPPERCASE-99", "OnlyLettersHere"]
)
def test_password_rules(api, password):
    body = {"email": "a@example.com", "password": password, "accept_terms": True}
    assert api.post(REGISTER, body, format="json").status_code == 400
    assert not User.objects.exists()


@pytest.mark.parametrize("terms", [{}, {"accept_terms": False}])
def test_terms_must_be_accepted(api, terms):
    body = {"email": "a@example.com", "password": PASSWORD, **terms}
    response = api.post(REGISTER, body, format="json")
    assert response.status_code == 400 and "accept_terms" in str(response.json())
    assert not User.objects.exists()


def test_an_unproven_phone_number_blocks_nobody(api, make_user):
    make_user("first@example.com", phone=PHONE)
    body = {"email": "b@example.com", "password": PASSWORD, "accept_terms": True, "phone": PHONE}
    assert api.post(REGISTER, body, format="json").status_code == 202
    assert User.objects.filter(phone=PHONE).count() == 2


# ------------------------------------------------------------------ phone
def _send_code(client, capture) -> str:
    ConsoleSmsGateway.outbox.clear()
    with capture(execute=True):
        assert client.post("/api/v1/me/phone/send-code/").status_code == 202
    ((to, message),) = ConsoleSmsGateway.outbox
    assert to == PHONE
    (code,) = re.findall(r"\d{6}", message)
    return str(code)


def test_verify_phone_then_sign_in_with_it(
    api, make_user, client_for, django_capture_on_commit_callbacks
):
    user = make_user(phone=PHONE)
    assert _login(api, PHONE).json()["code"] == "invalid_credentials"  # not proven yet
    client = client_for(user)
    code = _send_code(client, django_capture_on_commit_callbacks)
    assert code not in OneTimeToken.objects.get().token_hash
    verified = client.post("/api/v1/me/phone/verify/", {"code": code}, format="json")
    assert verified.status_code == 200 and verified.json()["phone_verified"] is True
    assert _login(api, "+256 712 345 678").status_code == 200
    # Single use, and a changed number must be proven again.
    assert client.post("/api/v1/me/phone/send-code/").status_code == 409
    client.patch("/api/v1/me/", {"phone": "+256772345678"}, format="json")
    assert _login(api, "+256772345678").status_code == 400


def test_phone_code_stops_after_too_many_guesses(
    make_user, client_for, django_capture_on_commit_callbacks
):
    client = client_for(make_user(phone=PHONE))
    code = _send_code(client, django_capture_on_commit_callbacks)
    wrong = "000000" if code != "000000" else "111111"
    for guess in [*[wrong] * MAX_ATTEMPTS, code]:
        response = client.post("/api/v1/me/phone/verify/", {"code": guess}, format="json")
        assert response.status_code == 400 and response.json()["code"] == "invalid_phone_code"


def test_phone_code_expires_and_belongs_to_one_account(
    make_user, client_for, django_capture_on_commit_callbacks
):
    client = client_for(make_user(phone=PHONE))
    code = _send_code(client, django_capture_on_commit_callbacks)
    stranger = client_for(make_user("other@example.com", phone=PHONE))
    url = "/api/v1/me/phone/verify/"
    assert stranger.post(url, {"code": code}, format="json").status_code == 400
    OneTimeToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert client.post(url, {"code": code}, format="json").status_code == 400


def test_a_number_can_be_verified_by_one_account_only(
    make_user, client_for, django_capture_on_commit_callbacks
):
    _verified(make_user, "first@example.com")
    client = client_for(make_user("second@example.com", phone=PHONE))
    code = _send_code(client, django_capture_on_commit_callbacks)
    response = client.post("/api/v1/me/phone/verify/", {"code": code}, format="json")
    assert response.status_code == 409 and response.json()["code"] == "phone_taken"


def test_phone_and_email_share_the_brute_force_counter(api, make_user):
    _verified(make_user)
    for identifier in ("user@example.com", PHONE) * 3:
        api.post(LOGIN, {"identifier": identifier, "password": "nope"}, format="json")
    assert _login(api, "user@example.com").status_code == 429


# ------------------------------------------------------------------ keep me signed in
def test_keep_me_signed_in_off_gives_a_short_session(api, make_user):
    make_user()
    kept = _login(api, "user@example.com", use_cookie=True)
    assert kept.cookies["tf_refresh"]["expires"]
    short = _login(api, "user@example.com", use_cookie=True, remember_me=False)
    assert not short.cookies["tf_refresh"]["expires"]  # ends with the browser
    session = AuthSession.objects.get(pk=short.json()["session_id"])
    assert session.absolute_expires_at <= timezone.now() + timedelta(hours=24)
    refreshed = api.post("/api/v1/auth/token/refresh/", {}, format="json")
    assert not refreshed.cookies["tf_refresh"]["expires"]
    session.refresh_from_db()
    assert session.expires_at <= timezone.now() + timedelta(hours=12)


def test_keep_me_signed_in_survives_the_second_step(api, make_user, totp_secret):
    make_user(mfa_secret=totp_secret)
    challenge = _login(api, "user@example.com", remember_me=False).json()
    assert challenge["mfa_required"] is True
    done = api.post(
        "/api/v1/auth/mfa/verify/",
        {"mfa_token": challenge["mfa_token"], "code": totp_now(totp_secret)},
        format="json",
    )
    session = AuthSession.objects.get(pk=done.json()["session_id"])
    assert session.persistent is False and session.amr == ["pwd", "otp"]


# ------------------------------------------------------------------ Google
@pytest.fixture
def google_token(settings, monkeypatch):
    settings.GOOGLE_CLIENT_ID = "client-1"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(google, "signing_key", lambda credential: key.public_key())

    def make(signer=key, **claims):
        now = int(time.time())
        body = {
            "iss": "https://accounts.google.com",
            "aud": "client-1",
            "sub": "g-1",
            "email": "Amina@example.com",
            "email_verified": True,
            "name": "Amina N",
            "iat": now,
            "exp": now + 600,
            **claims,
        }
        return jwt.encode(body, signer, algorithm="RS256")

    return make


def _google(api, token, **extra):
    return api.post(GOOGLE, {"credential": token, **extra}, format="json")


def test_google_is_off_until_configured(api):
    assert _google(api, "x").json()["code"] == "google_not_configured"


def test_google_creates_an_account_once_terms_are_accepted(api, google_token):
    refused = _google(api, google_token())
    assert refused.status_code == 400 and refused.json()["code"] == "terms_required"
    assert _google(api, google_token(), accept_terms=True).status_code == 200
    user = User.objects.get()
    assert user.email == "amina@example.com" and user.email_verified and user.full_name == "Amina N"
    assert not user.has_usable_password() and user.terms_accepted_at
    # Afterwards Google's own identifier decides, even if the address there changed.
    assert _google(api, google_token(email="new@example.com")).status_code == 200
    assert User.objects.count() == 1


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "someone-else"},
        {"iss": "https://evil.example"},
        {"exp": int(time.time()) - 3600},
        {"email_verified": False},
        {"signer": rsa.generate_private_key(public_exponent=65537, key_size=2048)},
    ],
    ids=["audience", "issuer", "expired", "unverified-email", "signature"],
)
def test_google_refuses_bad_tokens(api, google_token, claims):
    response = _google(api, google_token(**claims), accept_terms=True)
    assert response.status_code == 400 and response.json()["code"] == "invalid_google_token"
    assert not User.objects.exists()


def test_google_links_only_a_verified_account(api, make_user, google_token):
    user = make_user("amina@example.com", verified=False)
    refused = _google(api, google_token())
    assert refused.status_code == 409 and refused.json()["code"] == "email_not_verified"
    assert not ExternalIdentity.objects.exists()
    User.objects.filter(pk=user.pk).update(email_verified_at=timezone.now())
    assert _google(api, google_token()).status_code == 200
    assert ExternalIdentity.objects.get().user_id == user.id
    # A second Google account with the same address cannot take over the link.
    assert _google(api, google_token(sub="g-2")).json()["code"] == "google_account_mismatch"


def test_google_still_needs_the_second_step(api, make_user, google_token, totp_secret):
    make_user("amina@example.com", mfa_secret=totp_secret)
    body = _google(api, google_token()).json()
    assert body["mfa_required"] is True and "access_token" not in body


def test_google_refuses_a_deactivated_account(api, make_user, google_token):
    make_user("amina@example.com", is_active=False)
    assert _google(api, google_token()).json()["code"] == "invalid_google_token"


def test_no_sms_before_the_email_is_verified(make_user, client_for):
    response = client_for(make_user(phone=PHONE, verified=False)).post(
        "/api/v1/me/phone/send-code/"
    )
    assert response.status_code == 400 and response.json()["code"] == "email_not_verified"
