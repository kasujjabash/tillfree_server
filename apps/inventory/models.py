"""Products, stock batches, the stock ledger, suppliers and purchase orders.

Stock on hand = sum of ``quantity_remaining`` over a product's batches in a branch. Every
change is a ``StockMovement`` in an append-only ledger (database policies forbid updates
and deletes). Sales take stock first-expiry-first-out (FEFO) and record the exact cost of
what was sold.

Quantities are decimals (kilograms, litres, metres...) with three decimal places.
"""

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from common.money import money_amount_field, quantity_field
from common.tenancy.models import TenantModel


class Category(TenantModel):
    name = models.CharField(max_length=100)
    parent = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="children"
    )

    class Meta:
        db_table = "inventory_category"
        verbose_name_plural = "categories"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "parent", "name"],
                nulls_distinct=False,
                name="inventory_category_unique",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Product(TenantModel):
    class Kind(models.TextChoices):
        GOODS = "goods", _("Goods")
        SERVICE = "service", _("Service")

    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.GOODS)
    sku = models.CharField(max_length=50, blank=True)
    barcode = models.CharField(max_length=50, blank=True)
    category = models.ForeignKey(
        Category, on_delete=models.SET_NULL, null=True, blank=True, related_name="products"
    )
    unit = models.CharField(max_length=20, default="piece", help_text=_("piece, kg, litre, box..."))
    sale_price = money_amount_field(help_text=_("In the organisation's base currency."))
    currency = models.CharField(max_length=3)
    tax_code = models.CharField(max_length=30, default="VAT_STANDARD")
    track_stock = models.BooleanField(default=True)
    track_expiry = models.BooleanField(default=False)
    reorder_level = quantity_field(default=0)
    attributes = models.JSONField(default=dict, blank=True, help_text=_("Module-specific details."))
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "inventory_product"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "sku"],
                condition=~models.Q(sku=""),
                name="inventory_sku_unique",
            ),
            models.UniqueConstraint(
                fields=["organisation", "barcode"],
                condition=~models.Q(barcode=""),
                name="inventory_barcode_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(sale_price__gte=0), name="inventory_price_non_negative"
            ),
            models.CheckConstraint(
                condition=~models.Q(kind="service", track_stock=True),
                name="inventory_services_untracked",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "name"], name="inventory_product_name_idx"),
        ]

    def __str__(self) -> str:
        return self.name


class Supplier(TenantModel):
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=16, blank=True)
    email = models.EmailField(blank=True)
    tax_number = models.CharField(max_length=50, blank=True)
    address = models.CharField(max_length=300, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "inventory_supplier"

    def __str__(self) -> str:
        return self.name


class StockBatch(TenantModel):
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="batches")
    branch = models.ForeignKey("organisations.Branch", on_delete=models.PROTECT, related_name="+")
    supplier = models.ForeignKey(
        Supplier, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    batch_number = models.CharField(max_length=50, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    unit_cost = money_amount_field()
    quantity_received = quantity_field()
    quantity_remaining = quantity_field()
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "inventory_stockbatch"
        verbose_name_plural = "stock batches"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(quantity_remaining__gte=0), name="inventory_batch_not_negative"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity_remaining__lte=models.F("quantity_received")),
                name="inventory_batch_within_received",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost__gte=0), name="inventory_batch_cost_non_negative"
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["organisation", "product", "branch", "expiry_date"],
                name="inventory_batch_fefo_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.product_id} {self.batch_number} ({self.quantity_remaining})"


class StockMovement(TenantModel):
    """Append-only ledger (row-level policies allow only SELECT and INSERT)."""

    class Kind(models.TextChoices):
        RECEIVED = "received", _("Received")
        SALE = "sale", _("Sale")
        SALE_RETURN = "sale_return", _("Returned by customer")
        WRITE_OFF_EXPIRED = "write_off_expired", _("Expired")
        WRITE_OFF_DAMAGED = "write_off_damaged", _("Damaged")
        COUNT_ADJUSTMENT = "count_adjustment", _("Stock count adjustment")
        TRANSFER_OUT = "transfer_out", _("Transferred out")
        TRANSFER_IN = "transfer_in", _("Transferred in")

    LOSS_KINDS: ClassVar[frozenset[str]] = frozenset({"write_off_expired", "write_off_damaged"})

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="movements")
    branch = models.ForeignKey("organisations.Branch", on_delete=models.PROTECT, related_name="+")
    batch = models.ForeignKey(StockBatch, on_delete=models.PROTECT, related_name="movements")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    quantity = quantity_field(help_text=_("Positive adds stock, negative removes it."))
    unit_cost = money_amount_field()
    reference_type = models.CharField(max_length=30, blank=True)
    reference_id = models.CharField(max_length=64, blank=True)
    reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        db_table = "inventory_stockmovement"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["organisation", "product", "created_at"], name="inventory_move_product_idx"
            ),
            models.Index(
                fields=["organisation", "reference_type", "reference_id"],
                name="inventory_move_ref_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.quantity}"


class PurchaseOrder(TenantModel):
    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        ORDERED = "ordered", _("Ordered")
        PARTIALLY_RECEIVED = "partially_received", _("Partially received")
        RECEIVED = "received", _("Received")
        CANCELLED = "cancelled", _("Cancelled")

    number = models.CharField(max_length=30, blank=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchase_orders")
    branch = models.ForeignKey("organisations.Branch", on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    currency = models.CharField(max_length=3)
    expected_date = models.DateField(null=True, blank=True)
    notes = models.CharField(max_length=500, blank=True)
    ordered_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        db_table = "inventory_purchaseorder"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "number"],
                condition=~models.Q(number=""),
                name="inventory_po_number_unique",
            ),
        ]

    def __str__(self) -> str:
        return self.number or str(self.id)


class PurchaseOrderLine(TenantModel):
    order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="+")
    quantity_ordered = quantity_field()
    quantity_received = quantity_field(default=0)
    unit_cost = money_amount_field()

    class Meta:
        db_table = "inventory_purchaseorderline"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(quantity_ordered__gt=0), name="inventory_poline_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity_received__gte=0)
                & models.Q(quantity_received__lte=models.F("quantity_ordered")),
                name="inventory_poline_received_range",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.product_id} x {self.quantity_ordered}"
