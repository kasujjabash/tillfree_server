import pytest

from apps.people.models import StaffProfile
from common.tenancy.context import tenant_context

pytestmark = pytest.mark.django_db


def test_customer_lifecycle_and_duplicate_phone(new_org, client_for):
    org, owner = new_org()
    client = client_for(owner, org)
    created = client.post(
        "/api/v1/customers/", {"name": "Mama Amina", "phone": "+256712345678"}, format="json"
    )
    assert created.status_code == 201
    dup = client.post(
        "/api/v1/customers/", {"name": "Someone", "phone": "+256712345678"}, format="json"
    )
    assert dup.status_code == 400
    bad = client.post("/api/v1/customers/", {"name": "X", "phone": "0712"}, format="json")
    assert bad.status_code == 400
    found = client.get("/api/v1/customers/?search=amina").json()["results"]
    assert [c["name"] for c in found] == ["Mama Amina"]
    client.patch(f"/api/v1/customers/{created.json()['id']}/", {"is_active": False}, format="json")
    assert client.get("/api/v1/customers/").json()["results"] == []
    assert len(client.get("/api/v1/customers/?include_inactive=true").json()["results"]) == 1


def test_staff_profiles_protect_personal_details(new_org, add_member, client_for):
    org, owner = new_org()
    _user, membership = add_member(org, "nurse@example.com", "staff")
    manager, _ = add_member(org, "m@example.com", "manager")
    owner_client = client_for(owner, org)
    created = owner_client.post(
        "/api/v1/staff/",
        {
            "membership": str(membership.id),
            "job_title": "Nurse",
            "national_id": "CM9001234567",
            "date_of_birth": "1990-05-01",
        },
        format="json",
    )
    assert created.status_code == 201
    assert created.json()["personal"]["national_id"] == "CM9001234567"
    with tenant_context(org.id):  # stored encrypted
        assert "CM9001234567" not in StaffProfile.objects.get().national_id_encrypted

    seen_by_manager = client_for(manager, org).get(f"/api/v1/staff/{created.json()['id']}/").json()
    assert "personal" not in seen_by_manager and seen_by_manager["job_title"] == "Nurse"


def test_staff_module_must_be_in_the_plan(plans_on, new_org, client_for):
    org, owner = new_org()  # starter does not include "people"
    response = client_for(owner, org).get("/api/v1/staff/")
    assert response.status_code == 403 and response.json()["code"] == "module_not_enabled"
