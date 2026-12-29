from decimal import Decimal
from uuid import uuid4

import pytest

from apps.billing.models import BillingSettings, Invoice
from apps.billing.pricing import line_amounts
from apps.inventory.models import StockBatch, StockMovement
from apps.organisations.models import Organisation
from common.tenancy.context import tenant_context
from tests.commerce import branch, product, sale, stock

pytestmark = pytest.mark.django_db


def _batches(org, prod):
    with tenant_context(org.id):
        return {
            b.batch_number: b.quantity_remaining for b in StockBatch.objects.filter(product=prod)
        }


# ------------------------------------------------------------------ pricing (pure)
@pytest.mark.parametrize(
    ("price", "inclusive", "charge", "digits", "expected"),
    [
        ("1180", True, True, 0, ("1000", "180", "1180")),  # 18% VAT inside a UGX price
        ("1000", False, True, 0, ("1000", "180", "1180")),  # 18% VAT on top
        ("1000", True, False, 0, ("1000", "0", "1000")),  # not VAT-registered
        ("99.99", True, True, 2, ("84.74", "15.25", "99.99")),
    ],
)
def test_line_amounts(price, inclusive, charge, digits, expected):
    result = line_amounts(
        quantity=Decimal(1),
        unit_price=Decimal(price),
        discount=Decimal(0),
        tax_rate=Decimal(18),
        prices_include_tax=inclusive,
        charge_tax=charge,
        minor_units=digits,
    )
    assert (str(result.subtotal), str(result.tax), str(result.total)) == expected


def test_discount_cannot_exceed_line():
    with pytest.raises(ValueError, match="discount"):
        line_amounts(
            quantity=Decimal(1),
            unit_price=Decimal(10),
            discount=Decimal(11),
            tax_rate=Decimal(0),
            prices_include_tax=True,
            charge_tax=False,
            minor_units=0,
        )


# ------------------------------------------------------------------ counter sales
def test_counter_sale_takes_stock_fefo_and_records_exact_cost(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    panadol = product(org)
    stock(org, panadol, shop, 10, 1300, days=300, number="LATE")
    stock(org, panadol, shop, 5, 1000, days=30, number="SOON")
    stock(org, panadol, shop, 4, 500, days=-1, number="EXPIRED")  # never sold

    response = sale(client_for(owner, org), shop, [(panadol, 7)], payments=[("cash", 14000)])
    assert response.status_code == 201, response.json()
    invoice = response.json()
    assert invoice["status"] == "paid" and invoice["number"].startswith("INV-")
    assert Decimal(invoice["total"]) == Decimal(14000)
    assert Decimal(invoice["cost_total"]) == Decimal(5 * 1000 + 2 * 1300)  # owner sees cost
    assert _batches(org, panadol) == {"SOON": Decimal(0), "LATE": Decimal(8), "EXPIRED": Decimal(4)}


def test_cannot_sell_more_than_sellable_stock(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    item = product(org)
    stock(org, item, shop, 2, 100, days=10)
    stock(org, item, shop, 50, 100, days=-5)  # expired: not sellable
    response = sale(client_for(owner, org), shop, [(item, 3)])
    assert response.status_code == 409 and response.json()["code"] == "insufficient_stock"
    with tenant_context(org.id):
        assert not Invoice.objects.exists()  # all or nothing


def test_retrying_a_sale_with_the_same_reference_never_duplicates_it(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    item = product(org)
    stock(org, item, shop, 10, 100)
    reference = uuid4()
    client = client_for(owner, org)
    first = sale(client, shop, [(item, 2)], payments=[("cash", 4000)], reference=reference).json()
    second = sale(client, shop, [(item, 2)], payments=[("cash", 4000)], reference=reference).json()
    assert first["id"] == second["id"]
    with tenant_context(org.id):
        assert Invoice.objects.count() == 1
        assert StockBatch.objects.get().quantity_remaining == Decimal(8)


def test_vat_registered_business_charges_country_vat(new_org, client_for):
    org, owner = new_org()  # Uganda: 18%
    shop = branch(org)
    item = product(org, price="1180")
    stock(org, item, shop, 5, 500)
    with tenant_context(org.id):
        BillingSettings.objects.create(vat_registered=True, tax_number="1000000000")
    invoice = sale(client_for(owner, org), shop, [(item, 1)]).json()
    assert (invoice["subtotal"], invoice["tax_total"], invoice["total"]) == (
        "1000.0000",
        "180.0000",
        "1180.0000",
    )
    assert invoice["status"] == "issued"  # no payment yet


def test_not_vat_registered_charges_no_tax(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    item = product(org, price="1180")
    stock(org, item, shop, 5, 500)
    invoice = sale(client_for(owner, org), shop, [(item, 1)]).json()
    assert invoice["tax_total"] == "0.0000"


def test_branch_in_another_country_uses_that_countrys_vat(new_org, client_for):
    org, owner = new_org()
    nairobi = branch(org, "Nairobi", country="KE", tz="Africa/Nairobi")
    item = product(org, price="1160")
    stock(org, item, nairobi, 5, 500)
    with tenant_context(org.id):
        BillingSettings.objects.create(vat_registered=True, tax_number="X1")
    invoice = sale(client_for(owner, org), nairobi, [(item, 1)]).json()
    assert invoice["tax_total"] == "160.0000"  # Kenya 16%


# ------------------------------------------------------------------ payments
def test_partial_payments_and_overpayment_guard(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    item = product(org, price="10000")
    stock(org, item, shop, 5, 5000)
    client = client_for(owner, org)
    invoice = sale(client, shop, [(item, 1)]).json()
    url = f"/api/v1/invoices/{invoice['id']}/payments/"
    assert client.post(url, {"method": "cash", "amount": "4000"}, format="json").status_code == 201
    over = client.post(url, {"method": "card", "amount": "7000"}, format="json")
    assert over.status_code == 400 and over.json()["errors"][0]["code"] == "invalid_amount"
    paid = client.post(
        url, {"method": "card", "amount": "6000"}, format="json", HTTP_IDEMPOTENCY_KEY="k-1"
    )
    again = client.post(
        url, {"method": "card", "amount": "6000"}, format="json", HTTP_IDEMPOTENCY_KEY="k-1"
    )
    assert paid.json()["id"] == again.json()["id"]  # retried safely
    detail = client.get(f"/api/v1/invoices/{invoice['id']}/").json()
    assert detail["status"] == "paid" and detail["balance"] == "0.0000"


# ------------------------------------------------------------------ voids and refunds
def test_void_returns_stock_but_paid_invoices_must_be_refunded(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    item = product(org)
    stock(org, item, shop, 10, 100, number="B1")
    client = client_for(owner, org)
    unpaid = sale(client, shop, [(item, 3)]).json()
    assert (
        client.post(
            f"/api/v1/invoices/{unpaid['id']}/void/", {"reason": "mistake"}, format="json"
        ).status_code
        == 200
    )
    assert _batches(org, item) == {"B1": Decimal(10)}

    paid = sale(client, shop, [(item, 2)], payments=[("cash", 4000)]).json()
    refused = client.post(f"/api/v1/invoices/{paid['id']}/void/", {"reason": "x"}, format="json")
    assert refused.status_code == 409 and refused.json()["code"] == "not_voidable"
    refunded = client.post(
        f"/api/v1/invoices/{paid['id']}/refund/", {"reason": "returned"}, format="json"
    )
    assert refunded.json()["status"] == "refunded"
    assert _batches(org, item) == {"B1": Decimal(10)}
    again = client.post(
        f"/api/v1/invoices/{paid['id']}/refund/", {"reason": "twice"}, format="json"
    )
    assert again.status_code == 409


def test_stock_ledger_is_append_only(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    item = product(org)
    stock(org, item, shop, 10, 100)
    sale(client_for(owner, org), shop, [(item, 1)])
    with tenant_context(org.id):
        assert StockMovement.objects.update(quantity=999) == 0
        assert StockMovement.objects.all().delete()[0] == 0
        assert StockMovement.objects.count() == 2


# ------------------------------------------------------------------ roles and branches
def test_cashier_sells_only_at_their_branch_and_never_sees_costs(new_org, add_member, client_for):
    org, owner = new_org()
    north, south = branch(org, "North"), branch(org, "South")
    item = product(org)
    stock(org, item, north, 5, 100)
    stock(org, item, south, 5, 100)
    cashier, _ = add_member(org, "c@example.com", "cashier", branch=north)
    client = client_for(cashier, org)
    ok = sale(client, north, [(item, 1)], payments=[("cash", 2000)])
    assert ok.status_code == 201 and "cost_total" not in ok.json()
    blocked = sale(client, south, [(item, 1)])
    assert blocked.status_code == 403 and blocked.json()["code"] == "branch_not_permitted"
    south_sale = sale(client_for(owner, org), south, [(item, 1)]).json()
    assert client.get(f"/api/v1/invoices/{south_sale['id']}/").status_code == 404
    assert [i["id"] for i in client.get("/api/v1/invoices/").json()["results"]] == [ok.json()["id"]]
    refund = client.post(
        f"/api/v1/invoices/{ok.json()['id']}/refund/", {"reason": "x"}, format="json"
    )
    assert refund.status_code == 403  # cashiers cannot refund


def test_billing_requires_the_module_in_the_plan(plans_on, new_org, client_for):
    org, owner = new_org()
    with tenant_context(org.id):
        from apps.subscriptions.models import Plan

        Plan.objects.get(code="starter").entitlements.filter(module_id="billing").delete()
    response = client_for(owner, org).get("/api/v1/invoices/")
    assert response.status_code == 403 and response.json()["code"] == "module_not_enabled"


def test_invoice_numbers_are_sequential_per_organisation(new_org, client_for):
    org_a, owner_a = new_org("A", "a@example.com")
    org_b, owner_b = new_org("B", "b@example.com")
    numbers: list[str] = []
    for org, owner in ((org_a, owner_a), (org_a, owner_a), (org_b, owner_b)):
        shop = branch(org, f"S{len(numbers)}")
        item = product(org, f"P{len(numbers)}")
        stock(org, item, shop, 5, 1)
        numbers.append(sale(client_for(owner, org), shop, [(item, 1)]).json()["number"])
    year = numbers[0].split("-")[1]
    assert numbers == [f"INV-{year}-000001", f"INV-{year}-000002", f"INV-{year}-000001"]
    assert Organisation.objects.count() == 2
