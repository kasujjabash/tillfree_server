from decimal import Decimal

import pytest

from apps.inventory.models import StockBatch
from apps.inventory.tasks import stock_alerts_for
from apps.notifications.models import Notification
from common.tenancy.context import tenant_context
from tests.commerce import branch, product, stock

pytestmark = pytest.mark.django_db


def _on_hand(org, prod, at=None):
    with tenant_context(org.id):
        items = StockBatch.objects.filter(product=prod)
        if at is not None:
            items = items.filter(branch=at)
        return sum((b.quantity_remaining for b in items), Decimal(0))


def test_product_rules(new_org, client_for):
    org, owner = new_org()
    client = client_for(owner, org)
    ok = client.post(
        "/api/v1/products/",
        {"name": "Sugar", "unit": "kg", "sale_price": "4500", "sku": "SUG-1"},
        format="json",
    )
    assert ok.status_code == 201 and ok.json()["currency"] == "UGX"
    dup = client.post(
        "/api/v1/products/", {"name": "Sugar 2", "sale_price": "1", "sku": "SUG-1"}, format="json"
    )
    assert dup.status_code == 400
    bad_tax = client.post(
        "/api/v1/products/", {"name": "X", "sale_price": "1", "tax_code": "MADE_UP"}, format="json"
    )
    assert bad_tax.status_code == 400 and bad_tax.json()["errors"][0]["code"] == "unknown_tax_code"
    service = client.post(
        "/api/v1/products/",
        {"name": "Delivery", "kind": "service", "sale_price": "5000", "track_stock": True},
        format="json",
    )
    assert service.json()["track_stock"] is False  # services never track stock


def test_receive_writeoff_count_and_transfer(new_org, client_for):
    org, owner = new_org()
    north, south = branch(org, "North"), branch(org, "South")
    flour = product(org, "Flour")
    client = client_for(owner, org)
    received = client.post(
        "/api/v1/stock/receive/",
        {
            "product": str(flour.id),
            "branch": str(north.id),
            "quantity": "20.5",
            "unit_cost": "3000",
            "batch_number": "F1",
        },
        format="json",
    )
    assert received.status_code == 201
    batch_id = received.json()["id"]
    loss = client.post(
        "/api/v1/stock/write-off/",
        {"batch": batch_id, "quantity": "0.5", "kind": "write_off_damaged", "reason": "rats"},
        format="json",
    )
    assert loss.status_code == 201
    counted = client.post(
        "/api/v1/stock/count/",
        {"product": str(flour.id), "branch": str(north.id), "counted": "18"},
        format="json",
    ).json()
    assert counted == {"adjustment": "-2.000", "on_hand": "18.000"}
    moved = client.post(
        "/api/v1/stock/transfer/",
        {
            "product": str(flour.id),
            "from_branch": str(north.id),
            "to_branch": str(south.id),
            "quantity": "5",
        },
        format="json",
    )
    assert moved.status_code == 200
    assert (_on_hand(org, flour, north), _on_hand(org, flour, south)) == (Decimal(13), Decimal(5))
    with tenant_context(org.id):
        assert StockBatch.objects.get(branch=south).unit_cost == Decimal(3000)  # cost carried over
    too_much = client.post(
        "/api/v1/stock/write-off/",
        {"batch": batch_id, "quantity": "99", "kind": "write_off_expired", "reason": "x"},
        format="json",
    )
    assert too_much.status_code == 409


def test_expiry_tracked_products_need_expiry_dates(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    drug = product(org, "Amoxyl", track_expiry=True)
    response = client_for(owner, org).post(
        "/api/v1/stock/receive/",
        {"product": str(drug.id), "branch": str(shop.id), "quantity": "10", "unit_cost": "100"},
        format="json",
    )
    assert response.status_code == 400 and response.json()["errors"][0]["code"] == "expiry_required"


def test_purchase_order_lifecycle(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    rice = product(org, "Rice")
    client = client_for(owner, org)
    supplier = client.post(
        "/api/v1/suppliers/", {"name": "Kampala Wholesalers"}, format="json"
    ).json()
    order = client.post(
        "/api/v1/purchase-orders/",
        {
            "supplier": supplier["id"],
            "branch": str(shop.id),
            "lines": [{"product": str(rice.id), "quantity_ordered": "100", "unit_cost": "2500"}],
        },
        format="json",
    ).json()
    assert order["status"] == "draft"
    sent = client.post(f"/api/v1/purchase-orders/{order['id']}/order/").json()
    assert sent["number"].startswith("PO-") and sent["status"] == "ordered"
    line = sent["lines"][0]["id"]
    part = client.post(
        f"/api/v1/purchase-orders/{order['id']}/receive/",
        {"receipts": [{"line": line, "quantity": "60"}]},
        format="json",
    ).json()
    assert part["status"] == "partially_received"
    over = client.post(
        f"/api/v1/purchase-orders/{order['id']}/receive/",
        {"receipts": [{"line": line, "quantity": "41"}]},
        format="json",
    )
    assert over.status_code == 400 and over.json()["errors"][0]["code"] == "over_receipt"
    done = client.post(
        f"/api/v1/purchase-orders/{order['id']}/receive/",
        {"receipts": [{"line": line, "quantity": "40"}]},
        format="json",
    ).json()
    assert done["status"] == "received" and _on_hand(org, rice) == Decimal(100)


def test_costs_are_hidden_without_cost_permission(new_org, add_member, client_for):
    org, owner = new_org()
    shop = branch(org)
    item = product(org)
    stock(org, item, shop, 5, 1234)
    keeper, _ = add_member(org, "k@example.com", "storekeeper")
    batches = client_for(keeper, org).get("/api/v1/stock/batches/").json()["results"]
    assert batches and "unit_cost" not in batches[0]
    assert "unit_cost" in client_for(owner, org).get("/api/v1/stock/batches/").json()["results"][0]
    assert client_for(keeper, org).get("/api/v1/stock/valuation/").status_code == 403
    assert (
        client_for(owner, org).get("/api/v1/stock/valuation/").json()["value_at_cost"]
        == "6170.0000"
    )


def test_branch_scoped_storekeeper_cannot_touch_other_branches(new_org, add_member, client_for):
    org, _owner = new_org()
    north, south = branch(org, "North"), branch(org, "South")
    item = product(org)
    keeper, _ = add_member(org, "k@example.com", "storekeeper", branch=north)
    client = client_for(keeper, org)
    body = {"product": str(item.id), "quantity": "1", "unit_cost": "1"}
    assert (
        client.post(
            "/api/v1/stock/receive/", {**body, "branch": str(north.id)}, format="json"
        ).status_code
        == 201
    )
    denied = client.post("/api/v1/stock/receive/", {**body, "branch": str(south.id)}, format="json")
    assert denied.status_code == 403 and denied.json()["code"] == "branch_not_permitted"


def test_alerts_and_daily_notification(new_org, client_for):
    org, owner = new_org()
    shop = branch(org)
    low = product(org, "Low", reorder_level=Decimal(10))
    stock(org, low, shop, 3, 1)
    expiring = product(org, "Expiring", track_expiry=True)
    stock(org, expiring, shop, 50, 1, days=20)
    stock(org, expiring, shop, 5, 1, days=-3)
    body = client_for(owner, org).get("/api/v1/stock/alerts/").json()
    assert [p["name"] for p in body["low_stock"]] == ["Low"]
    assert len(body["expiring"]) == 1 and len(body["expired"]) == 1

    assert stock_alerts_for.run(organisation_id=str(org.id)) == 3
    stock_alerts_for.run(organisation_id=str(org.id))  # same day: deduplicated
    with tenant_context(org.id):
        notes = list(Notification.objects.filter(category="inventory.stock_alert"))
    assert len(notes) == 1 and notes[0].recipient_id == owner.id
