"""The log of who saw or changed which patient's data."""

from collections.abc import Iterable
from uuid import UUID

from django.db.models import QuerySet

from apps.access.public import AccessContext

from ..models import Patient, PatientAccessLog

Action = PatientAccessLog.Action


def log_access(
    ctx: AccessContext, patient_ids: Iterable[UUID], *, resource: str, action: str
) -> None:
    """Written in the request's transaction: if it cannot be logged, nothing is returned."""
    PatientAccessLog.objects.bulk_create(
        PatientAccessLog(
            organisation_id=ctx.organisation_id,
            patient_id=patient_id,
            user=ctx.user,
            resource=resource,
            action=action,
            ip_address=ctx.ip_address,
        )
        for patient_id in dict.fromkeys(patient_ids)
    )


def access_log(patient: Patient, *, action: str | None = None) -> QuerySet[PatientAccessLog]:
    entries = PatientAccessLog.objects.filter(patient=patient).select_related("user")
    return entries.filter(action=action) if action else entries
