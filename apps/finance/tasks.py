import structlog
from celery import shared_task
from django.db import transaction

from common.tenancy.tasks import TenantTask

from . import services
from .models import ReportExport

logger = structlog.get_logger("tillfree.finance")


@shared_task(base=TenantTask)
def build_export(*, export_id: str, organisation_id: str) -> str:
    export = (
        ReportExport.objects.select_for_update(of=("self",))
        .select_related("requested_by")
        .filter(pk=export_id)
        .first()
    )
    if export is None:
        return "missing"
    try:
        with transaction.atomic():  # savepoint: a failure leaves the export row writable
            return services.build(export).status
    except Exception:
        logger.exception("export_failed", kind=export.kind)
        ReportExport.objects.filter(pk=export_id).update(
            status=ReportExport.Status.FAILED, error="internal_error"
        )
        return "failed"
