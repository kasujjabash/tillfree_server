"""Cross-tenant and IDOR attacks against every tenant endpoint (03-multi-tenancy.md §8).

Org A's Owner holds every permission in A. Even so, nothing of Org B may be read,
changed or referenced, whether by guessing IDs or by sending B's header.
"""

import pytest
from django.urls import URLPattern, URLResolver, get_resolver

from apps.access.api.base import TenantAPIMixin
from apps.access.models import Invitation, Membership, Role, RoleAssignment, SupportAccessGrant
from apps.organisations.models import Branch, Department
from common.tenancy.context import tenant_context
from conftest import run_industry

pytestmark = [pytest.mark.security, pytest.mark.django_db]


@pytest.fixture
def two_orgs(new_org, make_staff):
    org_a, owner_a = new_org("Org A", "owner-a@example.com")
    org_b, owner_b = new_org("Org B", "owner-b@example.com")
    with tenant_context(org_b.id):
        branch = Branch.objects.create(
            name="B branch", country_code="UG", timezone="Africa/Kampala"
        )
        objects = {
            "branches": branch,
            "departments": Department.objects.create(name="B dept"),
            "memberships": Membership.objects.get(user=owner_b),
            "roles": Role.objects.create(name="B role", permissions=[]),
            "role-assignments": RoleAssignment.objects.get(membership__user=owner_b),
            "invitations": Invitation.objects.create(
                email="x@example.com",
                token_hash="h" * 64,
                template_key="staff",
                expires_at="2099-01-01T00:00:00Z",
            ),
            "support-grants": SupportAccessGrant.objects.create(
                staff_user=make_staff(), reason="r", duration_minutes=10
            ),
        }
    return org_a, owner_a, org_b, objects


DETAIL_ROUTES = ["branches", "departments", "memberships", "roles", "invitations", "support-grants"]


@pytest.mark.parametrize("route", DETAIL_ROUTES)
def test_reading_other_tenants_object_by_id_is_404(two_orgs, client_for, route):
    org_a, owner_a, _org_b, objects = two_orgs
    response = client_for(owner_a, org_a).get(f"/api/v1/{route}/{objects[route].id}/")
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("route", "method", "suffix", "body"),
    [
        ("branches", "patch", "", {"name": "pwned"}),
        ("departments", "patch", "", {"name": "pwned"}),
        ("departments", "delete", "", None),
        ("memberships", "post", "suspend/", None),
        ("memberships", "delete", "", None),
        ("roles", "patch", "", {"name": "pwned"}),
        ("roles", "delete", "", None),
        ("role-assignments", "delete", "", None),
        ("invitations", "post", "revoke/", None),
        ("invitations", "post", "temporary-password/", None),
        ("support-grants", "post", "approve/", None),
    ],
)
def test_changing_other_tenants_object_by_id_is_404(
    two_orgs, client_for, route, method, suffix, body
):
    org_a, owner_a, _org_b, objects = two_orgs
    client = client_for(owner_a, org_a)
    response = getattr(client, method)(
        f"/api/v1/{route}/{objects[route].id}/{suffix}", body, format="json"
    )
    assert response.status_code == 404


LIST_ROUTES = [
    "branches",
    "departments",
    "memberships",
    "roles",
    "role-assignments",
    "invitations",
    "support-grants",
    "audit-events",
]


@pytest.mark.parametrize("route", LIST_ROUTES)
def test_lists_never_contain_other_tenants_rows(two_orgs, client_for, route):
    org_a, owner_a, _org_b, objects = two_orgs
    body = client_for(owner_a, org_a).get(f"/api/v1/{route}/").json()
    ids = {str(row["id"]) for row in body["results"]}
    if route in objects:
        assert str(objects[route].id) not in ids


@pytest.mark.parametrize("route", [*LIST_ROUTES, "me/access", "organisations/current"])
def test_sending_another_tenants_header_is_404(two_orgs, client_for, route):
    _org_a, owner_a, org_b, _objects = two_orgs
    assert client_for(owner_a, org_b).get(f"/api/v1/{route}/").status_code == 404


def test_cannot_reference_other_tenants_objects_in_writes(two_orgs, client_for):
    org_a, owner_a, _org_b, objects = two_orgs
    client = client_for(owner_a, org_a)
    dept = client.post(
        "/api/v1/departments/", {"name": "X", "branch": str(objects["branches"].id)}, format="json"
    )
    assert dept.status_code == 400 and dept.json()["errors"][0]["field"] == "branch"
    assign = client.post(
        "/api/v1/role-assignments/",
        {"membership": str(objects["memberships"].id), "template_key": "staff"},
        format="json",
    )
    assert assign.status_code == 400
    custom_role = client.post(
        "/api/v1/role-assignments/",
        {"membership": str(objects["memberships"].id), "role": str(objects["roles"].id)},
        format="json",
    )
    assert custom_role.status_code == 400


# ------------------------------------------------------------------ declarations
def _tenant_endpoints(
    resolver: URLResolver | None = None, prefix: str = ""
) -> list[tuple[str, object]]:
    resolver = resolver or get_resolver()
    found = []
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            found += _tenant_endpoints(pattern, prefix + str(pattern.pattern))
        elif isinstance(pattern, URLPattern):
            cls = getattr(pattern.callback, "cls", None)
            if cls and issubclass(cls, TenantAPIMixin):
                found.append((prefix + str(pattern.pattern), pattern.callback))
    return found


def test_tenant_endpoints_exist():
    assert len(_tenant_endpoints()) >= 10


@pytest.mark.parametrize("path_callback", _tenant_endpoints(), ids=lambda pc: pc[0])
def test_every_tenant_action_declares_a_permission(path_callback):
    """No tenant endpoint can be reached without an explicit permission decision."""
    _path, callback = path_callback
    cls = callback.cls
    actions = getattr(callback, "actions", None)
    if actions:  # viewset: http method -> action name
        keys = set(actions.values())
    else:
        keys = {
            m for m in cls.http_method_names if hasattr(cls, m) and m not in ("options", "head")
        }
    missing = keys - set(cls.required_permissions)
    assert missing == set(), f"{cls.__name__} lacks permissions for {missing}"


def test_unsupported_methods_are_405_not_500(new_org, client_for):
    org, owner = new_org()
    with tenant_context(org.id):
        role = Role.objects.create(name="R", permissions=[])
    client = client_for(owner, org)
    assert client.put(f"/api/v1/roles/{role.id}/", {}, format="json").status_code == 405
    assert client.delete("/api/v1/branches/").status_code == 405


# ------------------------------------------------------------------ Phase 3 domains
@pytest.fixture
def org_b_records(plans_on, new_org):
    from django.utils import timezone

    from apps.documents.models import FileObject
    from apps.notifications.models import Notification, NotificationTemplate
    from apps.subscriptions.models import Subscription, SubscriptionInvoice

    org_a, owner_a = new_org("Org A", "owner-a@example.com")
    org_b, owner_b = new_org("Org B", "owner-b@example.com")
    with tenant_context(org_b.id):
        records = {
            "files": FileObject.objects.create(
                storage_key=f"org/{org_b.id}/files/x",
                original_name="secret.pdf",
                declared_content_type="application/pdf",
                content_type="application/pdf",
                size_bytes=10,
                status="available",
                uploaded_by=owner_b,
            ),
            "notifications": Notification.objects.create(
                recipient=owner_b, category="access.member_joined", title="t", body="b"
            ),
            "notification-templates": NotificationTemplate.objects.create(
                category="access.member_joined", channel="in_app", subject="s", body="b"
            ),
        }
        sub = Subscription.objects.get()
        records["invoice"] = SubscriptionInvoice.objects.create(
            subscription=sub,
            number="TF-B-1",
            period_start=timezone.now(),
            period_end=timezone.now(),
            amount=1,
            currency="UGX",
            due_at=timezone.now(),
        )
    return org_a, owner_a, org_b, records


@pytest.mark.parametrize(
    ("route", "suffix", "method"),
    [
        ("files", "", "get"),
        ("files", "download/", "get"),
        ("files", "complete/", "post"),
        ("files", "", "delete"),
        ("notifications", "read/", "post"),
        ("notification-templates", "", "get"),
        ("notification-templates", "", "patch"),
        ("notification-templates", "", "delete"),
    ],
)
def test_phase3_objects_of_other_tenants_are_404(org_b_records, client_for, route, suffix, method):
    org_a, owner_a, _org_b, records = org_b_records
    client = client_for(owner_a, org_a)
    response = getattr(client, method)(
        f"/api/v1/{route}/{records[route].id}/{suffix}", {}, format="json"
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "route", ["files", "notifications", "notification-templates", "subscription/invoices"]
)
def test_phase3_lists_never_contain_other_tenants_rows(org_b_records, client_for, route):
    org_a, owner_a, _org_b, records = org_b_records
    rows = client_for(owner_a, org_a).get(f"/api/v1/{route}/").json()["results"]
    foreign = {str(r.id) for r in records.values()}
    assert not foreign & {str(row["id"]) for row in rows}


def test_platform_cannot_mark_another_orgs_invoice_via_wrong_org(
    org_b_records, make_staff, client_for
):
    org_a, _owner_a, _org_b, records = org_b_records
    staff = make_staff()
    response = client_for(staff, mfa=True).post(
        f"/api/v1/platform/organisations/{org_a.id}/invoices/{records['invoice'].id}/mark-paid/"
    )
    assert response.status_code == 404


# ------------------------------------------------------------------ Phase 4 domains
@pytest.fixture
def commerce_b(new_org):
    from decimal import Decimal

    from apps.billing.models import Invoice, Payment
    from apps.customers.models import Customer
    from apps.finance.models import ReportExport
    from apps.inventory.models import Product, PurchaseOrder, StockBatch, Supplier
    from apps.organisations.models import Branch

    org_a, owner_a = new_org("Org A", "owner-a@example.com")
    org_b, owner_b = new_org("Org B", "owner-b@example.com")
    with tenant_context(org_b.id):
        shop = Branch.objects.create(name="B shop", country_code="UG", timezone="Africa/Kampala")
        item = Product.objects.create(
            name="B secret product", sale_price=Decimal(1), currency="UGX"
        )
        supplier = Supplier.objects.create(name="B supplier")
        invoice = Invoice.objects.create(
            branch=shop, currency="UGX", total=Decimal(5), status="issued"
        )
        records = {
            "products": item,
            "suppliers": supplier,
            "customers": Customer.objects.create(name="B customer", phone="+256712345678"),
            "invoices": invoice,
            "purchase-orders": PurchaseOrder.objects.create(
                supplier=supplier, branch=shop, currency="UGX"
            ),
            "reports/exports": ReportExport.objects.create(kind="customers", requested_by=owner_b),
            "payments": Payment.objects.create(
                invoice=invoice, method="cash", amount=Decimal(1), currency="UGX"
            ),
            "batch": StockBatch.objects.create(
                product=item, branch=shop, unit_cost=1, quantity_received=1, quantity_remaining=1
            ),
            "branch": shop,
        }
    return org_a, owner_a, records


@pytest.mark.parametrize(
    "route",
    [
        "products",
        "suppliers",
        "customers",
        "invoices",
        "purchase-orders",
        "reports/exports",
        "payments",
    ],
)
def test_phase4_objects_of_other_tenants_are_404(commerce_b, client_for, route):
    org_a, owner_a, records = commerce_b
    assert (
        client_for(owner_a, org_a).get(f"/api/v1/{route}/{records[route].id}/").status_code == 404
    )


@pytest.mark.parametrize(
    ("path", "suffix", "body"),
    [
        ("invoices", "issue/", {}),
        ("invoices", "void/", {"reason": "x"}),
        ("invoices", "payments/", {"method": "cash", "amount": "1"}),
        ("purchase-orders", "order/", {}),
    ],
)
def test_phase4_actions_on_other_tenants_are_404(commerce_b, client_for, path, suffix, body):
    org_a, owner_a, records = commerce_b
    response = client_for(owner_a, org_a).post(
        f"/api/v1/{path}/{records[path].id}/{suffix}", body, format="json"
    )
    assert response.status_code == 404


def test_cannot_sell_or_receive_with_other_tenants_records(commerce_b, client_for):
    org_a, owner_a, records = commerce_b
    client = client_for(owner_a, org_a)
    sale = client.post(
        "/api/v1/sales/",
        {
            "branch": str(records["branch"].id),
            "lines": [{"product": str(records["products"].id), "quantity": "1"}],
        },
        format="json",
    )
    assert sale.status_code == 400
    write_off = client.post(
        "/api/v1/stock/write-off/",
        {
            "batch": str(records["batch"].id),
            "quantity": "1",
            "kind": "write_off_damaged",
            "reason": "x",
        },
        format="json",
    )
    assert write_off.status_code == 400


@pytest.mark.parametrize(
    "route",
    [
        "products",
        "suppliers",
        "customers",
        "invoices",
        "purchase-orders",
        "stock/batches",
        "stock/movements",
    ],
)
def test_phase4_lists_never_contain_other_tenants_rows(commerce_b, client_for, route):
    org_a, owner_a, records = commerce_b
    rows = client_for(owner_a, org_a).get(f"/api/v1/{route}/").json()["results"]
    foreign = {str(r.id) for r in records.values()}
    assert not foreign & {str(row["id"]) for row in rows}


# ------------------------------------------------------------------ Healthcare
@pytest.fixture
def clinics(new_org, add_member, client_for):
    """A clinical lead of clinic A, and records of clinic B."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.healthcare.models import Appointment, CareAssignment, ConsentForm, Patient

    org_a, _owner_a = new_org("Org A", "owner-a@example.com")
    org_b, owner_b = new_org("Org B", "owner-b@example.com")
    run_industry(org_a)
    run_industry(org_b)
    lead, _ = add_member(org_a, "lead@example.com", "healthcare_clinical_lead")
    with tenant_context(org_a.id):
        branch_a = Branch.objects.create(name="A", country_code="UG", timezone="Africa/Kampala")
    with tenant_context(org_b.id):
        branch = Branch.objects.create(name="B", country_code="UG", timezone="Africa/Kampala")
        patient = Patient.objects.create(
            number="PT-B",
            branch=branch,
            full_name="B patient",
            sex="male",
            birth_year=1980,
            phone="+256712345678",
            created_by=owner_b,
        )
        member = Membership.objects.get(user=owner_b)
        now = timezone.now()
        records = {
            "branch": branch,
            "membership": member,
            "patient": patient,
            "form": ConsentForm.objects.create(
                version=1, title="t", body="b", published_by=owner_b
            ),
            "care": CareAssignment.objects.create(
                patient=patient, staff=member, assigned_by=owner_b
            ),
            "appointment": Appointment.objects.create(
                patient=patient,
                branch=branch,
                kind="clinic",
                created_by=owner_b,
                starts_at=now,
                ends_at=now + timedelta(hours=1),
            ),
        }
    return client_for(lead, org_a, mfa=True), branch_a, records


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "patients/{patient}/"),
        ("patch", "patients/{patient}/"),
        ("get", "patients/{patient}/consents/"),
        ("post", "patients/{patient}/consents/"),
        ("get", "patients/{patient}/sensitive-flags/"),
        ("put", "patients/{patient}/sensitive-flags/"),
        ("get", "patients/{patient}/care-team/"),
        ("post", "patients/{patient}/care-team/"),
        ("post", "patients/{patient}/care-team/{care}/end/"),
        ("get", "patients/{patient}/access-log/"),
        ("get", "patients/{patient}/activity/"),
        ("get", "patients/{patient}/documents/"),
        ("post", "patients/{patient}/documents/"),
        ("get", "patients/{patient}/documents/{care}/"),
        ("delete", "patients/{patient}/documents/{care}/"),
        ("get", "appointments/{appointment}/"),
        ("patch", "appointments/{appointment}/"),
        ("post", "appointments/{appointment}/confirm/"),
        ("post", "appointments/{appointment}/complete/"),
        ("post", "appointments/{appointment}/no-show/"),
        ("post", "appointments/{appointment}/cancel/"),
    ],
)
def test_healthcare_objects_of_other_tenants_are_404(clinics, method, path):
    client, _branch, records = clinics
    url = "/api/v1/" + path.format(**{k: r.id for k, r in records.items()})
    assert getattr(client, method)(url, {}, format="json").status_code == 404


def test_healthcare_lists_and_references_stay_inside_the_tenant(clinics):
    client, branch, records = clinics
    assert client.get("/api/v1/patients/").json()["results"] == []
    # Their own standard wording, not the other clinic's form.
    forms = client.get("/api/v1/consent-forms/").json()["results"]
    assert len(forms) == 1 and forms[0]["id"] != str(records["form"].id)
    for terms in ({"query": "B patient"}, {"phone": "+256712345678"}):
        found = client.post("/api/v1/patients/search/", terms, format="json")
        assert found.status_code == 200 and found.json()["results"] == []
    period = {"start": "2026-01-01T00:00:00Z", "end": "2026-02-01T00:00:00Z"}
    assert client.get("/api/v1/appointments/", period).json()["results"] == []
    register = client.post(
        "/api/v1/patients/",
        {
            "full_name": "X",
            "sex": "male",
            "birth_year": 1980,
            "branch": str(branch.id),
            "consent": {"form": str(records["form"].id), "granted": True, "method": "verbal"},
        },
        format="json",
    )
    assert register.status_code == 400
    booking = {
        "patient": str(records["patient"].id),
        "branch": str(branch.id),
        "kind": "clinic",
        "starts_at": "2099-01-01T08:00:00Z",
        "ends_at": "2099-01-01T09:00:00Z",
    }
    assert client.post("/api/v1/appointments/", booking, format="json").status_code == 404
