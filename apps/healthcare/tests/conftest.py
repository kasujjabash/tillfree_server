from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from apps.healthcare.models import ConsentForm
from common.tenancy.context import tenant_context
from conftest import run_industry
from tests.commerce import branch


@pytest.fixture
def clinic(new_org, add_member, client_for):
    """A clinic with the healthcare module, two branches, a consent form and staff clients."""
    org, owner = new_org()
    run_industry(org)
    main, other = branch(org), branch(org, "Entebbe")
    with tenant_context(org.id):
        form = ConsentForm.objects.create(version=1, title="Care", body="...", published_by=owner)

    def staff(role, email=None, at=None, *, mfa=True):
        user, membership = add_member(org, email or f"{role}@example.com", role, branch=at)
        client = client_for(user, org, mfa=mfa)
        client.membership, client.user = membership, user
        return client

    def body(**extra):
        return {
            "full_name": "Amina Nakato",
            "sex": "female",
            "date_of_birth": "1990-05-01",
            "branch": str(main.id),
            "consent": {"form": str(form.id), "granted": True, "method": "verbal"},
            **extra,
        }

    def register(client, **extra):
        response = client.post("/api/v1/patients/", body(**extra), format="json")
        assert response.status_code == 201, response.json()
        return response.json()

    def book(client, patient, *, hours=24, length=1, at=main, member=None, **extra):
        start = timezone.now() + timedelta(hours=hours)
        data = {
            "patient": patient["id"],
            "branch": str(at.id),
            "kind": "home_visit",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=length)).isoformat(),
            **({"staff": str(member.id)} if member else {}),
            **extra,
        }
        return client.post("/api/v1/appointments/", data, format="json")

    return SimpleNamespace(
        org=org,
        owner=client_for(owner, org, mfa=True),
        main=main,
        other=other,
        form=form,
        staff=staff,
        body=body,
        register=register,
        book=book,
    )
