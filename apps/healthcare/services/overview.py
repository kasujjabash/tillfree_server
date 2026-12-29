"""Totals for the dashboard. Counts only: nothing here says who a patient is, so it needs no
two-step verification and writes no patient access log."""

from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from django.db.models import Count, Q, QuerySet
from django.db.models.functions import TruncMonth

from apps.organisations.public import Organisation, local_date

from ..models import Appointment, Patient

VISIT_MONTHS = 12
REGISTRATION_MONTHS = 5
ATTENDING = (*Appointment.OPEN, Appointment.Status.COMPLETED)


def _months(today: date, count: int) -> list[date]:
    """The first day of the last ``count`` months, oldest first."""
    index = today.year * 12 + today.month - 1
    return [date(n // 12, n % 12 + 1, 1) for n in range(index - count + 1, index + 1)]


def _by_month(rows: QuerySet[Any], field: str, months: list[date], zone: ZoneInfo) -> list[Any]:
    start = datetime.combine(months[0], time.min, tzinfo=zone)
    counts = {
        row["month"].date(): row["count"]
        for row in rows.filter(**{f"{field}__gte": start})
        .annotate(month=TruncMonth(field, tzinfo=zone))
        .values("month")
        .annotate(count=Count("id"))
        .order_by("month")
    }
    return [{"month": month, "count": counts.get(month, 0)} for month in months]


def _change(current: int, previous: int) -> float | None:
    return round((current - previous) / previous * 100, 1) if previous else None


def _patients(patients: QuerySet[Patient], today: date, zone: ZoneInfo) -> dict[str, Any]:
    patients = patients.filter(status=Patient.Status.ACTIVE)
    total = patients.count()
    by_month = _by_month(patients, "created_at", _months(today, REGISTRATION_MONTHS), zone)
    new = by_month[-1]["count"]
    return {
        "total": total,
        "change_percent": _change(total, total - new),
        "registered_this_month": new,
        "registered_by_month": by_month,
    }


def _appointments(
    appointments: QuerySet[Appointment], today: date, zone: ZoneInfo
) -> dict[str, Any]:
    def on(day: date) -> QuerySet[Appointment]:
        start = datetime.combine(day, time.min, tzinfo=zone)
        end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
        return appointments.filter(starts_at__gte=start, starts_at__lt=end, status__in=ATTENDING)

    statuses = {str(s): Count("id", filter=Q(status=s)) for s in ATTENDING}
    counts = on(today).aggregate(total=Count("id"), **statuses)
    return {**counts, "change_percent": _change(counts["total"], on(today - timedelta(7)).count())}


def overview(
    organisation: Organisation, *, branch_ids: set[UUID] | None, with_appointments: bool
) -> dict[str, Any]:
    """``branch_ids`` None means every branch. Months and days are the organisation's."""
    zone, today = ZoneInfo(organisation.default_timezone), local_date(organisation)
    patients, appointments = Patient.objects.all(), Appointment.objects.all()
    if branch_ids is not None:
        patients = patients.filter(branch_id__in=branch_ids)
        appointments = appointments.filter(branch_id__in=branch_ids)
    completed = appointments.filter(status=Appointment.Status.COMPLETED)
    month_start = datetime.combine(today.replace(day=1), time.min, tzinfo=zone)
    services = (
        completed.filter(starts_at__gte=month_start)
        .values("kind")
        .annotate(count=Count("id"))
        .order_by("-count", "kind")
    )
    return {
        "business_date": today,
        "patients": _patients(patients, today, zone),
        "appointments": _appointments(appointments, today, zone) if with_appointments else None,
        "visits_by_month": _by_month(completed, "starts_at", _months(today, VISIT_MONTHS), zone)
        if with_appointments
        else [],
        "services_this_month": [
            {
                "key": row["kind"],
                "label": Appointment.Kind(row["kind"]).label,
                "count": row["count"],
            }
            for row in services
        ]
        if with_appointments
        else [],
    }
