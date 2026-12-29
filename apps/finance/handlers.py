"""Keep the daily aggregates current from billing events (each runs once per event)."""

from apps.billing.public import Invoice, Payment, Refund
from apps.events.public import DomainEvent, on_event

from . import services


@on_event("billing.invoice_issued")
def count_issued_invoice(event: DomainEvent) -> None:
    invoice = Invoice.objects.filter(pk=event.payload["invoice_id"]).first()
    if invoice is not None and invoice.business_date is not None:
        services.add_issued(invoice)


@on_event("billing.invoice_voided")
def count_voided_invoice(event: DomainEvent) -> None:
    invoice = Invoice.objects.filter(pk=event.payload["invoice_id"]).first()
    if invoice is not None and invoice.business_date is not None:
        services.add_void(invoice)


@on_event("billing.invoice_refunded")
def count_refund(event: DomainEvent) -> None:
    refund = Refund.objects.select_related("invoice").filter(pk=event.payload["refund_id"]).first()
    if refund is not None:
        services.add_refund(refund)


@on_event("billing.payment_completed")
def count_payment(event: DomainEvent) -> None:
    payment = (
        Payment.objects.select_related("invoice__branch")
        .filter(pk=event.payload["payment_id"])
        .first()
    )
    if payment is not None and payment.completed_at is not None:
        services.add_payment(payment)
