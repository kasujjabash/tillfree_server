"""Reporting data: daily aggregates kept up to date by billing events, and exports.

Aggregates make sales reports fast without scanning invoices on every request. They are
derived data: ``services.rebuild`` recomputes them from invoices at any time.
"""

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from common.money import money_amount_field
from common.tenancy.models import TenantModel


class DailySales(TenantModel):
    business_date = models.DateField()
    branch = models.ForeignKey("organisations.Branch", on_delete=models.PROTECT, related_name="+")
    currency = models.CharField(max_length=3)
    invoices_count = models.PositiveIntegerField(default=0)
    gross_sales = money_amount_field(
        default=0, help_text=_("Totals of issued invoices, tax included.")
    )
    tax_total = money_amount_field(default=0)
    discount_total = money_amount_field(default=0)
    cost_total = money_amount_field(default=0)
    voids_count = models.PositiveIntegerField(default=0)
    voids_total = money_amount_field(default=0)
    voids_tax = money_amount_field(default=0)
    voids_cost = money_amount_field(default=0)
    refunds_count = models.PositiveIntegerField(default=0)
    refunds_total = money_amount_field(default=0)
    refunds_tax = money_amount_field(default=0)
    refunds_cost = money_amount_field(default=0)

    class Meta:
        db_table = "finance_dailysales"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "business_date", "branch", "currency"],
                name="finance_dailysales_unique",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.business_date} {self.branch_id}"


class DailyPayments(TenantModel):
    business_date = models.DateField()
    branch = models.ForeignKey("organisations.Branch", on_delete=models.PROTECT, related_name="+")
    currency = models.CharField(max_length=3)
    method = models.CharField(max_length=16)
    count = models.PositiveIntegerField(default=0)
    amount = money_amount_field(default=0)

    class Meta:
        db_table = "finance_dailypayments"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "business_date", "branch", "currency", "method"],
                name="finance_dailypayments_unique",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.business_date} {self.method}"


class ReportExport(TenantModel):
    class Kind(models.TextChoices):
        SALES_INVOICES = "sales_invoices", _("Sales invoices")
        STOCK_LEVELS = "stock_levels", _("Stock levels")
        CUSTOMERS = "customers", _("Customers")

    class Status(models.TextChoices):
        PENDING = "pending", _("Being prepared")
        READY = "ready", _("Ready")
        FAILED = "failed", _("Failed")

    kind = models.CharField(max_length=20, choices=Kind.choices)
    params = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    file_id = models.UUIDField(null=True, blank=True)
    row_count = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=100, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        db_table = "finance_reportexport"

    def __str__(self) -> str:
        return f"{self.kind} ({self.status})"
