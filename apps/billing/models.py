"""Invoices, payments and refunds for the organisation's own customers.

Amounts are in the organisation's base currency and stored with the invoice (never
converted). Each line keeps a snapshot of its tax rate and the exact cost of the stock
sold, so historical invoices and profit never change when prices or rates do.
"""

from decimal import Decimal
from typing import ClassVar

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from common.money import money_amount_field, quantity_field
from common.tenancy.models import TenantModel


class BillingSettings(TenantModel):
    vat_registered = models.BooleanField(
        default=False,
        help_text=_("Charge VAT on invoices (only if registered with the tax authority)."),
    )
    tax_number = models.CharField(max_length=50, blank=True)
    prices_include_tax = models.BooleanField(
        default=True, help_text=_("Shelf prices already include VAT.")
    )
    invoice_prefix = models.CharField(max_length=6, default="INV")
    receipt_footer = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = "billing_settings"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["organisation"], name="billing_settings_one_per_org"),
            models.CheckConstraint(
                condition=models.Q(invoice_prefix__regex=r"^[A-Z]{2,6}$"),
                name="billing_prefix_format",
            ),
        ]

    def __str__(self) -> str:
        return f"Billing settings for {self.organisation_id}"


class Invoice(TenantModel):
    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        ISSUED = "issued", _("Issued")
        PARTIALLY_PAID = "partially_paid", _("Partially paid")
        PAID = "paid", _("Paid")
        VOID = "void", _("Void")
        REFUNDED = "refunded", _("Refunded")

    number = models.CharField(max_length=30, blank=True)
    client_reference = models.UUIDField(
        null=True,
        blank=True,
        help_text=_("Client-generated id: retries and offline sync never duplicate a sale."),
    )
    branch = models.ForeignKey("organisations.Branch", on_delete=models.PROTECT, related_name="+")
    customer = models.ForeignKey(
        "customers.Customer", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    currency = models.CharField(max_length=3)
    prices_include_tax = models.BooleanField(default=True)
    subtotal = money_amount_field(default=0)
    discount_total = money_amount_field(default=0)
    tax_total = money_amount_field(default=0)
    total = money_amount_field(default=0)
    amount_paid = money_amount_field(default=0)
    cost_total = money_amount_field(default=0, help_text=_("Cost of goods sold (sensitive)."))
    issued_at = models.DateTimeField(null=True, blank=True)
    business_date = models.DateField(
        null=True, blank=True, help_text=_("Date in the branch's timezone.")
    )
    due_date = models.DateField(null=True, blank=True)
    notes = models.CharField(max_length=500, blank=True)
    void_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        db_table = "billing_invoice"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "number"],
                condition=~models.Q(number=""),
                name="billing_invoice_number_unique",
            ),
            models.UniqueConstraint(
                fields=["organisation", "client_reference"],
                condition=models.Q(client_reference__isnull=False),
                name="billing_invoice_client_ref_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(total__gte=0) & models.Q(amount_paid__gte=0),
                name="billing_invoice_amounts",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["organisation", "branch", "business_date"], name="billing_invoice_day_idx"
            ),
            models.Index(fields=["organisation", "status"], name="billing_invoice_status_idx"),
            models.Index(fields=["organisation", "customer"], name="billing_invoice_customer_idx"),
        ]

    def __str__(self) -> str:
        return self.number or f"Draft {self.id}"

    @property
    def balance(self) -> Decimal:
        return self.total - self.amount_paid


class InvoiceLine(TenantModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(
        "inventory.Product", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    description = models.CharField(max_length=200)
    quantity = quantity_field()
    unit_price = money_amount_field()
    discount = money_amount_field(default=0)
    tax_code = models.CharField(max_length=30, blank=True)
    tax_rate = models.DecimalField(max_digits=7, decimal_places=4, default=0)
    line_subtotal = money_amount_field(default=0)
    line_tax = money_amount_field(default=0)
    line_total = money_amount_field(default=0)
    cost_total = money_amount_field(default=0)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "billing_invoiceline"
        ordering: ClassVar[list[str]] = ["position"]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="billing_line_quantity_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0) & models.Q(discount__gte=0),
                name="billing_line_amounts",
            ),
        ]

    def __str__(self) -> str:
        return self.description


class Payment(TenantModel):
    class Method(models.TextChoices):
        CASH = "cash", _("Cash")
        MOBILE_MONEY = "mobile_money", _("Mobile money")
        CARD = "card", _("Card")
        BANK_TRANSFER = "bank_transfer", _("Bank transfer")

    class Status(models.TextChoices):
        PENDING = "pending", _("Waiting for the customer")
        COMPLETED = "completed", _("Completed")
        FAILED = "failed", _("Failed")

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    method = models.CharField(max_length=16, choices=Method.choices)
    provider = models.CharField(max_length=30, default="manual")
    amount = money_amount_field()
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    reference = models.CharField(
        max_length=100, blank=True, help_text=_("Receipt, transaction or provider id.")
    )
    provider_reference = models.UUIDField(null=True, blank=True)
    payer_phone = models.CharField(max_length=16, blank=True)
    idempotency_key = models.CharField(max_length=64, blank=True)
    failure_reason = models.CharField(max_length=100, blank=True)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "billing_payment"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name="billing_payment_positive"
            ),
            models.UniqueConstraint(
                fields=["organisation", "idempotency_key"],
                condition=~models.Q(idempotency_key=""),
                name="billing_payment_idempotency",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "status"], name="billing_payment_status_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.method} {self.amount} {self.currency}"


class Refund(TenantModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="refunds")
    amount = money_amount_field()
    currency = models.CharField(max_length=3)
    reason = models.CharField(max_length=300)
    restocked = models.BooleanField(default=True)
    business_date = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        db_table = "billing_refund"

    def __str__(self) -> str:
        return f"Refund {self.amount} {self.currency}"


class PaymentProviderAccount(TenantModel):
    """The organisation's own merchant account with a payment provider. Credentials are
    encrypted at rest and never returned by the API."""

    class Provider(models.TextChoices):
        MTN_MOMO = "mtn_momo", _("MTN Mobile Money")

    class Environment(models.TextChoices):
        SANDBOX = "sandbox", _("Sandbox (testing)")
        PRODUCTION = "production", _("Production")

    provider = models.CharField(max_length=30, choices=Provider.choices)
    environment = models.CharField(
        max_length=12, choices=Environment.choices, default=Environment.SANDBOX
    )
    encrypted_credentials = models.TextField()
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "billing_provideraccount"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "provider"], name="billing_provider_unique"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider} ({self.environment})"
