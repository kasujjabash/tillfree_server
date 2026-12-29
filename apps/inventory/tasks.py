from uuid import UUID

from celery import shared_task

from apps.access.public import users_holding
from apps.notifications.public import notify
from apps.organisations.public import get_organisation, list_organisations, local_date
from apps.subscriptions.public import entitlements_for
from common.tenancy.context import tenant_context

from .services import alerts


@shared_task
def send_stock_alerts() -> int:
    """Daily: one task per active organisation."""
    count = 0
    for organisation_id in (
        list_organisations().filter(status="active").values_list("id", flat=True)
    ):
        stock_alerts_for.delay(organisation_id=str(organisation_id))
        count += 1
    return count


@shared_task
def stock_alerts_for(*, organisation_id: str) -> int:
    org_id = UUID(organisation_id)
    with tenant_context(org_id):
        organisation = get_organisation(org_id)
        if organisation is None or not entitlements_for(organisation).has_module("inventory"):
            return 0
        today = local_date(organisation)
        found = alerts(today=today)
        if not found.total:
            return 0
        notify(
            org_id,
            recipients=users_holding("inventory.stock.adjust"),
            category="inventory.stock_alert",
            context={
                "organisation_name": organisation.name,
                "low_count": len(found.low_stock),
                "expiring_count": len(found.expiring),
                "expired_count": len(found.expired),
            },
            dedupe_key=f"stock-alert:{today}",
        )
        return found.total
