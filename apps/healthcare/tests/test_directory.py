import csv
import io
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.documents.models import FileObject
from apps.healthcare.models import Appointment, Patient, PatientAccessLog, PatientDraft
from common.tenancy.context import tenant_context

pytestmark = pytest.mark.django_db
URL = "/api/v1/patients/"
DRAFT = "/api/v1/patient-draft/"
PDF = b"%PDF-1.7 referral"


def names(response):
    assert response.status_code == 200, response.json()
    return [p["full_name"] for p in response.json()["results"]]


def send(client, patient, data=PDF, name="Referral.pdf"):
    file = SimpleUploadedFile(name, data, content_type="application/pdf")
    return client.post(f"{URL}{patient['id']}/documents/", {"file": file}, format="multipart")


@pytest.fixture
def people(clinic):
    """Amina has a home visit booked, Peter was seen, Rose is archived."""
    desk = clinic.staff("healthcare_receptionist")
    amina = clinic.register(desk, phone="+256712345678", email="amina@example.com")
    peter = clinic.register(desk, full_name="Peter Ssali", branch=str(clinic.other.id), sex="male")
    rose = clinic.register(desk, full_name="Rose Atim", next_of_kin_name="Jane Atim")
    assert clinic.book(desk, amina).status_code == 201
    assert clinic.book(desk, peter).status_code == 201
    desk.patch(f"{URL}{rose['id']}/", {"status": "archived"}, format="json")
    with tenant_context(clinic.org.id):
        seen = timezone.now() - timedelta(days=3)
        Appointment.objects.filter(patient_id=peter["id"]).update(
            status="completed", starts_at=seen, ends_at=seen + timedelta(hours=1)
        )
    return desk, amina, peter, rose


def test_directory_shows_contacts_visits_and_a_total(clinic, people):
    desk = people[0]
    body = desk.get(f"{URL}?page_size=2").json()
    assert body["count"] == 3 and len(body["results"]) == 2
    rows = {p["full_name"]: p for p in desk.get(URL).json()["results"]}
    amina, peter = rows["Amina Nakato"], rows["Peter Ssali"]
    assert (amina["phone"], amina["email"]) == ("+256712345678", "amina@example.com")
    assert amina["home_care"] and amina["last_visit_at"] is None
    assert not peter["home_care"] and peter["last_visit_at"]
    assert "allergies" not in amina and "address" not in amina


def test_directory_filters_and_counts(clinic, people):
    desk = people[0]
    assert names(desk.get(f"{URL}?status=home_care")) == ["Amina Nakato"]
    assert names(desk.get(f"{URL}?status=inactive")) == ["Rose Atim"]
    assert names(desk.get(f"{URL}?status=active&sex=male")) == ["Peter Ssali"]
    assert names(desk.get(f"{URL}?branch={clinic.other.id}")) == ["Peter Ssali"]
    today = timezone.now().date()
    assert names(desk.get(f"{URL}?registered_from={today + timedelta(days=2)}")) == []
    assert len(names(desk.get(f"{URL}?registered_to={today + timedelta(days=1)}"))) == 3
    assert desk.get(f"{URL}?status=nonsense").status_code == 400
    found = desk.post(f"{URL}search/?status=inactive", {"query": "a"}, format="json")
    assert found.status_code == 400  # one letter is too little to search with
    found = desk.post(f"{URL}search/?status=inactive", {"query": "at"}, format="json")
    assert names(found) == ["Rose Atim"]
    counts = desk.get(f"{URL}counts/").json()
    assert counts == {"all": 3, "active": 2, "home_care": 1, "inactive": 1}
    assert desk.get(f"{URL}counts/?branch={clinic.other.id}").json()["all"] == 1


@pytest.mark.security
def test_export_is_limited_to_owner_and_lead_and_logged(clinic, people):
    desk, amina, *_ = people
    assert desk.post(f"{URL}export/", {}, format="json").status_code == 403
    with tenant_context(clinic.org.id):
        Patient.objects.filter(pk=amina["id"]).update(full_name="=HYPERLINK(1)")
    body = clinic.owner.post(f"{URL}export/", {}, format="json").json()
    rows = list(csv.DictReader(io.StringIO(body["content"])))
    assert body["name"].endswith(".csv") and len(rows) == 3
    assert rows[-1]["Name"] == "'=HYPERLINK(1)" and rows[-1]["Phone"] == "'+256712345678"
    one = clinic.owner.post(f"{URL}export/", {"ids": [amina["id"]]}, format="json").json()
    assert len(one["content"].strip().splitlines()) == 2
    with tenant_context(clinic.org.id):
        assert PatientAccessLog.objects.filter(resource="export").count() == 4


@pytest.mark.security
def test_who_cannot_read_clinical_information_can_only_add_to_it(clinic):
    lead = clinic.staff("healthcare_clinical_lead")
    patient = clinic.register(lead, allergies="penicillin")
    one = f"{URL}{patient['id']}/"
    assert lead.get(one).json()["allergies"] == "penicillin"
    changed = clinic.owner.patch(one, {"allergies": "Uses a wheelchair"}, format="json")
    assert changed.json()["allergies"] is None and changed.json()["has_clinical_info"]
    clinic.owner.patch(one, {"allergies": ""}, format="json")
    assert lead.get(one).json()["allergies"] == "penicillin\nUses a wheelchair"
    assert lead.patch(one, {"allergies": ""}, format="json").json()["allergies"] == ""


@pytest.mark.security
def test_documents_open_only_for_clinical_staff_and_whoever_added_them(clinic):
    lead = clinic.staff("healthcare_clinical_lead")
    desk = clinic.staff("healthcare_receptionist")
    patient = clinic.register(lead)
    documents = f"{URL}{patient['id']}/documents/"
    added = send(desk, patient)
    assert added.status_code == 201, added.json()
    one = f"{documents}{added.json()['id']}/"
    opened = lead.get(one)
    assert opened.content == PDF and opened["Content-Type"] == "application/pdf"
    assert opened["Content-Disposition"] == "attachment"
    assert opened["Cache-Control"] == "private, no-store"
    assert desk.get(one).status_code == 200
    assert [d["can_open"] for d in clinic.owner.get(documents).json()] == [False]
    assert clinic.owner.get(one).status_code == 403
    assert clinic.owner.delete(one).status_code == 403
    # The general file pages never show or open it, not even to the owner.
    with tenant_context(clinic.org.id):
        file = FileObject.objects.get()
    assert clinic.owner.get("/api/v1/files/").json()["results"] == []
    for client in (clinic.owner, desk):
        assert client.get(f"/api/v1/files/{file.id}/download/").status_code == 404
    assert lead.delete(one).status_code == 204
    assert lead.get(documents).json() == []


def test_only_real_documents_of_a_sensible_size_are_kept(clinic, settings):
    desk = clinic.staff("healthcare_receptionist")
    patient = clinic.register(desk)
    fake = send(desk, patient, b"MZ this is a program")
    assert fake.json()["errors"][0]["code"] == "file_type_not_allowed"
    settings.FILES_MAX_BYTES = 5
    assert send(desk, patient).json()["errors"][0]["code"] == "file_too_large"


def test_activity_tells_what_happened_without_clinical_content(clinic):
    lead = clinic.staff("healthcare_clinical_lead")
    patient = clinic.register(lead)
    lead.patch(f"{URL}{patient['id']}/", {"allergies": "penicillin"}, format="json")
    clinic.book(lead, patient, reason="private reason")
    send(lead, patient)
    response = lead.get(f"{URL}{patient['id']}/activity/")
    kinds = [e["kind"] for e in response.json()]
    assert kinds[:3] == ["document_added", "appointment_booked", "details_changed"]
    assert sorted(kinds[3:]) == ["consent_given", "registered"]
    assert "penicillin" not in response.content.decode()
    assert "private reason" not in response.content.decode()


def test_all_appointments_of_one_patient_need_no_period(clinic):
    desk = clinic.staff("healthcare_receptionist")
    patient = clinic.register(desk)
    clinic.book(desk, patient, hours=24 * 300)
    url = "/api/v1/appointments/"
    assert len(desk.get(url, {"patient": patient["id"]}).json()["results"]) == 1
    assert desk.get(url).status_code == 400
    half = {"patient": patient["id"], "start": "2026-01-01T00:00:00Z"}
    assert desk.get(url, half).status_code == 400


@pytest.mark.security
def test_a_draft_is_private_and_goes_when_the_patient_is_registered(clinic):
    desk = clinic.staff("healthcare_receptionist")
    assert desk.get(DRAFT).status_code == 204
    saved = desk.put(DRAFT, {"answers": {"name": "Samuel Opio"}}, format="json")
    assert saved.status_code == 200 and saved.json()["saved_at"]
    assert desk.get(DRAFT).json()["answers"] == {"name": "Samuel Opio"}
    assert clinic.owner.get(DRAFT).status_code == 204
    clinic.register(desk)
    assert desk.get(DRAFT).status_code == 204
    desk.put(DRAFT, {"answers": {"name": "Old"}}, format="json")
    with tenant_context(clinic.org.id):
        old = timezone.now() - timedelta(days=8)
        PatientDraft.objects.update(updated_at=old)
    assert desk.get(DRAFT).status_code == 204
