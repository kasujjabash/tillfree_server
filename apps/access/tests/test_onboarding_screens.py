"""The onboarding screens end to end: organisation, industry, modules, team, launch."""

import pytest
from django.core import mail

from apps.access.models import Invitation, Membership, RoleAssignment
from apps.access.services.bulk_invitations import MAX_ROWS
from common.tenancy.context import tenant_context
from conftest import PASSWORD, run_industry

pytestmark = pytest.mark.django_db

ORG = "/api/v1/organisations/current/"
MODULES = f"{ORG}modules/"
INVITE = "/api/v1/invitations/"
DETAILS = {
    "organisation_type": "private_healthcare_provider",
    "size": "51-200",
    "contact_email": "admin@kirabo.example",
    "contact_phone": "+256414230118",
}


def _enabled(body) -> set[str]:
    return {m["code"] for i in body["industries"] for m in i["modules"] if m["enabled"]}


def _access(client):
    return client.get("/api/v1/me/access/").json()


# ------------------------------------------------------------------ organisation
def test_organisation_details_and_options(make_user, client_for):
    client = client_for(make_user())
    options = client.get("/api/v1/organisation-options/").json()
    kinds = {t["key"]: t["industry"] for t in options["types"]}
    assert kinds["private_healthcare_provider"] == "healthcare" and kinds["other"] is None
    assert "51-200" in {o["key"] for o in options["sizes"]}
    body = {"name": "Kirabo Home Health", "country_code": "UG", **DETAILS}
    created = client.post("/api/v1/organisations/", body, format="json")
    assert created.status_code == 201
    inside = {"HTTP_X_ORGANISATION_ID": created.json()["id"]}
    assert client.get(ORG, **inside).json().items() >= DETAILS.items()
    for bad in ({"organisation_type": "circus"}, {"size": "7"}, {"contact_phone": "0712"}):
        assert client.patch(ORG, bad, format="json", **inside).status_code == 400
    # Modules cannot be slipped in past their own checks.
    client.patch(ORG, {"industries": ["healthcare"]}, format="json", **inside)
    assert client.get(ORG, **inside).json()["industries"] == []


def test_logo(new_org, add_member, client_for):
    org, owner = new_org()
    client = client_for(owner, org)
    with tenant_context(org.id):
        from apps.documents.services import store_generated_file

        def store(kind, classification="internal"):
            return store_generated_file(
                user=owner,
                name="logo",
                content_type=kind,
                data=b"x",
                purpose="logo",
                classification=classification,
            )

        image, pdf = store("image/png"), store("application/pdf")
    url = f"{ORG}logo/"
    assert client.get(url).json()["url"] is None
    assert client.put(url, {"file": str(pdf.id)}, format="json").json()["code"] == "invalid_logo"
    assert client.put(url, {"file": str(image.id)}, format="json").status_code == 200
    staff = client_for(add_member(org, "s@example.com", "staff")[0], org)
    assert staff.get(url).json()["url"]
    assert staff.delete(url).status_code == 403
    assert client.delete(url).status_code == 204 and client.get(url).json()["url"] is None

    other, other_owner = new_org("Other", "other@example.com")
    foreign = client_for(other_owner, other).put(url, {"file": str(image.id)}, format="json")
    assert foreign.status_code == 404


def test_one_main_branch(new_org, client_for):
    org, owner = new_org()
    client = client_for(owner, org)

    def add(name, **extra):
        return client.post("/api/v1/branches/", {"name": name, **extra}, format="json").json()

    first, second = add("Kampala"), add("Entebbe")
    assert first["is_main"] is True and second["is_main"] is False
    first_url = f"/api/v1/branches/{first['id']}/"
    for change in ({"is_main": False}, {"is_active": False}):
        assert client.patch(first_url, change, format="json").status_code == 400
    third = add("Jinja", is_main=True)
    mains = [b["id"] for b in client.get("/api/v1/branches/").json()["results"] if b["is_main"]]
    assert mains == [third["id"]]


# ------------------------------------------------------------------ industry and modules
def test_industries_list(make_user, client_for):
    items = client_for(make_user()).get("/api/v1/industries/").json()
    assert [(i["key"], i["available"]) for i in items] == [
        ("healthcare", True),
        ("business", True),
        ("education", False),
        ("logistics", False),
        ("hospitality", False),
    ]
    modules = {m["name"]: m for m in items[0]["modules"]}
    assert len(modules) == 9 and modules["Patients"]["always_on"]
    assert not modules["Bedside Care"]["on_by_default"] and not modules["Laboratory"]["built"]


def test_the_choice_decides_the_dashboard(new_org, client_for):
    org, owner = new_org()
    client = client_for(owner, org)
    before = _access(client)
    assert "healthcare" not in before["modules"] and before["organisation"]["industries"] == []

    chosen = client.put(MODULES, {"industries": ["healthcare"]}, format="json")
    assert chosen.status_code == 200 and len(_enabled(chosen.json())) == 8  # not bedside care
    access = _access(client)
    assert access["organisation"]["industries"] == ["healthcare"]
    assert {"healthcare", "healthcare.appointments", "billing", "people"} <= set(access["modules"])
    assert access["all_branches"] is True and access["roles"][0]["role_name"] == "Owner"

    only_patients = {"modules": ["healthcare.patients"]}
    assert client.put(MODULES, only_patients, format="json").status_code == 200
    access = _access(client)
    assert not {"billing", "inventory", "customers", "healthcare.appointments"} & set(
        access["modules"]
    )
    assert not any(p.startswith(("billing.", "inventory.")) for p in access["permissions"])
    # Refused by the API, not only hidden.
    refused = client.get("/api/v1/invoices/")
    assert refused.status_code == 403 and refused.json()["code"] == "module_not_enabled"

    client.put(MODULES, {"industries": ["business"]}, format="json")
    access = _access(client)
    assert {"customers", "inventory", "billing", "finance"} <= set(access["modules"])
    assert not any(m.startswith("healthcare") for m in access["modules"])
    both = client.put(MODULES, {"industries": ["business", "healthcare"]}, format="json")
    assert "healthcare.patients" in _enabled(both.json())


def test_appointments_switched_off(new_org, add_member, client_for):
    org, _owner = new_org()
    run_industry(org)
    nurse, _ = add_member(org, "n@example.com", "healthcare_nurse")
    client = client_for(nurse, org, mfa=True)
    period = {"start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00Z"}
    assert client.get("/api/v1/appointments/", period).status_code == 200
    org.modules = ["healthcare.patients"]
    org.save()
    assert client.get("/api/v1/appointments/", period).json()["code"] == "module_not_enabled"
    assert client.get("/api/v1/patients/").status_code == 200
    assert "healthcare.appointment.view" not in _access(client)["permissions"]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"industries": ["education"]}, "industry_not_available"),
        ({"industries": ["circus"]}, "unknown_industry"),
        ({"industries": []}, "industry_required"),
        (
            {"industries": ["healthcare"], "modules": ["healthcare.appointments"]},
            "module_required",
        ),
        ({"industries": ["business"], "modules": ["healthcare.patients"]}, "unknown_module"),
    ],
)
def test_impossible_choices(new_org, client_for, body, code):
    org, owner = new_org()
    response = client_for(owner, org).put(MODULES, body, format="json")
    assert response.status_code == 400 and response.json()["code"] == code


def test_only_managers_of_the_organisation_choose_modules(new_org, add_member, client_for):
    org, _owner = new_org()
    staff, _ = add_member(org, "s@example.com", "staff")
    client = client_for(staff, org)
    assert client.get(MODULES).status_code == 200
    assert client.put(MODULES, {"industries": ["business"]}, format="json").status_code == 403


# ------------------------------------------------------------------ clinical roles
def _invite(client, email="nurse@example.com", role="healthcare_nurse", **extra):
    return client.post(INVITE, {"email": email, "template_key": role, **extra}, format="json")


def _accept(api, message) -> None:
    token = str(message.body).split("#token=")[1].split()[0]
    body = {"token": token, "full_name": "Grace N", "password": PASSWORD}
    assert api.post(f"{INVITE}accept-new/", body, format="json").status_code == 201


def test_owner_invites_a_nurse_and_every_owner_is_told(
    api, new_org, client_for, django_capture_on_commit_callbacks
):
    org, owner = new_org()
    run_industry(org)
    with django_capture_on_commit_callbacks(execute=True):
        assert _invite(client_for(owner, org), full_name="Grace N").status_code == 201
    token = str(mail.outbox[0].body).split("#token=")[1].split()[0]
    preview = api.post(f"{INVITE}preview/", {"token": token}, format="json").json()
    assert (preview["full_name"], preview["account_exists"]) == ("Grace N", False)
    with django_capture_on_commit_callbacks(execute=True):
        _accept(api, mail.outbox[0])
    notices = [m for m in mail.outbox if "Sensitive access" in m.subject]
    assert [m.to for m in notices] == [["owner@example.com"]]
    # The Owner sees patients too, but only with two-step verification.
    assert client_for(owner, org, mfa=True).get("/api/v1/patients/").status_code == 200
    assert client_for(owner, org).get("/api/v1/patients/").json()["code"] == "mfa_required"


def test_owner_manages_clinical_staff_but_never_appoints_themselves(
    new_org, add_member, client_for
):
    org, owner = new_org()
    run_industry(org)
    client = client_for(owner, org)
    _user, nurse = add_member(org, "n@example.com", "healthcare_nurse")
    with tenant_context(org.id):
        me = Membership.objects.get(user=owner)
        assignment = RoleAssignment.objects.get(membership=nurse)
    grant = "/api/v1/role-assignments/"
    lead = {"template_key": "healthcare_clinical_lead"}
    himself = client.post(grant, {"membership": str(me.id), **lead}, format="json")
    assert himself.status_code == 403 and himself.json()["code"] == "cannot_grant"
    given = client.post(grant, {"membership": str(nurse.id), **lead}, format="json")
    assert given.status_code == 201
    assert client.delete(f"{grant}{assignment.id}/").status_code == 204
    assert client.post(f"/api/v1/memberships/{nurse.id}/suspend/").status_code == 200
    assert client.delete(f"/api/v1/memberships/{nurse.id}/").status_code == 204


def test_clinical_exception_is_for_owners_and_built_in_roles_only(new_org, add_member, client_for):
    org, owner = new_org()
    run_industry(org)
    admin = client_for(add_member(org, "a@example.com", "administrator")[0], org)
    assert _invite(admin).json()["code"] == "cannot_grant"
    _user, nurse = add_member(org, "n@example.com", "healthcare_nurse")
    assert admin.post(f"/api/v1/memberships/{nurse.id}/suspend/").status_code == 403
    custom = client_for(owner, org).post(
        "/api/v1/roles/",
        {"name": "Peek", "permissions": ["healthcare.sensitive_flag.view"]},
        format="json",
    )
    assert custom.status_code == 403 and custom.json()["code"] == "cannot_grant"


def test_roles_of_a_module_that_is_off_cannot_be_given(new_org, client_for):
    org, owner = new_org()
    client = client_for(owner, org)
    assert _invite(client).json()["code"] == "module_not_enabled"
    templates = {t["key"]: t for t in client.get("/api/v1/role-templates/").json()}
    assert templates["healthcare_laboratory"]["module"] == "healthcare"
    assert templates["healthcare_delivery"]["name"] == "Delivery Personnel"


# ------------------------------------------------------------------ inviting many
def test_bulk_invite_reports_each_row(new_org, client_for, django_capture_on_commit_callbacks):
    org, owner = new_org()
    run_industry(org)
    client = client_for(owner, org)
    people = [
        {"email": "a@example.com", "full_name": "A", "template_key": "healthcare_nurse"},
        {"email": "not-an-email", "template_key": "staff"},
        {"email": "A@example.com", "template_key": "staff"},
        {"email": "b@example.com"},
        {"email": "c@example.com", "template_key": "staff"},
    ]
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(f"{INVITE}bulk/", {"invitations": people}, format="json")
    body = response.json()
    assert response.status_code == 200 and (body["sent"], body["failed"]) == (2, 3)
    assert [r["sent"] for r in body["results"]] == [True, False, False, False, True]
    assert body["results"][1]["field"] == "email"
    assert body["results"][2]["code"] == "invitation_pending"
    assert sorted(m.to[0] for m in mail.outbox) == ["a@example.com", "c@example.com"]


def test_csv_invite(new_org, client_for):
    org, owner = new_org()
    run_industry(org)
    client = client_for(owner, org)
    client.post("/api/v1/branches/", {"name": "Entebbe"}, format="json")
    text = (
        "\ufeffName,Email,Role,Branch\r\n"
        '"Nakato, Grace",g@example.com,nurse,Entebbe\r\n'
        "\r\n"
        "B,b@example.com,Wizard,\r\n"
        "C,c@example.com,Laboratory Personnel,Gulu\r\n"
    )
    body = client.post(f"{INVITE}bulk-csv/", {"csv": text}, format="json").json()
    assert [r["code"] for r in body["results"]] == ["", "unknown_role", "unknown_branch"]
    invitation = body["results"][0]["invitation"]
    assert invitation["full_name"] == "Nakato, Grace" and invitation["branch"]
    too_many = "email,role\n" + "\n".join(f"p{i}@example.com,staff" for i in range(MAX_ROWS + 1))
    for bad, code in ((too_many, "too_many_rows"), ("a,b\n1,2", "invalid_csv")):
        response = client.post(f"{INVITE}bulk-csv/", {"csv": bad}, format="json")
        assert response.status_code == 400 and response.json()["code"] == code
    with tenant_context(org.id):
        assert Invitation.objects.count() == 1


def test_bulk_invite_needs_permission_and_is_rate_limited(new_org, add_member, client_for):
    org, owner = new_org()
    staff = client_for(add_member(org, "s@example.com", "staff")[0], org)
    rows = {"invitations": [{"email": "x@example.com", "template_key": "staff"}]}
    assert staff.post(f"{INVITE}bulk/", rows, format="json").status_code == 403
    client = client_for(owner, org)
    codes = [client.post(f"{INVITE}bulk/", rows, format="json").status_code for _ in range(21)]
    assert codes[0] == 200 and codes[-1] == 429


# ------------------------------------------------------------------ launch
def test_onboarding_progress_and_launch(new_org, add_member, client_for):
    org, owner = new_org()
    client = client_for(owner, org)
    url = f"{ORG}onboarding/"
    assert client.get(url).json()["current_step"] == "organisation"
    assert client.post(f"{url}complete/").json()["code"] == "onboarding_incomplete"
    client.patch(ORG, DETAILS, format="json")
    assert client.get(url).json()["current_step"] == "industry"
    client.put(MODULES, {"industries": ["healthcare"]}, format="json")
    assert client.get(url).json()["current_step"] == "branches"
    client.post("/api/v1/branches/", {"name": "Kampala"}, format="json")
    _invite(client)
    assert _access(client)["onboarding_completed"] is False
    done = client.post(f"{url}complete/")
    assert done.status_code == 200 and done.json()["completed_at"]
    assert done.json()["summary"] == {
        "organisation_name": org.name,
        "industries": ["Healthcare Management"],
        "branches": 1,
        "departments": 0,
        "modules": 8,
        "invitations_sent": 1,
        "members": 1,
    }
    steps = {s["key"]: s for s in done.json()["next_steps"]}
    assert list(steps) == [
        "register_patient",
        "create_appointment",
        "print_qr_labels",
        "review_roles",
    ]
    assert not steps["print_qr_labels"]["built"] and not any(s["done"] for s in steps.values())
    ticked = client.post(f"{url}next-steps/review_roles/done/").json()["next_steps"]
    assert [s["key"] for s in ticked if s["done"]] == ["review_roles"]
    assert client.post(f"{url}next-steps/nope/done/").status_code == 404
    assert _access(client)["onboarding_completed"] is True
    staff = client_for(add_member(org, "s@example.com", "staff")[0], org)
    assert staff.get(url).status_code == 403


def test_no_trial_or_limits_while_plans_are_off(new_org, client_for):
    org, owner = new_org()
    client = client_for(owner, org)
    body = client.get("/api/v1/subscription/").json()
    assert body["plan_code"] is None and all(u["limit"] is None for u in body["usage"])
    for name in ("A", "B", "C", "D"):
        assert client.post("/api/v1/branches/", {"name": name}, format="json").status_code == 201
