"""Which patients the caller may see. Every patient query starts here.

- ``healthcare.patient.view_all``: every patient of the branches where it is held.
- ``healthcare.patient.view``: only patients on the caller's care team list, or booked with
  the caller (from booking until a day after the appointment ends).
"""

from datetime import timedelta

from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from apps.access.public import AccessContext, permitted_branch_ids

from .models import Appointment, CareAssignment, Patient
from .permissions import PATIENT_VIEW, PATIENT_VIEW_ALL

ACCESS_AFTER_APPOINTMENT = timedelta(days=1)


def active_assignments() -> QuerySet[CareAssignment]:
    return CareAssignment.objects.filter(
        Q(active_until__isnull=True) | Q(active_until__gt=timezone.now())
    )


def visible_patients(ctx: AccessContext) -> QuerySet[Patient]:
    if ctx.membership is None:  # platform support never sees patients
        return Patient.objects.none()
    all_in = permitted_branch_ids(ctx, PATIENT_VIEW_ALL)
    if all_in is None:
        return Patient.objects.all()

    assigned = Q(Exists(active_assignments().filter(patient=OuterRef("pk"), staff=ctx.membership)))
    bookings = Appointment.objects.filter(
        patient=OuterRef("pk"),
        staff=ctx.membership,
        ends_at__gt=timezone.now() - ACCESS_AFTER_APPOINTMENT,
    ).exclude(status__in=[Appointment.Status.CANCELLED, Appointment.Status.NO_SHOW])
    own_in = permitted_branch_ids(ctx, PATIENT_VIEW)
    if own_in is not None:
        assigned &= Q(branch_id__in=own_in)
        bookings = bookings.filter(branch_id__in=own_in)
    return Patient.objects.filter(Q(branch_id__in=all_in) | assigned | Q(Exists(bookings)))


def visible_appointments(ctx: AccessContext) -> QuerySet[Appointment]:
    return Appointment.objects.filter(patient__in=visible_patients(ctx))
