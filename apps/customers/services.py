from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Q, QuerySet

from apps.audit.public import record
from apps.identity.public import User
from common.tenancy.models import assign_tenant

from .models import Customer

EDITABLE = (
    "kind",
    "name",
    "phone",
    "email",
    "tax_number",
    "address_line1",
    "locality",
    "region",
    "country_code",
    "notes",
    "is_active",
)


def search(query: str = "", *, include_inactive: bool = False) -> QuerySet[Customer]:
    customers = Customer.objects.order_by("name")
    if not include_inactive:
        customers = customers.filter(is_active=True)
    query = query.strip()
    if query:
        customers = customers.filter(
            Q(name__icontains=query) | Q(phone__contains=query) | Q(email__icontains=query)
        )
    return customers


def get_customer(customer_id: UUID | str) -> Customer | None:
    return Customer.objects.filter(pk=customer_id).first()


@transaction.atomic
def save_customer(*, instance: Customer | None, data: dict[str, Any], actor: User) -> Customer:
    customer = instance or Customer(created_by=actor)
    changed = [f for f in EDITABLE if f in data and getattr(customer, f) != data[f]]
    for field in changed:
        setattr(customer, field, data[field])
    assign_tenant(customer)
    customer.full_clean(exclude=["created_by"])
    customer.save()
    record(
        "customer.created" if instance is None else "customer.updated",
        organisation_id=customer.organisation_id,
        actor_id=actor.id,
        resource_type="customer",
        resource_id=customer.id,
        metadata={"fields": changed},  # field names only: customer data is personal data
    )
    return customer
