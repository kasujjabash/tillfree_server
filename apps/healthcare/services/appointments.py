from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.access.public import AccessContext, Membership
from apps.audit.public import record
from apps.events.public import publish
from common.exceptions import BusinessRuleViolation, ConflictError

from ..models import Appointment, Patient
from ..policy import visible_appointments
from .consent import current_consent

Status = Appointment.Status
EDITABLE = ("branch", "staff", "kind", "starts_at", "ends_at", "reason")
MAX_LENGTH = timedelta(hours=24)
MAX_BACKDATE = timedelta(days=1)  # walk-ins entered late, or synced after being offline

# action: (statuses it is allowed from, resulting status)
TRANSITIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "confirm": ((Status.SCHEDULED,), Status.CONFIRMED),
    "complete": (Appointment.OPEN, Status.COMPLETED),
    "no_show": (Appointment.OPEN, Status.NO_SHOW),
    "cancel": (Appointment.OPEN, Status.CANCELLED),
}


def list_appointments(
    ctx: AccessContext,
    *,
    start: datetime | None,
    end: datetime | None,
    filters: dict[str, Any] | None = None,
) -> QuerySet[Appointment]:
    """Appointments overlapping the period, if any. The reason is not loaded for lists."""
    rows = visible_appointments(ctx).filter(**(filters or {}))
    if start and end:
        rows = rows.filter(starts_at__lt=end, ends_at__gt=start)
    return rows.select_related("patient", "staff__user").only(
        *("id", "organisation_id", "branch_id", "kind", "status", "starts_at", "ends_at"),
        *("patient__id", "patient__number", "patient__full_name"),
        *("staff__id", "staff__user__id", "staff__user__full_name"),
    )


# ------------------------------------------------------------------ rules
def _check(appointment: Appointment, changed: list[str]) -> None:
    length = appointment.ends_at - appointment.starts_at
    if not timedelta(0) < length <= MAX_LENGTH:
        raise BusinessRuleViolation(
            _("An appointment must end after it starts and last at most 24 hours."),
            code="invalid_times",
            field="ends_at",
        )
    if "starts_at" in changed and appointment.starts_at < timezone.now() - MAX_BACKDATE:
        raise BusinessRuleViolation(
            _("This start time is too far in the past."), code="in_the_past", field="starts_at"
        )
    if "branch" in changed and not appointment.branch.is_active:
        raise BusinessRuleViolation(
            _("This branch is inactive."), code="branch_inactive", field="branch"
        )
    if "staff" in changed and appointment.staff and not appointment.staff.is_active:
        raise BusinessRuleViolation(
            _("This member is not active."), code="staff_inactive", field="staff"
        )


def _check_free(appointment: Appointment) -> None:
    """Call with the patient locked. Locking the staff member as well means two bookings
    for the same person cannot both pass this check."""
    overlapping = Appointment.objects.filter(
        status__in=Appointment.OPEN,
        starts_at__lt=appointment.ends_at,
        ends_at__gt=appointment.starts_at,
    ).exclude(pk=appointment.pk)
    if overlapping.filter(patient_id=appointment.patient_id).exists():
        raise ConflictError(
            _("The patient already has an appointment at this time."), code="patient_busy"
        )
    if appointment.staff_id:
        Membership.objects.select_for_update().only("id").get(pk=appointment.staff_id)
        if overlapping.filter(staff_id=appointment.staff_id).exists():
            raise ConflictError(
                _("This member already has an appointment at this time."), code="staff_busy"
            )


def _announce(ctx: AccessContext, appointment: Appointment) -> None:
    if appointment.staff and appointment.staff.user_id != ctx.user_id:
        publish(
            "healthcare.appointment_assigned",
            organisation_id=ctx.organisation_id,
            payload={
                "appointment_id": str(appointment.id),
                "membership_id": str(appointment.staff_id),
            },
        )


def _record(ctx: AccessContext, appointment: Appointment, action: str, **metadata: Any) -> None:
    record(
        f"healthcare.appointment_{action}",
        organisation_id=ctx.organisation_id,
        actor_id=ctx.user_id,
        resource_type="appointment",
        resource_id=appointment.id,
        metadata=metadata,
    )


# ------------------------------------------------------------------ operations
@transaction.atomic
def book(
    ctx: AccessContext,
    *,
    patient: Patient,
    data: dict[str, Any],
    client_reference: UUID | None = None,
) -> tuple[Appointment, bool]:
    """Returns ``(appointment, created)``; repeating a ``client_reference`` is safe."""
    patient = Patient.objects.select_for_update().get(pk=patient.pk)
    if client_reference is not None:
        existing = Appointment.objects.filter(client_reference=client_reference).first()
        if existing is not None:
            if existing.created_by_id != ctx.user_id or existing.patient_id != patient.id:
                raise ConflictError(_("This reference is already used."), code="reference_in_use")
            return existing, False
    if patient.status != Patient.Status.ACTIVE:
        raise BusinessRuleViolation(
            _("This patient is not active."), code="patient_inactive", field="patient"
        )
    consent = current_consent(patient.id)
    if consent is None or not consent.granted:
        raise ConflictError(
            _("The patient has withdrawn consent. Record consent before booking."),
            code="consent_required",
        )
    appointment = Appointment(
        patient=patient, client_reference=client_reference, created_by=ctx.user, **data
    )
    _check(appointment, list(data))
    _check_free(appointment)
    appointment.save()
    _record(ctx, appointment, "booked", patient_id=str(patient.id))
    _announce(ctx, appointment)
    return appointment, True


def _locked(appointment: Appointment) -> Appointment:
    # Same lock order everywhere (patient, appointment, staff), so requests cannot deadlock.
    Patient.objects.select_for_update().only("id").get(pk=appointment.patient_id)
    return Appointment.objects.select_for_update().get(pk=appointment.pk)


@transaction.atomic
def update_appointment(
    ctx: AccessContext, appointment: Appointment, data: dict[str, Any]
) -> Appointment:
    appointment = _locked(appointment)
    if appointment.status not in Appointment.OPEN:
        raise ConflictError(_("This appointment is closed."), code="appointment_closed")
    changed = [f for f in EDITABLE if f in data and getattr(appointment, f) != data[f]]
    if not changed:
        return appointment
    for field in changed:
        setattr(appointment, field, data[field])
    _check(appointment, changed)
    if {"staff", "starts_at", "ends_at"} & set(changed):
        _check_free(appointment)
    appointment.save()
    _record(ctx, appointment, "updated", fields=changed)
    if "staff" in changed:
        _announce(ctx, appointment)
    return appointment


@transaction.atomic
def change_status(
    ctx: AccessContext, appointment: Appointment, action: str, *, reason: str = ""
) -> Appointment:
    allowed_from, target = TRANSITIONS[action]
    appointment = _locked(appointment)
    if appointment.status == target:
        return appointment  # a retry of a request that already succeeded
    if appointment.status not in allowed_from:
        raise ConflictError(
            _("This is not possible for an appointment with its current status."),
            code="invalid_status",
        )
    if action in ("complete", "no_show") and appointment.starts_at > timezone.now():
        raise ConflictError(_("This appointment has not started yet."), code="not_started")
    appointment.status = target
    if action == "cancel":
        appointment.cancellation_reason = reason
    appointment.save()
    _record(ctx, appointment, target)
    return appointment
