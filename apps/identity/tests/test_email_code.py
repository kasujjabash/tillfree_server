import re

import pytest
from rest_framework.test import APIClient

from apps.identity.models import AuthSession, OneTimeToken

pytestmark = [pytest.mark.django_db, pytest.mark.security]
PASSWORD = "Corr3ct-horse!battery"
SEND, VERIFY = "/api/v1/auth/mfa/email/send/", "/api/v1/auth/mfa/email/verify/"


@pytest.fixture
def nurse(make_user):
    user = make_user("nurse@example.com")
    user.set_password(PASSWORD)
    user.save()
    return user


def _sign_in(user, browser=None):
    """A browser signed in as ``user``; pass one to sign in again on the same browser."""
    browser = browser or APIClient()
    browser.credentials()
    body = {"identifier": user.email, "password": PASSWORD, "use_cookie": True}
    answer = browser.post("/api/v1/auth/login/", body, format="json").json()
    browser.credentials(HTTP_AUTHORIZATION=f"Bearer {answer['access_token']}")
    browser.session_id = answer["session_id"]
    return browser


def _code(browser, mailbox, capture):
    with capture(execute=True):
        assert browser.post(SEND).status_code == 202
    return re.findall(r"^\d{6}$", mailbox[-1].body, re.M)[0]


def _verified(browser):
    return AuthSession.objects.get(pk=browser.session_id).email_code_at


def _verify(browser, code):
    return browser.post(VERIFY, {"code": code, "use_cookie": True}, format="json")


def test_code_works_once_and_a_new_one_replaces_it(
    nurse, mailoutbox, django_capture_on_commit_callbacks
):
    browser = _sign_in(nurse)
    old = _code(browser, mailoutbox, django_capture_on_commit_callbacks)
    new = _code(browser, mailoutbox, django_capture_on_commit_callbacks)
    if old != new:
        assert _verify(browser, old).json()["errors"][0]["code"] == "invalid_email_code"
    assert _verified(browser) is None
    assert _verify(browser, f"{new[:3]} {new[3:]}").status_code == 200
    assert _verified(browser) is not None
    assert _verify(browser, new).status_code == 400
    stored = str(list(OneTimeToken.objects.values()))
    assert new not in stored


def test_five_wrong_codes_end_it(nurse, mailoutbox, django_capture_on_commit_callbacks):
    browser = _sign_in(nurse)
    code = _code(browser, mailoutbox, django_capture_on_commit_callbacks)
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    for _ in range(5):
        assert _verify(browser, wrong).status_code == 400
    assert _verify(browser, code).status_code == 400


def test_same_browser_is_remembered_and_others_are_not(
    nurse, make_user, mailoutbox, django_capture_on_commit_callbacks
):
    browser = _sign_in(nurse)
    code = _code(browser, mailoutbox, django_capture_on_commit_callbacks)
    cookie = next(iter(_verify(browser, code).cookies.values()))
    assert cookie["httponly"] and cookie["samesite"] == "Strict"
    first = _verified(browser)
    browser.post("/api/v1/auth/logout/")
    again = _sign_in(nurse, browser)
    assert abs((_verified(again) - first).total_seconds()) < 1  # carried over, not extended
    assert _verified(_sign_in(nurse)) is None  # another browser
    colleague = make_user("other@example.com")
    colleague.set_password(PASSWORD)
    colleague.save()
    assert _verified(_sign_in(colleague, again)) is None  # same browser, another person
    # Signing out everywhere forgets the browser too.
    browser = _sign_in(nurse, again)
    browser.post("/api/v1/auth/logout-all/")
    assert _verified(_sign_in(nurse, browser)) is None


def test_needs_a_session_and_a_verified_address(nurse):
    assert APIClient().post(SEND).status_code == 401
    browser = _sign_in(nurse)
    type(nurse).objects.filter(pk=nurse.pk).update(email_verified_at=None)
    assert browser.post(SEND).json()["code"] == "email_not_verified"
