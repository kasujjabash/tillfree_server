"""Mobile money: start the request, then confirm the outcome with the provider.

Provider calls happen outside database transactions; each step runs in the payment's
tenant context. Status checks back off and stop after ``MAX_CHECKS`` (about 15 minutes),
after which the payment is marked failed ("timeout") unless the provider says otherwise.
"""

from uuid import UUID

import structlog
from celery import Task, shared_task
from django.conf import settings

from common.tenancy.context import tenant_context

from .models import Payment, PaymentProviderAccount
from .providers import (
    MomoCredentials,
    MtnMomoClient,
    PermanentProviderError,
    TransientProviderError,
    msisdn,
)
from .services import settle_mobile_money

logger = structlog.get_logger("tillfree.billing")

MAX_CHECKS = 30
CHECK_EVERY_SECONDS = 30


def _load(payment_id: str, organisation_id: str) -> tuple[Payment, MtnMomoClient] | None:
    with tenant_context(UUID(organisation_id)):
        payment = Payment.objects.select_related("invoice").filter(pk=payment_id).first()
        account = PaymentProviderAccount.objects.filter(provider="mtn_momo", is_active=True).first()
        if payment is None or account is None or payment.status != Payment.Status.PENDING:
            return None
        client = MtnMomoClient(
            MomoCredentials.from_encrypted(account.encrypted_credentials),
            environment=account.environment,
        )
        return payment, client


def _settle(payment_id: str, organisation_id: str, **outcome: object) -> None:
    with tenant_context(UUID(organisation_id)):
        settle_mobile_money(payment_id, **outcome)  # type: ignore[arg-type]


@shared_task(bind=True, max_retries=5)
def start_mobile_money(self: Task, *, payment_id: str, organisation_id: str) -> str:
    loaded = _load(payment_id, organisation_id)
    if loaded is None:
        return "skipped"
    payment, client = loaded
    callback = (
        f"{settings.PUBLIC_API_URL.rstrip('/')}/api/v1/payments/callbacks/mtn-momo/{organisation_id}/{payment_id}/"
        if settings.PUBLIC_API_URL
        else ""
    )
    try:
        client.request_to_pay(
            reference=payment.provider_reference,  # type: ignore[arg-type]
            amount=payment.amount,
            currency=payment.currency,
            msisdn=msisdn(payment.payer_phone),
            external_id=payment.invoice.number,
            note=f"Payment {payment.invoice.number}",
            callback_url=callback,
        )
    except PermanentProviderError as exc:
        _settle(payment_id, organisation_id, successful=False, reason=type(exc).__name__)
        return "failed"
    except TransientProviderError as exc:
        raise self.retry(exc=exc, countdown=30 * 2**self.request.retries) from exc
    check_mobile_money.apply_async(
        kwargs={"payment_id": payment_id, "organisation_id": organisation_id},
        countdown=CHECK_EVERY_SECONDS,
    )
    return "requested"


@shared_task(bind=True, max_retries=MAX_CHECKS)
def check_mobile_money(self: Task, *, payment_id: str, organisation_id: str) -> str:
    loaded = _load(payment_id, organisation_id)
    if loaded is None:
        return "settled"
    payment, client = loaded
    try:
        status = client.status(payment.provider_reference)  # type: ignore[arg-type]
    except (TransientProviderError, PermanentProviderError) as exc:
        if self.request.retries >= MAX_CHECKS:
            _settle(payment_id, organisation_id, successful=False, reason="status_unavailable")
            return "failed"
        raise self.retry(exc=exc, countdown=CHECK_EVERY_SECONDS) from exc
    if status.state == "successful":
        _settle(
            payment_id,
            organisation_id,
            successful=True,
            transaction_id=status.provider_transaction_id,
        )
        return "successful"
    if status.state == "failed":
        _settle(payment_id, organisation_id, successful=False, reason=status.reason)
        return "failed"
    if self.request.retries >= MAX_CHECKS:
        _settle(payment_id, organisation_id, successful=False, reason="timeout")
        return "timeout"
    raise self.retry(countdown=CHECK_EVERY_SECONDS)
