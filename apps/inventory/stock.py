"""Stock rules: receiving, FEFO allocation, returns, write-offs, counts and transfers.

All functions run inside the organisation's tenant context and a transaction; batches
are row-locked (``SELECT ... FOR UPDATE``) so two tills can never sell the same unit.
Carried over from the original MVP (commit 69fdfdb) and extended.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import F, QuerySet, Sum
from django.utils.translation import gettext_lazy as _

from apps.identity.public import User
from apps.organisations.public import Branch, local_date
from common.db.ids import uuid7
from common.exceptions import BusinessRuleViolation

from .models import Product, StockBatch, StockMovement, Supplier

ZERO = Decimal(0)


class InsufficientStock(BusinessRuleViolation):
    status_code = 409
    default_code = "insufficient_stock"
    title = _("There is not enough stock.")

    def __init__(self, product: Product, *, requested: Decimal, available: Decimal) -> None:
        super().__init__(
            _("Only %(available)s %(unit)s of %(product)s in stock (%(requested)s requested).")
            % {
                "available": available.normalize(),
                "unit": product.unit,
                "product": product.name,
                "requested": requested.normalize(),
            }
        )
        self.product_id = product.id


@dataclass(frozen=True)
class Allocation:
    batch: StockBatch
    quantity: Decimal

    @property
    def cost(self) -> Decimal:
        return self.quantity * self.batch.unit_cost


def on_hand(product: Product, branch: Branch | None = None) -> Decimal:
    batches = StockBatch.objects.filter(product=product, quantity_remaining__gt=0)
    if branch is not None:
        batches = batches.filter(branch=branch)
    return batches.aggregate(total=Sum("quantity_remaining"))["total"] or ZERO


def _move(
    batch: StockBatch,
    kind: str,
    quantity: Decimal,
    *,
    user: User | None,
    reference: tuple[str, str] = ("", ""),
    reason: str = "",
) -> StockMovement:
    return StockMovement.objects.create(
        product_id=batch.product_id,
        branch_id=batch.branch_id,
        batch=batch,
        kind=kind,
        quantity=quantity,
        unit_cost=batch.unit_cost,
        reference_type=reference[0],
        reference_id=reference[1],
        reason=reason,
        created_by=user,
    )


def _require_tracked(product: Product) -> None:
    if not product.track_stock:
        raise BusinessRuleViolation(
            _("This product does not track stock."), code="stock_not_tracked"
        )


@transaction.atomic
def receive(
    *,
    product: Product,
    branch: Branch,
    quantity: Decimal,
    unit_cost: Decimal,
    user: User | None,
    batch_number: str = "",
    expiry_date: date | None = None,
    supplier: Supplier | None = None,
    reference: tuple[str, str] = ("", ""),
    kind: str = StockMovement.Kind.RECEIVED,
) -> StockBatch:
    _require_tracked(product)
    if quantity <= 0 or unit_cost < 0:
        raise BusinessRuleViolation(
            _("Quantity must be positive and cost not negative."), code="invalid_quantity"
        )
    if product.track_expiry and expiry_date is None:
        raise BusinessRuleViolation(
            _("This product needs an expiry date."), code="expiry_required", field="expiry_date"
        )
    batch = StockBatch.objects.create(
        product=product,
        branch=branch,
        supplier=supplier,
        batch_number=batch_number,
        expiry_date=expiry_date,
        unit_cost=unit_cost,
        quantity_received=quantity,
        quantity_remaining=quantity,
    )
    _move(batch, kind, quantity, user=user, reference=reference)
    return batch


def _fefo_batches(product: Product, branch: Branch, today: date) -> QuerySet[StockBatch]:
    """Sellable batches, first expiry first; expired stock is never sold."""
    return (
        StockBatch.objects.select_for_update()
        .filter(product=product, branch=branch, quantity_remaining__gt=0)
        .exclude(expiry_date__lt=today)
        .order_by(F("expiry_date").asc(nulls_last=True), "received_at")
    )


@transaction.atomic
def take(
    *,
    product: Product,
    branch: Branch,
    quantity: Decimal,
    kind: str,
    user: User | None,
    reference: tuple[str, str] = ("", ""),
    reason: str = "",
) -> list[Allocation]:
    """Remove ``quantity`` FEFO and record the movements. Returns what was taken from
    which batch, at which cost."""
    _require_tracked(product)
    if quantity <= 0:
        raise BusinessRuleViolation(_("Quantity must be positive."), code="invalid_quantity")
    allocations: list[Allocation] = []
    needed = quantity
    for batch in _fefo_batches(product, branch, local_date(branch)):
        portion = min(needed, batch.quantity_remaining)
        batch.quantity_remaining -= portion
        batch.save(update_fields=["quantity_remaining", "updated_at"])
        _move(batch, kind, -portion, user=user, reference=reference, reason=reason)
        allocations.append(Allocation(batch, portion))
        needed -= portion
        if needed == 0:
            return allocations
    raise InsufficientStock(product, requested=quantity, available=quantity - needed)


@transaction.atomic
def put_back(*, reference: tuple[str, str], kind: str, user: User | None, reason: str = "") -> int:
    """Return everything taken under ``reference`` to the batches it came from (e.g. a
    refunded sale). Idempotent per reference: already-returned stock is not returned twice."""
    taken = StockMovement.objects.filter(
        reference_type=reference[0], reference_id=reference[1], quantity__lt=0
    ).select_related("batch")
    already_returned = StockMovement.objects.filter(
        reference_type=reference[0], reference_id=reference[1], kind=kind
    ).exists()
    if already_returned:
        return 0
    count = 0
    for movement in taken:
        batch = StockBatch.objects.select_for_update().get(pk=movement.batch_id)
        batch.quantity_remaining += -movement.quantity
        batch.save(update_fields=["quantity_remaining", "updated_at"])
        _move(batch, kind, -movement.quantity, user=user, reference=reference, reason=reason)
        count += 1
    return count


@transaction.atomic
def write_off(
    *, batch: StockBatch, quantity: Decimal, kind: str, user: User, reason: str
) -> StockMovement:
    if kind not in StockMovement.LOSS_KINDS:
        raise BusinessRuleViolation(_("Unknown write-off kind."), code="invalid_kind", field="kind")
    locked = (
        StockBatch.objects.select_for_update(of=("self",))
        .select_related("product")
        .get(pk=batch.pk)
    )
    if quantity <= 0 or quantity > locked.quantity_remaining:
        raise InsufficientStock(
            locked.product, requested=quantity, available=locked.quantity_remaining
        )
    locked.quantity_remaining -= quantity
    locked.save(update_fields=["quantity_remaining", "updated_at"])
    return _move(locked, kind, -quantity, user=user, reason=reason)


@transaction.atomic
def count(
    *, product: Product, branch: Branch, counted: Decimal, user: User, reason: str = ""
) -> Decimal:
    """Set stock to what was physically counted. Returns the adjustment (+/-)."""
    _require_tracked(product)
    if counted < 0:
        raise BusinessRuleViolation(_("A count cannot be negative."), code="invalid_quantity")
    # Lock every batch of the product in the branch for a consistent picture.
    batches = list(
        StockBatch.objects.select_for_update()
        .filter(product=product, branch=branch, quantity_remaining__gt=0)
        .order_by(F("expiry_date").asc(nulls_last=True), "received_at")
    )
    current = sum((b.quantity_remaining for b in batches), ZERO)
    difference = counted - current
    if difference < 0:
        missing = -difference
        for batch in batches:  # shrinkage: oldest first, including expired batches
            portion = min(missing, batch.quantity_remaining)
            batch.quantity_remaining -= portion
            batch.save(update_fields=["quantity_remaining", "updated_at"])
            _move(batch, StockMovement.Kind.COUNT_ADJUSTMENT, -portion, user=user, reason=reason)
            missing -= portion
            if missing == 0:
                break
    elif difference > 0:
        if product.track_expiry:
            raise BusinessRuleViolation(
                _(
                    "Extra stock of an expiry-tracked product must be received "
                    "with its batch and expiry date."
                ),
                code="receive_with_expiry",
            )
        last_cost = (
            StockBatch.objects.filter(product=product)
            .order_by("-received_at")
            .values_list("unit_cost", flat=True)
            .first()
        )
        receive(
            product=product,
            branch=branch,
            quantity=difference,
            unit_cost=last_cost or ZERO,
            user=user,
            kind=StockMovement.Kind.COUNT_ADJUSTMENT,
            batch_number="COUNT",
        )
    return difference


@transaction.atomic
def transfer(
    *, product: Product, source: Branch, destination: Branch, quantity: Decimal, user: User
) -> list[Allocation]:
    """Move stock between branches, keeping each batch's cost and expiry."""
    if source.pk == destination.pk:
        raise BusinessRuleViolation(_("Choose a different destination branch."), code="same_branch")
    reference = ("transfer", str(uuid7()))  # one id for both sides of the move
    allocations = take(
        product=product,
        branch=source,
        quantity=quantity,
        kind=StockMovement.Kind.TRANSFER_OUT,
        user=user,
        reference=reference,
    )
    for allocation in allocations:
        receive(
            product=product,
            branch=destination,
            quantity=allocation.quantity,
            unit_cost=allocation.batch.unit_cost,
            user=user,
            batch_number=allocation.batch.batch_number,
            expiry_date=allocation.batch.expiry_date,
            supplier=allocation.batch.supplier,
            reference=reference,
            kind=StockMovement.Kind.TRANSFER_IN,
        )
    return allocations
