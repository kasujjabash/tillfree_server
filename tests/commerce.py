"""Shared test helpers for inventory, billing and finance tests."""

from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from apps.inventory.models import Product
from apps.inventory.stock import receive
from apps.organisations.models import Branch
from common.tenancy.context import tenant_context


def branch(org, name="Main", country="UG", tz="Africa/Kampala") -> Branch:
    with tenant_context(org.id):
        return Branch.objects.create(name=name, country_code=country, timezone=tz)


def product(org, name="Panadol", price="2000", **extra) -> Product:
    with tenant_context(org.id):
        return Product.objects.create(
            name=name, sale_price=Decimal(price), currency=org.base_currency, **extra
        )


def stock(org, prod, at, qty, cost, *, days=None, number=""):
    expiry = timezone.now().date() + timedelta(days=days) if days is not None else None
    with tenant_context(org.id):
        return receive(
            product=prod,
            branch=at,
            quantity=Decimal(qty),
            unit_cost=Decimal(cost),
            user=None,
            expiry_date=expiry,
            batch_number=number,
        )


def sale(client, at, items, *, payments=(), reference=None, customer=None):
    body = {
        "branch": str(at.id),
        "lines": [{"product": str(p.id), "quantity": str(q)} for p, q in items],
        "payments": [{"method": m, "amount": str(a)} for m, a in payments],
    }
    if reference:
        body["client_reference"] = str(reference)
    if customer:
        body["customer"] = str(customer.id)
    return client.post("/api/v1/sales/", body, format="json")


def today() -> date:
    return timezone.now().date()
