"""Care teams: which staff look after which patient."""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.access.public import AccessContext, Membership
from apps.audit.public import record
from common.exceptions import BusinessRuleViolation, ConflictError, NotFoundError

from ..models import CareAssignment, Patient
from ..policy import active_assignments


def care_team(patient: Patient) -> QuerySet[CareAssignment]:
    return active_assignments().filter(patient=patient).select_related("staff__user")


@transaction.atomic
def assign(
    ctx: AccessContext,
    patient: Patient,
    *,
    staff: Membership,
    active_until: datetime | None = None,
) -> CareAssignment:
    if not staff.is_active:
        raise BusinessRuleViolation(
            _("This member is not active."), code="staff_inactive", field="staff"
        )
    if active_until is not None and active_until <= timezone.now():
        raise BusinessRuleViolation(
            _("Choose a time in the future."), code="invalid_end", field="active_until"
        )
    Patient.objects.select_for_update().only("id").get(pk=patient.pk)
    if care_team(patient).filter(staff=staff).exists():
        raise ConflictError(_("This member is already on the care team."), code="already_assigned")
    assignment = CareAssignment.objects.create(
        patient=patient, staff=staff, active_until=active_until, assigned_by=ctx.user
    )
    _record(ctx, assignment, "healthcare.care_assigned")
    return assignment


@transaction.atomic
def end_assignment(ctx: AccessContext, patient: Patient, assignment_id: UUID | str) -> None:
    assignment = care_team(patient).filter(pk=assignment_id).first()
    if assignment is None:
        raise NotFoundError(_("Care assignment not found."))
    assignment.active_until = timezone.now()
    assignment.save(update_fields=["active_until", "updated_at"])
    _record(ctx, assignment, "healthcare.care_ended")


def _record(ctx: AccessContext, assignment: CareAssignment, action: str) -> None:
    record(
        action,
        organisation_id=ctx.organisation_id,
        actor_id=ctx.user_id,
        resource_type="patient",
        resource_id=assignment.patient_id,
        metadata={
            "membership_id": str(assignment.staff_id),
            "active_until": assignment.active_until.isoformat()
            if assignment.active_until
            else None,
        },
    )
