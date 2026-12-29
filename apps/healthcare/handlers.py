"""Reactions to healthcare events. Run in the event's tenant context (see apps.events)."""

from zoneinfo import ZoneInfo

from apps.events.public import DomainEvent, on_event
from apps.notifications.public import notify
from apps.organisations.public import get_organisation

from .models import Appointment


@on_event("healthcare.appointment_assigned")
def notify_assigned_staff(event: DomainEvent) -> None:
    if event.organisation_id is None:
        return
    appointment = (
        Appointment.objects.select_related("branch", "staff__user")
        .defer("reason", "cancellation_reason")
        .filter(
            pk=event.payload["appointment_id"],
            staff_id=event.payload["membership_id"],
            status__in=Appointment.OPEN,
        )
        .first()
    )
    organisation = get_organisation(event.organisation_id)
    if appointment is None or appointment.staff is None or organisation is None:
        return  # cancelled or given to someone else in the meantime
    local = appointment.starts_at.astimezone(ZoneInfo(appointment.branch.timezone))
    notify(
        event.organisation_id,
        recipients=[appointment.staff.user],
        category="healthcare.appointment_assigned",
        context={
            "starts_at": local.strftime("%d %b %Y, %H:%M"),
            "branch_name": appointment.branch.name,
            "organisation_name": organisation.name,
        },
        data={"appointment_id": str(appointment.id)},
        dedupe_key=f"event:{event.id}",
    )
