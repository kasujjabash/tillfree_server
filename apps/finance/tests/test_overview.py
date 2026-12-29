from datetime import timedelta
from decimal import Decimal

import pytest

from apps.billing.models import Invoice
from apps.finance.models import DailySales
from apps.organisations.public import local_date
from common.tenancy.context import tenant_context
from tests.commerce import branch, product, sale, stock

pytestmark = pytest.mark.django_db
URL = "/api/v1/reports/overview/"


@pytest.fixture
def shop(new_org, client_for, django_capture_on_commit_callbacks):
    """Two branches. Main sold 2 paid (cash and card) and 1 unpaid, now overdue."""
    org, owner = new_org()
    main, second = branch(org), branch(org, "Second")
    item = product(org, price="10000", reorder_level=Decimal(20))
    product(org, "Never stocked")
    stock(org, item, main, 10, 6000, days=10)
    stock(org, item, second, 5, 6000, days=-1)
    client = client_for(owner, org)
    with django_capture_on_commit_callbacks(execute=True):
        sale(client, main, [(item, 2)], payments=[("cash", 15000), ("card", 5000)])
        unpaid = sale(client, main, [(item, 1)]).json()
    with tenant_context(org.id):
        late = local_date(org) - timedelta(days=1)
        Invoice.objects.filter(pk=unpaid["id"]).update(due_date=late)
    return org, client, main, second


def test_new_organisation_gets_zeros(new_org, client_for):
    org, owner = new_org()
    body = client_for(owner, org).get(URL).json()
    assert body["sales"]["today"]["count"] == 0
    assert Decimal(body["sales"]["today"]["total"]) == 0
    months = body["sales"]["by_month"]
    assert len(months) == local_date(org).month and months[0]["previous"] is None
    assert body["receivables"]["open_count"] == 0 and body["recent_sales"] == []
    assert body["stock"] == {"low": 0, "out": 0, "expired": 0, "expiring": 0, "restock": []}


def test_figures(shop):
    org, client, _main, _second = shop
    today = local_date(org)
    with tenant_context(org.id):
        DailySales.objects.create(
            business_date=today - timedelta(days=7),
            branch=_main,
            currency="UGX",
            invoices_count=1,
            gross_sales=9000,
            refunds_total=1000,
        )
        DailySales.objects.create(
            business_date=today.replace(year=today.year - 1, day=1),
            branch=_main,
            currency="UGX",
            invoices_count=1,
            gross_sales=7000,
        )
    body = client.get(URL).json()
    now = body["sales"]["today"]
    assert (Decimal(now["total"]), now["count"]) == (Decimal(30000), 2)
    assert Decimal(now["same_day_last_week"]) == Decimal(8000)
    month = body["sales"]["by_month"][-1]
    assert Decimal(month["previous"]) == Decimal(7000)
    assert Decimal(month["current"]) >= Decimal(30000)
    owed = body["receivables"]
    assert (owed["open_count"], owed["overdue_count"]) == (1, 1)
    assert Decimal(owed["outstanding"]) == Decimal(owed["overdue"]) == Decimal(10000)
    assert [s["payment_methods"] for s in body["recent_sales"]] == [[], ["cash", "card"]]
    found = body["stock"]
    assert (found["low"], found["out"], found["expiring"], found["expired"]) == (1, 1, 1, 1)
    assert [p["name"] for p in found["restock"]] == ["Never stocked", "Panadol"]


def test_branch_filter(shop):
    _org, client, main, second = shop
    here = client.get(f"{URL}?branch={main.id}").json()
    there = client.get(f"{URL}?branch={second.id}").json()
    assert Decimal(here["sales"]["today"]["total"]) == Decimal(30000)
    assert Decimal(there["sales"]["today"]["total"]) == 0
    assert there["receivables"]["open_count"] == 0 and there["recent_sales"] == []
    assert Decimal(there["stock"]["restock"][1]["on_hand"]) == Decimal(5)
    assert client.get(f"{URL}?branch=nope").status_code == 400


@pytest.mark.security
def test_each_block_needs_its_permission(shop, add_member, client_for):
    org, _client, main, second = shop

    def blocks(role, at=None):
        user, _ = add_member(org, f"{role}{at and at.name}@example.com", role, branch=at)
        client = client_for(user, org)
        return client, client.get(URL).json()

    _, cashier = blocks("cashier")
    assert cashier["sales"] is None and cashier["stock"] is None
    assert cashier["receivables"]["open_count"] == 1
    _, keeper = blocks("storekeeper")
    assert keeper["recent_sales"] is None and keeper["stock"]["low"] == 1
    _, staff = blocks("staff")
    assert {staff[k] for k in ("sales", "receivables", "recent_sales", "stock")} == {None}
    # Someone who works at one branch sees that branch only.
    client, elsewhere = blocks("cashier", second)
    assert elsewhere["receivables"]["open_count"] == 0 and elsewhere["recent_sales"] == []
    assert client.get(f"{URL}?branch={main.id}").json()["recent_sales"] is None


@pytest.mark.security
def test_figures_never_cross_organisations(shop, new_org, client_for):
    _org, _client, main, _second = shop
    other, owner = new_org("Other", "other@example.com")
    client = client_for(owner, other)
    for url in (URL, f"{URL}?branch={main.id}"):
        body = client.get(url).json()
        assert Decimal(body["sales"]["today"]["total"]) == 0
        assert body["recent_sales"] == [] and body["stock"]["out"] == 0
