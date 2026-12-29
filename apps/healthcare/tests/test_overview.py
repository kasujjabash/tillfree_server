from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from apps.healthcare.models import Appointment, Patient
from apps.organisations.public import local_date
from common.tenancy.context import tenant_context

pytestmark = pytest.mark.django_db
URL = "/api/v1/healthcare/overview/"


def _at(org, days=0, hour=12):
    day = local_date(org) + timedelta(days=days)
    return datetime.combine(day, time(hour), tzinfo=ZoneInfo(org.default_timezone))


@pytest.fixture
def visits(clinic):
    """One patient; today a completed, a confirmed and a cancelled visit, one last week."""
    patient = clinic.register(clinic.staff("healthcare_receptionist"))
    with tenant_context(clinic.org.id):
        row = Patient.objects.get(pk=patient["id"])
        for days, hour, status in (
            (0, 9, "completed"),
            (0, 11, "confirmed"),
            (0, 13, "cancelled"),
            (-7, 9, "completed"),
        ):
            start = _at(clinic.org, days, hour)
            Appointment.objects.create(
                patient=row,
                branch=clinic.main,
                kind="clinic",
                status=status,
                starts_at=start,
                ends_at=start + timedelta(hours=1),
                created_by=row.created_by,
            )
    return patient


def test_new_organisation_gets_zeros(clinic):
    body = clinic.owner.get(URL).json()
    assert body["patients"]["total"] == 0 and body["patients"]["change_percent"] is None
    assert len(body["patients"]["registered_by_month"]) == 5
    assert len(body["visits_by_month"]) == 12 and body["services_this_month"] == []
    assert body["appointments"]["total"] == 0


def test_totals(clinic, visits):
    body = clinic.owner.get(URL).json()
    assert (body["patients"]["total"], body["patients"]["registered_this_month"]) == (1, 1)
    today = body["appointments"]
    assert (today["total"], today["confirmed"], today["completed"]) == (2, 1, 1)
    assert today["change_percent"] == 100.0
    assert sum(m["count"] for m in body["visits_by_month"]) == 2
    assert body["services_this_month"][0]["label"] == "Clinic visit"
    assert "Amina" not in str(body) and visits["number"] not in str(body)


def test_branch_filter(clinic, visits):
    assert clinic.owner.get(f"{URL}?branch={clinic.main.id}").json()["patients"]["total"] == 1
    assert clinic.owner.get(f"{URL}?branch={clinic.other.id}").json()["patients"]["total"] == 0
    assert clinic.owner.get(f"{URL}?branch=nope").status_code == 400


@pytest.mark.security
def test_who_sees_totals(clinic, visits):
    # Totals name nobody, so they open without a code.
    lead = clinic.staff("healthcare_clinical_lead", at=clinic.other, mfa=False)
    assert lead.get(URL).json()["patients"]["total"] == 0  # only their own branch
    assert lead.get(f"{URL}?branch={clinic.main.id}").status_code == 403
    for role in ("administrator", "healthcare_nurse", "staff"):
        assert clinic.staff(role).get(URL).status_code == 403


@pytest.mark.security
def test_totals_never_cross_organisations(clinic, visits, new_org, client_for):
    from conftest import run_industry

    org, owner = new_org("Other", "other@example.com")
    run_industry(org)
    client = client_for(owner, org)
    assert client.get(URL).json()["patients"]["total"] == 0
    assert client.get(f"{URL}?branch={clinic.main.id}").json()["patients"]["total"] == 0


def test_without_the_appointments_module(clinic):
    clinic.org.modules = ["healthcare.patients"]
    clinic.org.save(update_fields=["modules"])
    body = clinic.owner.get(URL).json()
    assert body["appointments"] is None and body["visits_by_month"] == []
