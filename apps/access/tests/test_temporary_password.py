from datetime import timedelta

import pytest
from django.utils import timezone

from apps.access.models import Membership
from apps.identity.models import FirstAccess, User
from common.tenancy.context import tenant_context

pytestmark = [pytest.mark.django_db, pytest.mark.security]
INVITE = "/api/v1/invitations/"
LOGIN = "/api/v1/auth/login/"
OWN = "Correct-Horse-77"


@pytest.fixture
def invited(new_org, client_for, mailoutbox):
    org, user = new_org()
    owner = client_for(user, org)
    body = {"email": "Nurse@example.com", "full_name": "Sarah N", "template_key": "administrator"}
    invitation = owner.post(INVITE, body, format="json").json()
    return org, owner, f"{INVITE}{invitation['id']}/"


def sign_in(api, password, email="nurse@example.com"):
    return api.post(LOGIN, {"identifier": email, "password": password}, format="json")


def test_a_temporary_password_only_leads_to_choosing_your_own(invited, api):
    org, owner, url = invited
    made = owner.post(f"{url}temporary-password/")
    assert made.status_code == 201 and made["Cache-Control"] == "no-store"
    password = made.json()["password"]
    row = FirstAccess.objects.get()
    assert password.replace("-", "") not in row.password + row.token

    assert sign_in(api, "AAAA-BBBB-CCCC").json()["code"] == "invalid_credentials"
    answer = sign_in(api, password.replace("-", " ").lower())
    assert answer.status_code == 200 and set(answer.json()) == {"invitation_token"}
    assert not User.objects.filter(email="nurse@example.com").exists()

    token = answer.json()["invitation_token"]
    joined = api.post(
        f"{INVITE}accept-new/",
        {"token": token, "full_name": "Sarah N", "password": OWN},
        format="json",
    )
    assert joined.status_code in (200, 201), joined.json()
    person = User.objects.get(email="nurse@example.com")
    assert person.email_verified_at is None  # nobody has shown that the inbox is theirs
    with tenant_context(org.id):
        assert Membership.objects.filter(user=person, status="active").exists()
    assert not FirstAccess.objects.exists()
    assert sign_in(api, password).status_code == 400
    assert "access_token" in sign_in(api, OWN).json()


def test_a_new_one_replaces_the_old_and_it_ends(invited, api):
    _org, owner, url = invited
    first, second = (owner.post(f"{url}temporary-password/").json()["password"] for _ in range(2))
    assert sign_in(api, first).status_code == 400
    assert sign_in(api, second).status_code == 200
    assert sign_in(api, second, "other@example.com").status_code == 400
    FirstAccess.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert sign_in(api, second).status_code == 400
    third = owner.post(f"{url}temporary-password/").json()["password"]
    assert owner.post(f"{url}revoke/").status_code == 200
    assert sign_in(api, third).status_code == 400
    assert owner.post(f"{url}temporary-password/").json()["code"] == "not_pending"


def test_it_never_replaces_the_password_of_an_existing_account(invited, api):
    _org, owner, url = invited
    password = owner.post(f"{url}temporary-password/").json()["password"]
    User.objects.create_user("nurse@example.com", OWN)
    assert sign_in(api, password).status_code == 400
    assert owner.post(f"{url}temporary-password/").json()["code"] == "account_exists"


def test_only_people_who_may_invite_can_make_one(invited, add_member, client_for):
    org, _owner, url = invited
    user, _ = add_member(org, "staff@example.com", "cashier")
    assert client_for(user, org).post(f"{url}temporary-password/").status_code == 403
