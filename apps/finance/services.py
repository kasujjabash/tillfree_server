"""Daily aggregates, sales reports and CSV exports. Runs in the tenant context."""

import csv
import io
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import DecimalField, F, Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.billing.public import Invoice, InvoiceLine, Payment, Refund
from apps.customers.public import Customer
from apps.documents.public import store_generated_file
from apps.identity.public import User
from apps.inventory.public import StockBatch
from apps.organisations.public import local_date
from common.exceptions import BusinessRuleViolation

from .models import DailyPayments, DailySales, ReportExport

MAX_RANGE_DAYS = 366
EXPORT_ROW_LIMIT = 100_000
SOLD = (
    Invoice.Status.ISSUED,
    Invoice.Status.PARTIALLY_PAID,
    Invoice.Status.PAID,
    Invoice.Status.REFUNDED,
    Invoice.Status.VOID,
)


def check_range(date_from: date, date_to: date) -> None:
    if date_to < date_from:
        raise BusinessRuleViolation(
            _("The end date is before the start date."), code="invalid_range"
        )
    if (date_to - date_from).days > MAX_RANGE_DAYS:
        raise BusinessRuleViolation(_("Choose a range of at most one year."), code="range_too_long")


# ---------------------------------------- aggregates (event handlers call these)
def _sales_row(invoice: Invoice, on: date) -> DailySales:
    row, _created = DailySales.objects.select_for_update().get_or_create(
        business_date=on, branch_id=invoice.branch_id, currency=invoice.currency
    )
    return row


def add_issued(invoice: Invoice) -> None:
    row = _sales_row(invoice, invoice.business_date)  # type: ignore[arg-type]
    row.invoices_count += 1
    row.gross_sales += invoice.total
    row.tax_total += invoice.tax_total
    row.discount_total += invoice.discount_total
    row.cost_total += invoice.cost_total
    row.save()


def add_void(invoice: Invoice) -> None:
    row = _sales_row(invoice, invoice.business_date)  # type: ignore[arg-type]
    row.voids_count += 1
    row.voids_total += invoice.total
    row.voids_tax += invoice.tax_total
    row.voids_cost += invoice.cost_total
    row.save()


def add_refund(refund: Refund) -> None:
    invoice = refund.invoice
    row = _sales_row(invoice, refund.business_date)
    share = refund.amount / invoice.total if invoice.total else Decimal(1)
    row.refunds_count += 1
    row.refunds_total += refund.amount
    row.refunds_tax += (invoice.tax_total * share).quantize(Decimal("0.0001"))
    row.refunds_cost += invoice.cost_total if refund.restocked else Decimal(0)
    row.save()


def add_payment(payment: Payment) -> None:
    invoice = payment.invoice
    on = local_date(invoice.branch, payment.completed_at)
    row, _created = DailyPayments.objects.select_for_update().get_or_create(
        business_date=on,
        branch_id=invoice.branch_id,
        currency=payment.currency,
        method=payment.method,
    )
    row.count += 1
    row.amount += payment.amount
    row.save()


@transaction.atomic
def rebuild(date_from: date, date_to: date) -> int:
    """Recompute the aggregates for a date range from invoices, payments and refunds."""
    check_range(date_from, date_to)
    DailySales.objects.filter(business_date__range=(date_from, date_to)).delete()
    DailyPayments.objects.filter(business_date__range=(date_from, date_to)).delete()
    issued = Invoice.objects.filter(
        status__in=SOLD, business_date__range=(date_from, date_to)
    ).select_related("branch")
    for invoice in issued:
        add_issued(invoice)
        if invoice.status == Invoice.Status.VOID:
            add_void(invoice)
    for refund in Refund.objects.filter(business_date__range=(date_from, date_to)).select_related(
        "invoice"
    ):
        add_refund(refund)
    count = 0
    # Business dates are local: look a day either side in UTC, then keep exact local matches.
    start = datetime.combine(date_from - timedelta(days=1), time.min, tzinfo=UTC)
    end = datetime.combine(date_to + timedelta(days=2), time.min, tzinfo=UTC)
    completed = Payment.objects.filter(
        status=Payment.Status.COMPLETED, completed_at__range=(start, end)
    )
    for payment in completed.select_related("invoice__branch"):
        if date_from <= local_date(payment.invoice.branch, payment.completed_at) <= date_to:
            add_payment(payment)
            count += 1
    return issued.count() + count


# ------------------------------------------------------------------ reports
_SUMS = {
    "invoices": "invoices_count",
    "gross": "gross_sales",
    "tax": "tax_total",
    "discounts": "discount_total",
    "cost": "cost_total",
    "voids": "voids_total",
    "voids_tax": "voids_tax",
    "voids_cost": "voids_cost",
    "refunds": "refunds_total",
    "refunds_tax": "refunds_tax",
    "refunds_cost": "refunds_cost",
}


def _derive(agg: dict[str, Any], *, include_cost: bool) -> dict[str, Any]:
    zero = Decimal(0)
    value = {key: agg.get(key) or zero for key in _SUMS}
    net_sales = value["gross"] - value["voids"] - value["refunds"]
    net_tax = value["tax"] - value["voids_tax"] - value["refunds_tax"]
    result: dict[str, Any] = {
        "invoices": int(value["invoices"]),
        "gross_sales": value["gross"],
        "voids": value["voids"],
        "refunds": value["refunds"],
        "discounts": value["discounts"],
        "net_sales": net_sales,
        "tax": net_tax,
        "net_sales_excluding_tax": net_sales - net_tax,
    }
    if include_cost:
        cost = value["cost"] - value["voids_cost"] - value["refunds_cost"]
        result["cost_of_goods_sold"] = cost
        result["gross_profit"] = result["net_sales_excluding_tax"] - cost
    return result


def sales_report(
    *, date_from: date, date_to: date, branch_ids: set[UUID] | None, include_cost: bool
) -> dict[str, Any]:
    """Totals, per-day figures and payments by method, from the daily aggregates."""
    check_range(date_from, date_to)
    rows = DailySales.objects.filter(business_date__range=(date_from, date_to))
    payments = DailyPayments.objects.filter(business_date__range=(date_from, date_to))
    if branch_ids is not None:
        rows, payments = (
            rows.filter(branch_id__in=branch_ids),
            payments.filter(branch_id__in=branch_ids),
        )
    sums = {key: Sum(field) for key, field in _SUMS.items()}
    days = [
        {"date": row["business_date"], **_derive(row, include_cost=include_cost)}
        for row in rows.values("business_date").annotate(**sums).order_by("business_date")
    ]
    methods = list(
        payments.values("method")
        .annotate(amount=Sum("amount"), count=Sum("count"))
        .order_by("method")
    )
    return {
        "date_from": date_from,
        "date_to": date_to,
        "totals": _derive(rows.aggregate(**sums), include_cost=include_cost),
        "by_day": days,
        "payments": methods,
    }


def top_products(
    *,
    date_from: date,
    date_to: date,
    branch_ids: set[UUID] | None,
    include_cost: bool,
    limit: int = 20,
) -> list[dict[str, Any]]:
    check_range(date_from, date_to)
    lines = InvoiceLine.objects.filter(
        product__isnull=False,
        invoice__status__in=(
            Invoice.Status.ISSUED,
            Invoice.Status.PARTIALLY_PAID,
            Invoice.Status.PAID,
        ),
        invoice__business_date__range=(date_from, date_to),
    )
    if branch_ids is not None:
        lines = lines.filter(invoice__branch_id__in=branch_ids)
    money: DecimalField[Decimal, Decimal] = DecimalField(max_digits=24, decimal_places=4)
    rows = (
        lines.values("product_id", "description")
        .annotate(
            quantity=Sum("quantity"),
            sales=Sum("line_total"),
            sales_ex_tax=Sum("line_subtotal"),
            cost=Sum("cost_total"),
        )
        .annotate(profit=Sum(F("line_subtotal") - F("cost_total"), output_field=money))
        .order_by("-sales")[:limit]
    )
    result = []
    for row in rows:
        item = {
            "product_id": row["product_id"],
            "name": row["description"],
            "quantity": row["quantity"],
            "sales": row["sales"],
        }
        if include_cost:
            item["gross_profit"] = row["profit"]
        result.append(item)
    return result


# ------------------------------------------------------------------ exports
def _safe(value: object) -> str:
    """Neutralise spreadsheet formulas (CSV injection): =, +, -, @, tab, CR."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _rows(kind: str, params: dict[str, Any]) -> tuple[list[str], Any]:
    if kind == ReportExport.Kind.SALES_INVOICES:
        date_from, date_to = (
            date.fromisoformat(params["date_from"]),
            date.fromisoformat(params["date_to"]),
        )
        check_range(date_from, date_to)
        items = (
            Invoice.objects.filter(business_date__range=(date_from, date_to))
            .exclude(status=Invoice.Status.DRAFT)
            .select_related("customer", "branch")
            .order_by("business_date", "number")
        )
        header = [
            "number",
            "date",
            "branch",
            "customer",
            "status",
            "currency",
            "subtotal",
            "tax",
            "total",
            "paid",
        ]
        return header, (
            [
                i.number,
                i.business_date,
                i.branch.name,
                i.customer.name if i.customer else "",
                i.status,
                i.currency,
                i.subtotal,
                i.tax_total,
                i.total,
                i.amount_paid,
            ]
            for i in items.iterator()
        )
    if kind == ReportExport.Kind.STOCK_LEVELS:
        items = (
            StockBatch.objects.filter(quantity_remaining__gt=0)
            .select_related("product", "branch")
            .order_by("product__name")
        )
        header = ["product", "branch", "batch", "expiry_date", "quantity"]
        return header, (
            [b.product.name, b.branch.name, b.batch_number, b.expiry_date, b.quantity_remaining]
            for b in items.iterator()
        )
    items_c = Customer.objects.order_by("name")
    header = ["name", "kind", "phone", "email", "tax_number", "locality", "active"]
    return header, (
        [c.name, c.kind, c.phone, c.email, c.tax_number, c.locality, c.is_active]
        for c in items_c.iterator()
    )


def request_export(*, kind: str, params: dict[str, Any], user: User) -> ReportExport:
    export = ReportExport.objects.create(kind=kind, params=params, requested_by=user)
    export_id, organisation_id = str(export.id), str(export.organisation_id)

    def start() -> None:
        from .tasks import build_export

        build_export.delay(export_id=export_id, organisation_id=organisation_id)

    transaction.on_commit(start, robust=True)
    return export


def build(export: ReportExport) -> ReportExport:
    if export.status != ReportExport.Status.PENDING:
        return export
    header, rows = _rows(export.kind, export.params)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    count = 0
    for row in rows:
        if count >= EXPORT_ROW_LIMIT:
            export.status, export.error = ReportExport.Status.FAILED, "too_many_rows"
            export.save(update_fields=["status", "error", "updated_at"])
            return export
        writer.writerow([_safe(v) for v in row])
        count += 1
    user = export.requested_by
    if user is None:
        export.status, export.error = ReportExport.Status.FAILED, "requester_removed"
        export.save(update_fields=["status", "error", "updated_at"])
        return export
    file = store_generated_file(
        user=user,
        name=f"{export.kind}-{timezone.now():%Y%m%d-%H%M}.csv",
        content_type="text/csv",
        data=buffer.getvalue().encode("utf-8-sig"),
        purpose="finance.export",
        classification="sensitive",
    )
    export.status, export.file_id, export.row_count = ReportExport.Status.READY, file.id, count
    export.save(update_fields=["status", "file_id", "row_count", "updated_at"])
    return export


def my_exports(user: User) -> Any:
    return ReportExport.objects.filter(requested_by=user).order_by("-created_at")
