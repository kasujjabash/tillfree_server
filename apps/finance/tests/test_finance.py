import csv
import io
from decimal import Decimal

import pytest

from apps.customers.models import Customer
from apps.documents.storage import InMemoryObjectStorage
from apps.finance.models import DailySales
from apps.finance.services import rebuild
from common.tenancy.context import tenant_context
from tests.commerce import branch, product, sale, stock, today

pytestmark = pytest.mark.django_db


def _shop(new_org, client_for, capture):
    org, owner = new_org()
    shop = branch(org)
    item = product(org, price="10000")
    stock(org, item, shop, 20, 6000)
    client = client_for(owner, org)
    with capture(execute=True):  # events -> finance handlers
        paid = sale(client, shop, [(item, 2)], payments=[("cash", 15000), ("card", 5000)]).json()
        unpaid = sale(client, shop, [(item, 1)]).json()
        client.post(
            f"/api/v1/invoices/{unpaid['id']}/void/", {"reason": "wrong item"}, format="json"
        )
        refunded = sale(client, shop, [(item, 1)], payments=[("cash", 10000)]).json()
        client.post(
            f"/api/v1/invoices/{refunded['id']}/refund/", {"reason": "returned"}, format="json"
        )
    return org, owner, client, paid


def test_sales_report_reflects_sales_voids_refunds_and_payments(
    new_org, client_for, django_capture_on_commit_callbacks
):
    _org, _owner, client, _paid = _shop(new_org, client_for, django_capture_on_commit_callbacks)
    report = client.get("/api/v1/reports/sales/").json()
    totals = report["totals"]
    assert totals["invoices"] == 3
    assert Decimal(totals["gross_sales"]) == Decimal(40000)
    assert Decimal(totals["voids"]) == Decimal(10000) and Decimal(totals["refunds"]) == Decimal(
        10000
    )
    assert Decimal(totals["net_sales"]) == Decimal(20000)
    assert Decimal(totals["cost_of_goods_sold"]) == Decimal(12000)
    assert Decimal(totals["gross_profit"]) == Decimal(8000)
    payments = {p["method"]: Decimal(p["amount"]) for p in report["payments"]}
    assert payments == {"cash": Decimal(25000), "card": Decimal(5000)}


def test_rebuild_matches_live_aggregates(new_org, client_for, django_capture_on_commit_callbacks):
    org, _owner, client, _paid = _shop(new_org, client_for, django_capture_on_commit_callbacks)
    before = client.get("/api/v1/reports/sales/").json()["totals"]
    with tenant_context(org.id):
        rebuild(today(), today())
        assert DailySales.objects.count() == 1
    assert client.get("/api/v1/reports/sales/").json()["totals"] == before


def test_profit_needs_cost_permission(
    new_org, add_member, client_for, django_capture_on_commit_callbacks
):
    org, _owner, _client, _paid = _shop(new_org, client_for, django_capture_on_commit_callbacks)
    from apps.access.models import Role

    with tenant_context(org.id):
        role = Role.objects.create(name="Accountant", permissions=["finance.report.view"])
    accountant, _ = add_member(org, "acc@example.com", None, role=role)
    totals = client_for(accountant, org).get("/api/v1/reports/sales/").json()["totals"]
    assert "gross_profit" not in totals and "cost_of_goods_sold" not in totals
    assert "net_sales" in totals


def test_reports_are_sensitive(new_org, add_member, client_for):
    org, _owner = new_org()
    cashier, _ = add_member(org, "c@example.com", "cashier")
    assert client_for(cashier, org).get("/api/v1/reports/sales/").status_code == 403


def test_top_products(new_org, client_for, django_capture_on_commit_callbacks):
    _org, _owner, client, _paid = _shop(new_org, client_for, django_capture_on_commit_callbacks)
    [top] = client.get("/api/v1/reports/top-products/").json()["products"]
    assert (top["name"], top["quantity"], top["sales"]) == ("Panadol", "2.000", "20000.0000")


def test_report_range_is_limited(new_org, client_for):
    org, owner = new_org()
    response = client_for(owner, org).get(
        "/api/v1/reports/sales/?date_from=2024-01-01&date_to=2026-01-01"
    )
    assert response.status_code == 400 and response.json()["code"] == "range_too_long"


def test_csv_export_is_built_safely_and_downloadable_by_requester(
    new_org, add_member, client_for, django_capture_on_commit_callbacks
):
    InMemoryObjectStorage.objects.clear()
    org, owner = new_org()
    with tenant_context(org.id):
        Customer.objects.create(name='=HYPERLINK("http://evil","click")', phone="+256712345678")
    client = client_for(owner, org)
    with django_capture_on_commit_callbacks(execute=True):
        export = client.post("/api/v1/reports/exports/", {"kind": "customers"}, format="json")
    assert export.status_code == 202
    ready = client.get(f"/api/v1/reports/exports/{export.json()['id']}/").json()
    assert ready["status"] == "ready" and ready["row_count"] == 1
    url = client.get(f"/api/v1/files/{ready['file_id']}/download/")
    assert url.status_code == 200
    key = next(iter(InMemoryObjectStorage.objects))
    rows = list(csv.reader(io.StringIO(InMemoryObjectStorage.objects[key][0].decode("utf-8-sig"))))
    assert rows[1][0].startswith("'=")  # formula neutralised

    other, _ = add_member(org, "m@example.com", "manager")
    assert (
        client_for(other, org).get(f"/api/v1/files/{ready['file_id']}/").status_code == 404
    )  # sensitive, not theirs


def test_sales_export_needs_dates(new_org, client_for):
    org, owner = new_org()
    response = client_for(owner, org).post(
        "/api/v1/reports/exports/", {"kind": "sales_invoices"}, format="json"
    )
    assert response.status_code == 400
