import re
import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.healthcare.models import Consent, Patient, PatientAccessLog
from apps.identity.models import AuthSession
from common.tenancy.context import tenant_context
from conftest import run_industry
from tests.commerce import branch

pytestmark = pytest.mark.django_db
URL = "/api/v1/patients/"
SECRETS = {
    "phone": "+256712345678",
    "nin": "CM90 0123 4567AB",
    "address": "Plot 4 Kira Road",
    "directions": "behind the blue mosque",
    "next_of_kin_name": "Okello John",
    "next_of_kin_phone": "+256772345678",
    "allergies": "penicillin",
}


def names(response):
    assert response.status_code == 200, response.json()
    return [p["full_name"] for p in response.json()["results"]]


def test_register_encrypts_details_and_records_consent(clinic):
    desk = clinic.staff("healthcare_receptionist")
    created = clinic.register(desk, **SECRETS)
    assert created["number"].startswith("PT-") and created["number"].endswith("-000001")
    assert created["current_consent"]["granted"] and created["current_consent"]["form_version"] == 1
    opened = desk.get(f"{URL}{created['id']}/")
    # The front desk can write clinical information down, but not read it back.
    assert opened.json()["allergies"] is None and opened.json()["has_clinical_info"]
    lead = clinic.staff("healthcare_clinical_lead")
    assert lead.get(f"{URL}{created['id']}/").json()["allergies"] == "penicillin"
    assert opened.json()["nin"] == "CM9001234567AB"
    assert opened["Cache-Control"] == "private, no-store"
    with tenant_context(clinic.org.id), connection.cursor() as cursor:
        cursor.execute("SELECT row_to_json(p)::text FROM healthcare_patient p")
        stored = cursor.fetchone()[0]
        audit = str(list(AuditEvent.objects.values_list("metadata", flat=True)))
    for value in [*SECRETS.values(), "CM9001234567AB"]:
        assert value not in stored and value not in audit


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"date_of_birth": None}, "birth_required"),
        ({"birth_year": 1990}, "birth_required"),
        ({"date_of_birth": "2990-01-01"}, "invalid_birth"),
        ({"date_of_birth": None, "birth_year": 1700}, "invalid_birth"),
        ({"phone": "0712"}, "invalid_phone"),
    ],
)
def test_registration_rules(clinic, change, code):
    desk = clinic.staff("healthcare_receptionist")
    response = desk.post(URL, clinic.body(**change), format="json")
    assert response.status_code == 400 and response.json()["errors"][0]["code"] == code


def test_registration_needs_granted_consent(clinic):
    desk = clinic.staff("healthcare_receptionist")
    body = clinic.body()
    body["consent"]["granted"] = False
    assert desk.post(URL, body, format="json").json()["errors"][0]["code"] == "consent_required"
    del body["consent"]
    assert desk.post(URL, body, format="json").status_code == 400
    guardian = clinic.body()
    guardian["consent"]["given_by"] = "guardian"
    response = desk.post(URL, guardian, format="json")
    assert response.json()["errors"][0]["code"] == "guardian_name_required"
    with tenant_context(clinic.org.id):
        assert Patient.objects.count() == 0


def test_retry_returns_the_same_patient_and_only_to_its_author(clinic):
    desk = clinic.staff("healthcare_receptionist")
    reference = str(uuid.uuid4())
    first = clinic.register(desk, client_reference=reference)
    again = desk.post(URL, clinic.body(client_reference=reference), format="json")
    assert again.status_code == 200 and again.json()["id"] == first["id"]
    nurse = clinic.staff("healthcare_nurse")
    other = nurse.post(URL, clinic.body(client_reference=reference), format="json")
    assert other.status_code == 409 and "Amina" not in other.content.decode()


def test_duplicate_nin_is_refused_however_it_is_typed(clinic):
    desk = clinic.staff("healthcare_receptionist")
    clinic.register(desk, nin="CM9001234567AB")
    again = desk.post(URL, clinic.body(nin="cm90 0123 4567ab"), format="json")
    assert again.status_code == 409 and again.json()["code"] == "duplicate_nin"


def test_search_by_name_number_phone_and_nin(clinic):
    desk = clinic.staff("healthcare_receptionist")
    amina = clinic.register(desk, phone="+256712345678", nin="CM1")
    clinic.register(desk, full_name="Peter Ssali")

    def search(**terms):
        return names(desk.post(f"{URL}search/", terms, format="json"))

    assert search(query="nakat") == ["Amina Nakato"] == search(query=amina["number"])
    assert search(phone="+256712345678") == ["Amina Nakato"] == search(nin="cm 1")
    assert search(phone="+256772345678") == []
    assert desk.post(f"{URL}search/", {}, format="json").status_code == 400
    # GET /patients/?search= is deliberately not a thing: names must stay out of URLs.
    assert len(names(desk.get(f"{URL}?search=amina"))) == 2


def test_exact_birth_date_replaces_the_estimate(clinic):
    desk = clinic.staff("healthcare_receptionist")
    patient = clinic.register(desk, date_of_birth=None, birth_year=1990)
    body = desk.patch(
        f"{URL}{patient['id']}/", {"date_of_birth": "1991-02-03"}, format="json"
    ).json()
    assert body["date_of_birth"] == "1991-02-03" and body["birth_year"] is None


# ------------------------------------------------------------------ who may see whom
@pytest.mark.security
def test_administrator_sees_no_patients(clinic):
    patient = clinic.register(clinic.staff("healthcare_receptionist"))
    client = clinic.staff("administrator")
    assert client.get(URL).status_code == 403
    assert client.get(f"{URL}{patient['id']}/").status_code == 403


@pytest.mark.security
def test_owner_runs_the_front_desk_but_never_sees_flags(clinic):
    patient = clinic.register(clinic.owner)
    one = f"{URL}{patient['id']}/"
    assert names(clinic.owner.get(URL)) == ["Amina Nakato"]
    assert clinic.owner.get(one).status_code == 200
    assert clinic.owner.patch(one, {"full_name": "X"}, format="json").status_code == 200
    assert clinic.book(clinic.owner, patient).status_code == 201
    assert clinic.owner.get(f"{one}sensitive-flags/").status_code == 403
    log = clinic.staff("healthcare_clinical_lead").get(f"{one}access-log/?action=view").json()
    assert len(log["results"]) == 1  # the owner's visit is on record


@pytest.mark.security
def test_two_step_verification_is_required(clinic):
    desk = clinic.staff("healthcare_receptionist", mfa=False)
    response = desk.get(URL)
    assert response.status_code == 403 and response.json()["code"] == "email_code_required"


def _enter_email_code(client, mailbox, capture):
    with capture(execute=True):
        sent = client.post("/api/v1/auth/mfa/email/send/")
    assert sent.status_code == 202 and sent.json()["sent_to"] == mailbox[-1].to[0]
    code = re.findall(r"^\d{6}$", mailbox[-1].body, re.M)[0]
    return client.post("/api/v1/auth/mfa/email/verify/", {"code": code}, format="json")


@pytest.mark.security
def test_an_email_code_opens_patients_to_staff_for_a_month(
    clinic, mailoutbox, django_capture_on_commit_callbacks
):
    desk = clinic.staff("healthcare_receptionist", mfa=False)
    entered = _enter_email_code(desk, mailoutbox, django_capture_on_commit_callbacks)
    assert entered.status_code == 200
    clinic.register(desk)
    assert names(desk.get(URL)) == ["Amina Nakato"]
    for days, status in ((29, 200), (30, 403)):
        entered_at = timezone.now() - timedelta(days=days)
        AuthSession.objects.filter(user=desk.user).update(email_code_at=entered_at)
        assert desk.get(URL).status_code == status
    assert desk.get(URL).json()["code"] == "email_code_required"


@pytest.mark.security
def test_an_email_code_is_not_enough_for_the_owner(
    clinic, client_for, mailoutbox, django_capture_on_commit_callbacks
):
    owner = client_for(clinic.form.published_by, clinic.org)
    assert owner.get(URL).json()["code"] == "mfa_required"
    _enter_email_code(owner, mailoutbox, django_capture_on_commit_callbacks)
    assert owner.get(URL).json()["code"] == "mfa_required"


def test_a_new_clinic_starts_with_standard_consent_wording(new_org, client_for):
    org, user = new_org()
    run_industry(org)
    place, owner = branch(org), client_for(user, org, mfa=True)
    forms = [owner.get("/api/v1/consent-forms/").json()["results"] for _ in range(2)]
    assert forms[0] == forms[1] and [f["version"] for f in forms[0]] == [1]
    assert org.name in forms[0][0]["body"]
    body = {
        "full_name": "First Patient",
        "sex": "male",
        "birth_year": 1980,
        "branch": str(place.id),
        "consent": {"form": forms[0][0]["id"], "granted": True, "method": "verbal"},
    }
    assert owner.post(URL, body, format="json").status_code == 201


@pytest.mark.security
def test_nurse_sees_only_assigned_patients_until_the_assignment_ends(clinic):
    lead, nurse = clinic.staff("healthcare_clinical_lead"), clinic.staff("healthcare_nurse")
    patient = clinic.register(lead)
    detail = f"{URL}{patient['id']}/"
    assert names(nurse.get(URL)) == []
    for path in ("", "consents/", "care-team/"):
        assert nurse.get(detail + path).status_code == 404
    assert nurse.patch(detail, {"full_name": "x"}, format="json").status_code == 404

    body = {"staff": str(nurse.membership.id)}
    assigned = lead.post(f"{detail}care-team/", body, format="json")
    assert assigned.status_code == 201
    assert lead.post(f"{detail}care-team/", body, format="json").status_code == 409
    assert nurse.get(detail).status_code == 200 and len(names(nurse.get(URL))) == 1
    # The nurse cannot let others in, nor see sensitive flags or the access log.
    for method, path in [
        ("post", "care-team/"),
        ("get", "sensitive-flags/"),
        ("get", "access-log/"),
    ]:
        assert getattr(nurse, method)(detail + path, body, format="json").status_code == 403

    assert lead.post(f"{detail}care-team/{assigned.json()['id']}/end/").status_code == 204
    assert nurse.get(detail).status_code == 404


@pytest.mark.security
def test_registering_nurse_joins_the_care_team(clinic):
    nurse = clinic.staff("healthcare_nurse")
    patient = clinic.register(nurse)
    assert nurse.get(f"{URL}{patient['id']}/").status_code == 200
    assert (
        clinic.staff("healthcare_nurse", "n2@example.com").get(f"{URL}{patient['id']}/").status_code
        == 404
    )


@pytest.mark.security
def test_branch_scoped_receptionist_stays_in_their_branch(clinic):
    everywhere = clinic.staff("healthcare_receptionist")
    entebbe = clinic.staff("healthcare_receptionist", "e@example.com", clinic.other)
    here = clinic.register(everywhere)
    there = clinic.register(everywhere, full_name="Peter", branch=str(clinic.other.id))
    assert names(entebbe.get(URL)) == ["Peter"]
    assert entebbe.get(f"{URL}{here['id']}/").status_code == 404
    assert entebbe.post(URL, clinic.body(), format="json").status_code == 403
    move = entebbe.patch(f"{URL}{there['id']}/", {"branch": str(clinic.main.id)}, format="json")
    assert move.status_code == 403


@pytest.mark.security
def test_sensitive_flags_are_separate_from_the_record(clinic):
    lead = clinic.staff("healthcare_clinical_lead")
    patient = clinic.register(lead)
    detail = f"{URL}{patient['id']}/"
    saved = lead.put(f"{detail}sensitive-flags/", {"sensitive_flags": ["hiv"]}, format="json")
    assert (
        saved.json() == {"sensitive_flags": ["hiv"]} == lead.get(f"{detail}sensitive-flags/").json()
    )
    assert "sensitive_flags" not in lead.get(detail).json()
    desk = clinic.staff("healthcare_receptionist")
    assert desk.get(f"{detail}sensitive-flags/").status_code == 403


@pytest.mark.security
def test_every_look_at_a_patient_is_logged_and_the_log_cannot_be_changed(clinic):
    lead = clinic.staff("healthcare_clinical_lead")
    patient = clinic.register(lead)
    detail = f"{URL}{patient['id']}/"
    lead.get(detail)
    lead.get(URL)
    lead.post(f"{URL}search/", {"query": "amina"}, format="json")
    lead.get(f"{detail}consents/")
    rows = lead.get(f"{detail}access-log/").json()["results"]
    assert [(r["resource"], r["action"]) for r in rows] == [
        ("consent", "view"),
        ("patient", "list"),
        ("patient", "list"),
        ("patient", "view"),
        ("patient", "update"),
    ]
    assert rows[0]["user"] == str(lead.user.id)
    assert len(lead.get(f"{detail}access-log/?action=view").json()["results"]) == 3
    with tenant_context(clinic.org.id):
        assert PatientAccessLog.objects.update(action="view") == 0
        assert PatientAccessLog.objects.all()._raw_delete("default") == 0
        assert Consent.objects.update(granted=False) == 0


def test_consent_history_and_published_wording(clinic):
    lead = clinic.staff("healthcare_clinical_lead")
    patient = clinic.register(lead)
    new = clinic.owner.post(
        "/api/v1/consent-forms/", {"title": "Care v2", "body": "new"}, format="json"
    )
    assert new.status_code == 201 and new.json()["version"] == 2
    url = f"{URL}{patient['id']}/consents/"
    body = {"form": new.json()["id"], "granted": False, "method": "verbal"}
    assert lead.post(url, body, format="json").status_code == 201
    history = lead.get(url).json()["results"]
    assert [(c["granted"], c["form_version"]) for c in history] == [(False, 2), (True, 1)]


def test_list_query_count_does_not_grow(clinic):
    desk = clinic.staff("healthcare_receptionist")

    def count():
        with CaptureQueriesContext(
            connection,
        ) as queries:
            names(desk.get(URL))
        return len(queries)

    clinic.register(desk, **SECRETS)
    before = count()
    for _ in range(4):
        clinic.register(desk, allergies="x")
    assert count() == before


def test_healthcare_must_be_chosen(new_org, add_member, client_for):
    org, _owner = new_org()
    user, _ = add_member(org, "n@example.com", "healthcare_nurse")
    response = client_for(user, org, mfa=True).get(URL)
    assert response.status_code == 403 and response.json()["code"] == "module_not_enabled"
