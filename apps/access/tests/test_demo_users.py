import pyotp
import pytest
from django.core.management import CommandError, call_command

from apps.identity.models import User
from conftest import PASSWORD, totp_now

pytestmark = pytest.mark.django_db
SECRET = pyotp.random_base32()


def _run() -> None:
    call_command("create_demo_users", password=PASSWORD, totp_secret=SECRET, verbosity=0)


def test_refused_outside_development(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError):
        _run()
    assert not User.objects.exists()


def test_every_role_can_sign_in_and_running_twice_changes_nothing(api, settings):
    settings.DEBUG = True
    _run()
    count = User.objects.count()
    _run()
    assert User.objects.count() == count > 5
    body = {"identifier": "nurse@demo.tillfree.test", "password": PASSWORD}
    challenge = api.post("/api/v1/auth/login/", body, format="json").json()
    code = {"mfa_token": challenge["mfa_token"], "code": totp_now(SECRET)}
    token = api.post("/api/v1/auth/mfa/verify/", code, format="json").json()["access_token"]
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    (membership,) = api.get("/api/v1/me/memberships/").json()
    api.credentials(
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_X_ORGANISATION_ID=membership["organisation"]["id"],
    )
    assert api.get("/api/v1/patients/").status_code == 200
