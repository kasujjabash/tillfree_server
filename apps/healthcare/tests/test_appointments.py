import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.healthcare.handlers import notify_assigned_staff
from apps.healthcare.models import Appointment
from apps.notifications.models import Notification
from common.events import DomainEvent
from common.tenancy.context import tenant_context

pytestmark = pytest.mark.django_db
URL = "/api/v1/appointments/"


@pytest.fixture
def desk(clinic):
    return clinic.staff("healthcare_receptionist")


@pytest.fixture
def patient(clinic, desk):
    return clinic.register(desk)


def week(client, **params):
    now = timezone.now()
    window = {"start": now.isoformat(), "end": (now + timedelta(days=7)).isoformat()}
    return client.get(URL, {**window, **params})


def test_booking_gives_the_nurse_access_and_cancelling_takes_it_away(clinic, desk, patient):
    nurse = clinic.staff("healthcare_nurse")
    record = f"/api/v1/patients/{patient['id']}/"
    assert nurse.get(record).status_code == 404
    booked = clinic.book(desk, patient, member=nurse.membership, reason="wound dressing")
    assert booked.status_code == 201 and booked["Cache-Control"] == "private, no-store"
    assert nurse.get(record).status_code == 200
    rows = week(nurse).json()["results"]
    assert rows[0]["patient_name"] == "Amina Nakato" and "reason" not in rows[0]
    detail = f"{URL}{booked.json()['id']}/"
    assert nurse.get(detail).json()["reason"] == "wound dressing"
    cancelled = desk.post(f"{detail}cancel/", {"reason": "travelling"}, format="json")
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["cancellation_reason"] == "travelling"
    assert nurse.get(record).status_code == 404 and nurse.get(detail).status_code == 404


def test_double_booking_is_refused_for_patient_and_staff(clinic, desk, patient):
    nurse = clinic.staff("healthcare_nurse")
    peter = clinic.register(desk, full_name="Peter")
    first = clinic.book(desk, patient, member=nurse.membership).json()
    assert clinic.book(desk, patient, hours=24.5).json()["code"] == "patient_busy"
    assert (
        clinic.book(desk, peter, hours=24.5, member=nurse.membership).json()["code"] == "staff_busy"
    )
    later = clinic.book(desk, peter, hours=26, member=nurse.membership)
    assert later.status_code == 201
    clash = desk.patch(
        f"{URL}{later.json()['id']}/",
        {"starts_at": first["starts_at"], "ends_at": first["ends_at"]},
        format="json",
    )
    assert clash.status_code == 409 and clash.json()["code"] == "staff_busy"
    desk.post(f"{URL}{first['id']}/cancel/", {}, format="json")  # frees the slot
    assert clinic.book(desk, peter, hours=24, member=nurse.membership).status_code == 201


def test_retry_books_once(clinic, desk, patient):
    reference = str(uuid.uuid4())
    first = clinic.book(desk, patient, client_reference=reference)
    again = clinic.book(desk, patient, client_reference=reference)
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json()["id"] == again.json()["id"]


def test_booking_rules(clinic, desk, patient):
    def code(response):
        body = response.json()
        return (body.get("errors") or [body])[0]["code"]

    assert code(clinic.book(desk, patient, length=-1)) == "invalid_times"
    assert code(clinic.book(desk, patient, length=25)) == "invalid_times"
    assert code(clinic.book(desk, patient, hours=-48)) == "in_the_past"
    consents = f"/api/v1/patients/{patient['id']}/consents/"
    withdrawn = {"form": str(clinic.form.id), "granted": False, "method": "verbal"}
    desk.post(consents, withdrawn, format="json")
    assert code(clinic.book(desk, patient)) == "consent_required"
    desk.post(consents, {**withdrawn, "granted": True}, format="json")
    desk.patch(f"/api/v1/patients/{patient['id']}/", {"status": "deceased"}, format="json")
    assert code(clinic.book(desk, patient)) == "patient_inactive"


def test_status_changes(clinic, desk, patient):
    future = clinic.book(desk, patient).json()["id"]
    assert desk.post(f"{URL}{future}/confirm/").json()["status"] == "confirmed"
    assert desk.post(f"{URL}{future}/complete/").json()["code"] == "not_started"
    past = clinic.book(desk, patient, hours=-2).json()["id"]
    assert desk.post(f"{URL}{past}/complete/").json()["status"] == "completed"
    assert desk.post(f"{URL}{past}/complete/").status_code == 200  # retry
    assert desk.post(f"{URL}{past}/no-show/").json()["code"] == "invalid_status"
    closed = desk.patch(f"{URL}{past}/", {"kind": "clinic"}, format="json")
    assert closed.json()["code"] == "appointment_closed"


def test_period_is_required_and_limited(desk):
    assert desk.get(URL).status_code == 400
    far = (timezone.now() + timedelta(days=90)).isoformat()
    assert week(desk, end=far).status_code == 400


def test_filters_and_constant_query_count(clinic, desk, patient):
    nurse = clinic.staff("healthcare_nurse")
    clinic.book(desk, patient, member=nurse.membership, reason="r")

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert week(desk).status_code == 200
        return len(queries)

    before = count()
    for i in range(3):
        clinic.book(desk, patient, hours=30 + 2 * i, member=nurse.membership)
    clinic.book(desk, patient, hours=50)
    assert count() == before
    assert len(week(desk, staff=str(nurse.membership.id)).json()["results"]) == 4
    assert len(week(desk).json()["results"]) == 5
    assert week(desk, status="cancelled").json()["results"] == []


def test_notification_never_names_the_patient(clinic, desk, patient):
    nurse = clinic.staff("healthcare_nurse")
    booked = clinic.book(desk, patient, member=nurse.membership, reason="wound").json()
    event = DomainEvent(
        id=uuid.uuid4(),
        type="healthcare.appointment_assigned",
        organisation_id=clinic.org.id,
        payload={"appointment_id": booked["id"], "membership_id": str(nurse.membership.id)},
        occurred_at=timezone.now(),
    )
    with tenant_context(clinic.org.id):
        notify_assigned_staff(event)
        sent = Notification.objects.get(recipient=nurse.user)
        assert "Main" in sent.body
        assert "Amina" not in sent.title + sent.body and "wound" not in sent.title + sent.body
        assert Appointment.objects.count() == 1
