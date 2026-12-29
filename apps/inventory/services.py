"""Catalogue, suppliers, purchase orders and stock reporting. Stock rules are in stock.py."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Count, DecimalField, F, Q, QuerySet, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.audit.public import record
from apps.identity.public import User
from apps.localisation.public import tax_rate
from apps.organisations.public import Branch, Organisation, local_date, next_number
from common.exceptions import BusinessRuleViolation, ConflictError
from common.tenancy.models import assign_tenant

from . import stock
from .models import (
    Category,
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    StockBatch,
    StockMovement,
    Supplier,
)

QTY_FIELD: DecimalField[Decimal, Decimal] = DecimalField(max_digits=14, decimal_places=3)
PRODUCT_FIELDS = (
    "name",
    "kind",
    "sku",
    "barcode",
    "category",
    "unit",
    "sale_price",
    "tax_code",
    "track_stock",
    "track_expiry",
    "reorder_level",
    "attributes",
    "is_active",
)


# ------------------------------------------------------------------ catalogue
def products(
    *, search: str = "", include_inactive: bool = False, branch: Branch | None = None
) -> QuerySet[Product]:
    """Products with ``stock_on_hand`` (all branches, or one branch)."""
    batch_filter = Q(batches__quantity_remaining__gt=0)
    if branch is not None:
        batch_filter &= Q(batches__branch=branch)
    items = Product.objects.select_related("category").annotate(
        stock_on_hand=Coalesce(
            Sum("batches__quantity_remaining", filter=batch_filter),
            Value(Decimal(0)),
            output_field=QTY_FIELD,
        )
    )
    if not include_inactive:
        items = items.filter(is_active=True)
    if search.strip():
        q = search.strip()
        items = items.filter(Q(name__icontains=q) | Q(sku__iexact=q) | Q(barcode=q))
    return items.order_by("name")


def get_product(product_id: UUID | str) -> Product | None:
    return Product.objects.filter(pk=product_id).first()


@transaction.atomic
def save_product(
    *, organisation: Organisation, instance: Product | None, data: dict[str, Any], actor_id: UUID
) -> Product:
    product = instance or Product(currency=organisation.base_currency)
    changed = [f for f in PRODUCT_FIELDS if f in data and getattr(product, f) != data[f]]
    for field in changed:
        setattr(product, field, data[field])
    if product.kind == Product.Kind.SERVICE:
        product.track_stock = product.track_expiry = False
    if "tax_code" in changed or instance is None:
        today = local_date(organisation)
        if tax_rate(organisation.country_code, product.tax_code, on=today) is None:
            raise BusinessRuleViolation(
                _("Unknown tax code for %(country)s.") % {"country": organisation.country_code},
                code="unknown_tax_code",
                field="tax_code",
            )
    if (
        instance is not None
        and "track_stock" in changed
        and not product.track_stock
        and stock.on_hand(product) > 0
    ):
        raise ConflictError(
            _("Remove the remaining stock before turning off stock tracking."),
            code="stock_remaining",
        )
    assign_tenant(product)
    product.full_clean()
    product.save()
    record(
        "product.created" if instance is None else "product.updated",
        organisation_id=product.organisation_id,
        actor_id=actor_id,
        resource_type="product",
        resource_id=product.id,
        metadata={"fields": changed},
    )
    return product


def categories() -> QuerySet[Category]:
    return Category.objects.order_by("name")


@transaction.atomic
def save_category(*, instance: Category | None, data: dict[str, Any]) -> Category:
    category = instance or Category()
    for field in ("name", "parent"):
        if field in data:
            setattr(category, field, data[field])
    ancestor = category.parent
    while ancestor is not None:
        if ancestor.pk == category.pk:
            raise BusinessRuleViolation(
                _("A category cannot be inside itself."), code="category_cycle", field="parent"
            )
        ancestor = ancestor.parent
    assign_tenant(category)
    category.full_clean()
    category.save()
    return category


# ------------------------------------------------------------------ suppliers
def suppliers(*, include_inactive: bool = False) -> QuerySet[Supplier]:
    items = Supplier.objects.order_by("name")
    return items if include_inactive else items.filter(is_active=True)


@transaction.atomic
def save_supplier(*, instance: Supplier | None, data: dict[str, Any]) -> Supplier:
    supplier = instance or Supplier()
    for field in ("name", "phone", "email", "tax_number", "address", "is_active"):
        if field in data:
            setattr(supplier, field, data[field])
    assign_tenant(supplier)
    supplier.full_clean()
    supplier.save()
    return supplier


# ------------------------------------------------------------------ purchase orders
def purchase_orders() -> QuerySet[PurchaseOrder]:
    return (
        PurchaseOrder.objects.select_related("supplier", "branch")
        .prefetch_related("lines__product")
        .order_by("-created_at")
    )


@transaction.atomic
def create_purchase_order(
    *,
    organisation: Organisation,
    supplier: Supplier,
    branch: Branch,
    lines: list[dict[str, Any]],
    user: User,
    expected_date: date | None = None,
    notes: str = "",
) -> PurchaseOrder:
    if not lines:
        raise BusinessRuleViolation(_("Add at least one line."), code="no_lines", field="lines")
    order = PurchaseOrder.objects.create(
        supplier=supplier,
        branch=branch,
        currency=organisation.base_currency,
        expected_date=expected_date,
        notes=notes,
        created_by=user,
    )
    for line in lines:
        product: Product = line["product"]
        if not product.track_stock:
            raise BusinessRuleViolation(
                _("%(name)s does not track stock.") % {"name": product.name},
                code="stock_not_tracked",
                field="lines",
            )
        PurchaseOrderLine.objects.create(
            order=order,
            product=product,
            quantity_ordered=line["quantity"],
            unit_cost=line["unit_cost"],
        )
    record(
        "purchase_order.created",
        organisation_id=order.organisation_id,
        actor_id=user.id,
        resource_type="purchase_order",
        resource_id=order.id,
    )
    return order


@transaction.atomic
def mark_ordered(order: PurchaseOrder, *, user: User) -> PurchaseOrder:
    order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
    if order.status != PurchaseOrder.Status.DRAFT:
        raise ConflictError(_("Only draft orders can be sent."), code="not_draft")
    order.status = PurchaseOrder.Status.ORDERED
    order.ordered_at = timezone.now()
    order.number = next_number("purchase_order", prefix="PO", period=f"{order.ordered_at:%Y}")
    order.save(update_fields=["status", "ordered_at", "number", "updated_at"])
    record(
        "purchase_order.ordered",
        organisation_id=order.organisation_id,
        actor_id=user.id,
        resource_type="purchase_order",
        resource_id=order.id,
    )
    return order


@transaction.atomic
def receive_purchase_order(
    order: PurchaseOrder, *, receipts: list[dict[str, Any]], user: User
) -> PurchaseOrder:
    """``receipts``: [{line, quantity, batch_number?, expiry_date?}] — partial receipts allowed."""
    order = (
        PurchaseOrder.objects.select_for_update(of=("self",))
        .select_related("branch", "supplier")
        .get(pk=order.pk)
    )
    if order.status not in (PurchaseOrder.Status.ORDERED, PurchaseOrder.Status.PARTIALLY_RECEIVED):
        raise ConflictError(_("Only sent orders can be received."), code="not_ordered")
    for receipt in receipts:
        line = (
            PurchaseOrderLine.objects.select_for_update(of=("self",))
            .select_related("product")
            .get(pk=receipt["line"].pk, order=order)
        )
        quantity: Decimal = receipt["quantity"]
        if quantity <= 0 or line.quantity_received + quantity > line.quantity_ordered:
            raise BusinessRuleViolation(
                _("You cannot receive more than was ordered."),
                code="over_receipt",
                field="receipts",
            )
        stock.receive(
            product=line.product,
            branch=order.branch,
            quantity=quantity,
            unit_cost=line.unit_cost,
            user=user,
            batch_number=receipt.get("batch_number", ""),
            expiry_date=receipt.get("expiry_date"),
            supplier=order.supplier,
            reference=("purchase_order", str(order.id)),
        )
        line.quantity_received += quantity
        line.save(update_fields=["quantity_received", "updated_at"])
    complete = all(line.quantity_received == line.quantity_ordered for line in order.lines.all())
    order.status = (
        PurchaseOrder.Status.RECEIVED if complete else PurchaseOrder.Status.PARTIALLY_RECEIVED
    )
    order.save(update_fields=["status", "updated_at"])
    record(
        "purchase_order.received",
        organisation_id=order.organisation_id,
        actor_id=user.id,
        resource_type="purchase_order",
        resource_id=order.id,
        metadata={"complete": complete},
    )
    return order


@transaction.atomic
def cancel_purchase_order(order: PurchaseOrder, *, user: User) -> PurchaseOrder:
    order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
    if order.status not in (PurchaseOrder.Status.DRAFT, PurchaseOrder.Status.ORDERED):
        raise ConflictError(
            _("Orders that have started arriving cannot be cancelled."), code="not_cancellable"
        )
    order.status = PurchaseOrder.Status.CANCELLED
    order.save(update_fields=["status", "updated_at"])
    return order


# ------------------------------------------------------------------ stock views
def batches(*, branch_ids: set[UUID] | None = None) -> QuerySet[StockBatch]:
    items = StockBatch.objects.select_related("product", "branch").filter(quantity_remaining__gt=0)
    return items.filter(branch_id__in=branch_ids) if branch_ids is not None else items


def movements(*, branch_ids: set[UUID] | None = None) -> QuerySet[StockMovement]:
    items = StockMovement.objects.select_related("product", "branch").order_by("-created_at")
    return items.filter(branch_id__in=branch_ids) if branch_ids is not None else items


@dataclass(frozen=True)
class StockAlerts:
    low_stock: list[dict[str, Any]]
    expiring: list[dict[str, Any]]
    expired: list[dict[str, Any]]

    @property
    def total(self) -> int:
        return len(self.low_stock) + len(self.expiring) + len(self.expired)


def alerts(
    *, branch: Branch | None = None, days: int = 90, today: date | None = None
) -> StockAlerts:
    today = today or timezone.now().date()
    low = [
        {
            "product_id": p.id,
            "name": p.name,
            "on_hand": p.stock_on_hand,  # type: ignore[attr-defined]  # annotated in products()
            "reorder_level": p.reorder_level,
        }
        for p in products(branch=branch).filter(  # type: ignore[misc]  # annotation
            track_stock=True, stock_on_hand__lte=F("reorder_level")
        )
    ]
    live = batches().filter(expiry_date__isnull=False)
    if branch is not None:
        live = live.filter(branch=branch)

    def row(b: StockBatch) -> dict[str, Any]:
        return {
            "batch_id": b.id,
            "product_id": b.product_id,
            "name": b.product.name,
            "branch_id": b.branch_id,
            "batch_number": b.batch_number,
            "expiry_date": b.expiry_date,
            "quantity": b.quantity_remaining,
        }

    expired = [row(b) for b in live.filter(expiry_date__lt=today).order_by("expiry_date")]
    expiring = [
        row(b)
        for b in live.filter(
            expiry_date__gte=today, expiry_date__lte=today + timedelta(days=days)
        ).order_by("expiry_date")
    ]
    return StockAlerts(low_stock=low, expiring=expiring, expired=expired)


def summary(
    *, branch_ids: set[UUID] | None, today: date, expiring_days: int = 30, preview: int = 5
) -> dict[str, Any]:
    """Counts for the dashboard, and the few products that need restocking first.
    ``branch_ids`` None means every branch."""
    in_reach = Q() if branch_ids is None else Q(batches__branch_id__in=branch_ids)
    low = (
        Product.objects.filter(is_active=True, track_stock=True)
        .annotate(
            on_hand=Coalesce(
                Sum("batches__quantity_remaining", filter=in_reach),
                Value(Decimal(0)),
                output_field=QTY_FIELD,
            )
        )
        .filter(on_hand__lte=F("reorder_level"))
    )
    counts = low.aggregate(total=Count("id"), out=Count("id", filter=Q(on_hand__lte=0)))
    dated = batches(branch_ids=branch_ids).aggregate(
        expired=Count("id", filter=Q(expiry_date__lt=today)),
        expiring=Count(
            "id",
            filter=Q(expiry_date__range=(today, today + timedelta(days=expiring_days))),
        ),
    )
    return {
        "low": counts["total"] - counts["out"],
        "out": counts["out"],
        **dated,
        "restock": list(
            low.order_by("on_hand", "name").values("id", "sku", "name", "on_hand", "reorder_level")[
                :preview
            ]
        ),
    }


def valuation(*, branch: Branch | None = None) -> dict[str, Any]:
    """Stock value at cost (sensitive: needs inventory.cost.view)."""
    items = batches()
    if branch is not None:
        items = items.filter(branch=branch)
    total = items.aggregate(
        value=Coalesce(
            Sum(
                F("quantity_remaining") * F("unit_cost"),
                output_field=DecimalField(max_digits=24, decimal_places=4),
            ),
            Value(Decimal(0)),
        )
    )["value"]
    return {"value_at_cost": total.quantize(Decimal("0.0001"))}
