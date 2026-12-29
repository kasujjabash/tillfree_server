"""Figures for the business dashboard. The caller says which branches each block may cover."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db.models import Count, F, Prefetch, Q, QuerySet, Sum

from apps.billing.public import Invoice, Payment
from apps.inventory.public import summary

from .models import DailySales

# None = every branch; an empty set = nothing, so the block is left out.
Reach = set[UUID] | None

OPEN = (Invoice.Status.ISSUED, Invoice.Status.PARTIALLY_PAID)
RECENT = 5
_NET = {
    "gross": Sum("gross_sales"),
    "voids": Sum("voids_total"),
    "refunds": Sum("refunds_total"),
    "count": Sum("invoices_count"),
}


def _net(row: dict[str, Any]) -> Decimal:
    """Net sales, as in the sales report."""
    zero = Decimal(0)
    return (row["gross"] or zero) - (row["voids"] or zero) - (row["refunds"] or zero)


def _sales(branch_ids: Reach, today: date) -> dict[str, Any]:
    rows = DailySales.objects.filter(business_date__lte=today)
    if branch_ids is not None:
        rows = rows.filter(branch_id__in=branch_ids)

    def on(day: date) -> dict[str, Any]:
        return rows.filter(business_date=day).aggregate(**_NET)

    now = on(today)
    months = {
        (row["business_date__year"], row["business_date__month"]): _net(row)
        for row in rows.filter(business_date__gte=date(today.year - 1, 1, 1))
        .values("business_date__year", "business_date__month")
        .annotate(**_NET)
        .order_by()
    }
    compare = any(year < today.year for year, _month in months)
    zero = Decimal(0)
    return {
        "today": {
            "total": _net(now),
            "count": now["count"] or 0,
            "same_day_last_week": _net(on(today - timedelta(days=7))),
        },
        "by_month": [
            {
                "month": date(today.year, month, 1),
                "current": months.get((today.year, month), zero),
                "previous": months.get((today.year - 1, month), zero) if compare else None,
            }
            for month in range(1, today.month + 1)
        ],
    }


def _receivables(invoices: QuerySet[Invoice], today: date) -> dict[str, Any]:
    late = Q(due_date__lt=today)
    owed = F("total") - F("amount_paid")
    found = invoices.filter(status__in=OPEN).aggregate(
        outstanding=Sum(owed),
        open_count=Count("id"),
        overdue=Sum(owed, filter=late),
        overdue_count=Count("id", filter=late),
    )
    return {
        key: value or Decimal(0) if "count" not in key else value for key, value in found.items()
    }


def _recent(invoices: QuerySet[Invoice]) -> list[dict[str, Any]]:
    completed = Payment.objects.filter(status=Payment.Status.COMPLETED).order_by("completed_at")
    rows = (
        invoices.filter(issued_at__isnull=False)
        .select_related("branch")
        .prefetch_related(Prefetch("payments", queryset=completed))
        .order_by("-issued_at")[:RECENT]
    )
    return [
        {
            "id": i.id,
            "number": i.number,
            "branch_name": i.branch.name,
            "issued_at": i.issued_at,
            "status": i.status,
            "total": i.total,
            "payment_methods": list(dict.fromkeys(p.method for p in i.payments.all())),
        }
        for i in rows
    ]


def overview(*, today: date, sales: Reach, invoices: Reach, stock: Reach) -> dict[str, Any]:
    may_see_invoices = invoices is None or bool(invoices)
    issued = Invoice.objects.all()
    if invoices is not None:
        issued = issued.filter(branch_id__in=invoices)
    return {
        "business_date": today,
        "sales": _sales(sales, today) if sales is None or sales else None,
        "receivables": _receivables(issued, today) if may_see_invoices else None,
        "recent_sales": _recent(issued) if may_see_invoices else None,
        "stock": summary(branch_ids=stock, today=today) if stock is None or stock else None,
    }
