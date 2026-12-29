"""What happened with one patient, newest first. Never the clinical content itself."""

from datetime import datetime
from typing import Any

from django.utils import timezone

from apps.access.public import AccessContext, holds

from ..models import Appointment, Patient
from ..permissions import APPOINTMENT_VIEW
from .access_log import Action, access_log

LIMIT = 50


def _entry(kind: str, at: datetime, *, by: str = "", detail: str = "") -> dict[str, Any]:
    return {"kind": kind, "at": at, "by": by, "detail": detail}


def _appointments(patient: Patient) -> list[dict[str, Any]]:
    entries = []
    rows = patient.appointments.select_related("created_by", "staff__user").defer(
        "reason", "cancellation_reason"
    )
    for a in rows.order_by("-id")[:LIMIT]:
        detail = a.get_kind_display()
        entries.append(
            _entry("appointment_booked", a.created_at, by=a.created_by.full_name, detail=detail)
        )
        if a.status not in Appointment.OPEN:
            entries.append(_entry(f"appointment_{a.status}", a.updated_at, detail=detail))
    return entries


def _changes(patient: Patient) -> list[dict[str, Any]]:
    # The first one is the registration itself.
    changes = access_log(patient, action=Action.UPDATE).filter(resource="patient").order_by("id")
    changes = changes.exclude(pk__in=changes.values("pk")[:1])
    return [
        _entry("details_changed", c.at, by=c.user.full_name)
        for c in changes.order_by("-id")[:LIMIT]
    ]


def activity(ctx: AccessContext, patient: Patient) -> list[dict[str, Any]]:
    entries = [_entry("registered", patient.created_at, by=patient.created_by.full_name)]
    entries += _changes(patient)
    entries += [
        _entry(
            "consent_given" if c.granted else "consent_withdrawn",
            c.created_at,
            by=c.recorded_by.full_name,
        )
        for c in patient.consents.select_related("recorded_by").order_by("-id")[:LIMIT]
    ]
    for a in patient.care_team.select_related("staff__user", "assigned_by").order_by("-id")[:LIMIT]:
        name = a.staff.user.full_name
        entries.append(
            _entry("care_started", a.created_at, by=a.assigned_by.full_name, detail=name)
        )
        if a.active_until and a.active_until <= timezone.now():
            entries.append(_entry("care_ended", a.active_until, detail=name))
    entries += [
        _entry(
            "document_added",
            d.created_at,
            by=d.file.uploaded_by.full_name if d.file.uploaded_by else "",
            detail=d.file.original_name,
        )
        for d in patient.documents.select_related("file__uploaded_by").order_by("-id")[:LIMIT]
    ]
    if holds(ctx, APPOINTMENT_VIEW, branch_id=patient.branch_id):
        entries += _appointments(patient)
    return sorted(entries, key=lambda e: e["at"], reverse=True)[:LIMIT]
