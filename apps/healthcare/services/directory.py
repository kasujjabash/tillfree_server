"""The patient directory: filters, tab counts and the export."""

import csv
import io
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from django.db.models import Count, Exists, Max, OuterRef, Q, QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.access.public import AccessContext
from apps.audit.public import record
from common.exceptions import BusinessRuleViolation

from ..models import Appointment, Patient
from . import access_log

NOT_IN_LISTS = (
    "nin",
    "address",
    "directions",
    "next_of_kin_relationship",
    "next_of_kin_phone",
    "preferred_language",
    "allergies",
    "sensitive_flags",
)
EXPORT_LIMIT = 5000
EXPORT_COLUMNS = (
    "Patient ID",
    "Name",
    "Phone",
    "Email",
    "Date of birth",
    "Birth year",
    "Sex",
    "Branch",
    "Registered",
    "Last visit",
    "Status",
)
STATUSES = ("active", "home_care", "inactive")


def _home_care() -> Exists:
    """Under home care: a home visit is booked and not over yet."""
    return Exists(
        Appointment.objects.filter(
            patient=OuterRef("pk"),
            kind=Appointment.Kind.HOME_VISIT,
            status__in=Appointment.OPEN,
            ends_at__gt=timezone.now(),
        )
    )


def under_home_care(patient: Patient) -> bool:
    active = patient.status == Patient.Status.ACTIVE
    return active and Patient.objects.filter(pk=patient.pk).filter(_home_care()).exists()


def directory(patients: QuerySet[Patient]) -> QuerySet[Patient]:
    """Identity and contacts for a list. Other encrypted columns are not loaded."""
    return (
        patients.defer(*NOT_IN_LISTS)
        .annotate(
            home_care=_home_care(),
            last_visit_at=Max(
                "appointments__starts_at",
                filter=Q(appointments__status=Appointment.Status.COMPLETED),
            ),
        )
        .order_by("-id")
    )


def filter_directory(
    ctx: AccessContext,
    patients: QuerySet[Patient],
    *,
    status: str = "",
    branch: UUID | None = None,
    sex: str = "",
    registered_from: date | None = None,
    registered_to: date | None = None,
) -> QuerySet[Patient]:
    """``patients`` comes from ``directory``. Dates are the organisation's calendar days."""
    zone = ZoneInfo(ctx.organisation.default_timezone)
    if status == "inactive":
        patients = patients.exclude(status=Patient.Status.ACTIVE)
    elif status:
        patients = patients.filter(status=Patient.Status.ACTIVE)
        if status == "home_care":
            patients = patients.filter(_home_care())
    if branch:
        patients = patients.filter(branch_id=branch)
    if sex:
        patients = patients.filter(sex=sex)
    if registered_from:
        start = datetime.combine(registered_from, time.min, tzinfo=zone)
        patients = patients.filter(created_at__gte=start)
    if registered_to:
        end = datetime.combine(registered_to + timedelta(days=1), time.min, tzinfo=zone)
        patients = patients.filter(created_at__lt=end)
    return patients


def counts(patients: QuerySet[Patient]) -> dict[str, int]:
    active = Q(status=Patient.Status.ACTIVE)
    return patients.annotate(visiting=_home_care()).aggregate(
        all=Count("id"),
        active=Count("id", filter=active),
        home_care=Count("id", filter=active & Q(visiting=True)),
        inactive=Count("id", filter=~active),
    )


# ------------------------------------------------------------------ export
def _cell(value: Any) -> str:
    """Text a spreadsheet cannot mistake for a formula."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def export(ctx: AccessContext, patients: QuerySet[Patient]) -> tuple[str, str]:
    """``(file name, CSV text)``. Each patient's access log and the audit log show it."""
    rows: Sequence[Patient] = list(patients.select_related("branch")[: EXPORT_LIMIT + 1])
    if len(rows) > EXPORT_LIMIT:
        raise BusinessRuleViolation(
            _("Too many patients for one file. Use the filters to choose fewer."),
            code="export_too_large",
        )
    zone = ZoneInfo(ctx.organisation.default_timezone)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    for p in rows:
        last_visit = getattr(p, "last_visit_at", None)
        cells = [p.number, p.full_name, p.phone, p.email, p.date_of_birth, p.birth_year]
        cells += [p.get_sex_display(), p.branch.name, p.created_at.astimezone(zone).date()]
        cells += [last_visit and last_visit.astimezone(zone).date(), p.get_status_display()]
        writer.writerow([_cell(c) for c in cells])
    access_log.log_access(
        ctx, [p.id for p in rows], resource="export", action=access_log.Action.VIEW
    )
    record(
        "healthcare.patients_exported",
        organisation_id=ctx.organisation_id,
        actor_id=ctx.user_id,
        resource_type="patient",
        metadata={"count": len(rows)},
    )
    return f"patients-{timezone.now().astimezone(zone):%Y-%m-%d}.csv", buffer.getvalue()
