"""Invoices, counter sales, payments, voids and refunds.

Lifecycle: draft -> issued -> partially_paid -> paid, or -> void (no money taken) or
-> refunded (money returned). Issuing takes the stock (FEFO) and fixes the number, the
tax and the cost of goods; nothing about an issued invoice changes afterwards.
Every function runs in the organisation's tenant context.
"""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.access.public import AccessContext
from apps.audit.public import record
from apps.customers.public import Customer
from apps.events.public import publish
from apps.identity.public import User
from apps.inventory.public import Product, StockMovement, put_back, take
from apps.localisation.public import minor_units, tax_rate
from apps.organisations.public import Branch, local_date, next_number
from common.crypto import encrypt
from common.exceptions import BusinessRuleViolation, ConflictError

from .models import BillingSettings, Invoice, InvoiceLine, Payment, PaymentProviderAccount, Refund
from .pricing import line_amounts

OPEN = (Invoice.Status.ISSUED, Invoice.Status.PARTIALLY_PAID)
INSTANT_METHODS = (Payment.Method.CASH, Payment.Method.CARD, Payment.Method.BANK_TRANSFER)


@dataclass(frozen=True)
class LineInput:
    quantity: Decimal
    product: Product | None = None
    description: str = ""
    unit_price: Decimal | None = None
    discount: Decimal = Decimal(0)
    tax_code: str = ""


# ------------------------------------------------------------------ settings
def settings_for() -> BillingSettings:
    existing = BillingSettings.objects.first()
    if existing:
        return existing
    return BillingSettings.objects.create()


@transaction.atomic
def update_settings(changes: dict[str, Any], *, actor_id: UUID) -> BillingSettings:
    settings = settings_for()
    fields = [
        f
        for f in (
            "vat_registered",
            "tax_number",
            "prices_include_tax",
            "invoice_prefix",
            "receipt_footer",
        )
        if f in changes
    ]
    for field in fields:
        setattr(settings, field, changes[field])
    if settings.vat_registered and not settings.tax_number:
        raise BusinessRuleViolation(
            _("A VAT-registered business needs its tax number."),
            code="tax_number_required",
            field="tax_number",
        )
    settings.full_clean()
    settings.save()
    record(
        "billing.settings_updated",
        organisation_id=settings.organisation_id,
        actor_id=actor_id,
        resource_type="billing_settings",
        resource_id=settings.id,
        metadata={"fields": fields},
    )
    return settings


@transaction.atomic
def configure_provider(
    *, provider: str, environment: str, credentials: dict[str, str], actor_id: UUID
) -> PaymentProviderAccount:
    required = ("api_user", "api_key", "subscription_key", "target_environment")
    missing = [k for k in required if not credentials.get(k)]
    if missing:
        raise BusinessRuleViolation(
            _("Missing credentials: %(keys)s") % {"keys": ", ".join(missing)},
            code="credentials_incomplete",
        )
    account, _created = PaymentProviderAccount.objects.update_or_create(
        provider=provider,
        defaults={
            "environment": environment,
            "encrypted_credentials": encrypt(json.dumps({k: credentials[k] for k in required})),
            "is_active": True,
        },
    )
    record(
        "billing.provider_configured",
        organisation_id=account.organisation_id,
        actor_id=actor_id,
        resource_type="payment_provider",
        resource_id=account.id,
        metadata={"provider": provider, "environment": environment},
    )
    return account


# ------------------------------------------------------------------ reads
def invoices(*, branch_ids: set[UUID] | None = None) -> QuerySet[Invoice]:
    items = Invoice.objects.select_related("customer", "branch").order_by("-created_at")
    return items.filter(branch_id__in=branch_ids) if branch_ids is not None else items


def get_payment(payment_id: UUID | str) -> Payment | None:
    return Payment.objects.filter(pk=payment_id).first()


def provider_account(provider: str) -> PaymentProviderAccount | None:
    return PaymentProviderAccount.objects.filter(provider=provider).first()


def get_invoice(invoice_id: UUID | str) -> Invoice | None:
    return (
        Invoice.objects.select_related("customer", "branch")
        .prefetch_related("lines", "payments")
        .filter(pk=invoice_id)
        .first()
    )


# ------------------------------------------------------------------ creating and issuing
@transaction.atomic
def create_invoice(
    ctx: AccessContext,
    *,
    branch: Branch,
    lines: list[LineInput],
    customer: Customer | None = None,
    client_reference: UUID | None = None,
    notes: str = "",
    due_date: date | None = None,
) -> Invoice:
    """Create a draft. With ``client_reference``, a repeat of the same request returns the
    invoice created the first time (safe retries, offline sync)."""
    if client_reference is not None:
        existing = Invoice.objects.filter(client_reference=client_reference).first()
        if existing is not None:
            return existing
    if not branch.is_active:
        raise BusinessRuleViolation(
            _("This branch is inactive."), code="branch_inactive", field="branch"
        )
    if customer is not None and not customer.is_active:
        raise BusinessRuleViolation(
            _("This customer is inactive."), code="customer_inactive", field="customer"
        )
    if not lines:
        raise BusinessRuleViolation(_("Add at least one line."), code="no_lines", field="lines")

    settings = settings_for()
    currency = ctx.organisation.base_currency
    digits = minor_units(currency)
    today = local_date(branch)
    invoice = Invoice.objects.create(
        branch=branch,
        customer=customer,
        client_reference=client_reference,
        currency=currency,
        prices_include_tax=settings.prices_include_tax,
        notes=notes,
        due_date=due_date,
        created_by=ctx.user,
    )
    totals = {
        "subtotal": Decimal(0),
        "discount_total": Decimal(0),
        "tax_total": Decimal(0),
        "total": Decimal(0),
    }
    for position, line in enumerate(lines):
        product = line.product
        if product is not None and not product.is_active:
            raise BusinessRuleViolation(
                _("%(name)s is not for sale.") % {"name": product.name},
                code="product_inactive",
                field="lines",
            )
        if product is None and (not line.description or line.unit_price is None):
            raise BusinessRuleViolation(
                _("Lines without a product need a description and a price."),
                code="line_incomplete",
                field="lines",
            )
        unit_price = line.unit_price if line.unit_price is not None else product.sale_price  # type: ignore[union-attr]
        tax_code = line.tax_code or (product.tax_code if product else "VAT_STANDARD")
        rate = Decimal(0)
        if settings.vat_registered:
            found = tax_rate(branch.country_code, tax_code, on=today)
            if found is None:
                raise BusinessRuleViolation(
                    _("Unknown tax code %(code)s.") % {"code": tax_code},
                    code="unknown_tax_code",
                    field="lines",
                )
            rate = found.rate
        try:
            amounts = line_amounts(
                quantity=line.quantity,
                unit_price=unit_price,
                discount=line.discount,
                tax_rate=rate,
                prices_include_tax=settings.prices_include_tax,
                charge_tax=settings.vat_registered,
                minor_units=digits,
            )
        except ValueError as exc:
            raise BusinessRuleViolation(str(exc), code="invalid_line", field="lines") from exc
        InvoiceLine.objects.create(
            invoice=invoice,
            product=product,
            description=line.description or (product.name if product else ""),
            quantity=line.quantity,
            unit_price=unit_price,
            discount=amounts.discount,
            tax_code=tax_code if settings.vat_registered else "",
            tax_rate=rate,
            line_subtotal=amounts.subtotal,
            line_tax=amounts.tax,
            line_total=amounts.total,
            position=position,
        )
        totals["subtotal"] += amounts.subtotal
        totals["discount_total"] += amounts.discount
        totals["tax_total"] += amounts.tax
        totals["total"] += amounts.total
    for field, value in totals.items():
        setattr(invoice, field, value)
    invoice.save(update_fields=[*totals, "updated_at"])
    return invoice


@transaction.atomic
def issue(ctx: AccessContext, invoice: Invoice) -> Invoice:
    """Fix the number, take the stock (FEFO) and record the cost of goods sold."""
    invoice = (
        Invoice.objects.select_for_update(of=("self",)).select_related("branch").get(pk=invoice.pk)
    )
    if invoice.status != Invoice.Status.DRAFT:
        raise ConflictError(_("Only draft invoices can be issued."), code="not_draft")
    cost_total = Decimal(0)
    for line in InvoiceLine.objects.select_related("product").filter(invoice=invoice):
        if line.product is None or not line.product.track_stock:
            continue
        allocations = take(
            product=line.product,
            branch=invoice.branch,
            quantity=line.quantity,
            kind=StockMovement.Kind.SALE,
            user=ctx.user,
            reference=("invoice_line", str(line.id)),
        )
        line.cost_total = sum((a.cost for a in allocations), Decimal(0))
        line.save(update_fields=["cost_total", "updated_at"])
        cost_total += line.cost_total
    settings = settings_for()
    invoice.issued_at = timezone.now()
    invoice.business_date = local_date(invoice.branch, invoice.issued_at)
    invoice.number = next_number(
        "invoice", prefix=settings.invoice_prefix, period=f"{invoice.business_date:%Y}"
    )
    invoice.cost_total = cost_total
    invoice.status = Invoice.Status.PAID if invoice.total == 0 else Invoice.Status.ISSUED
    invoice.save()
    publish(
        "billing.invoice_issued",
        organisation_id=invoice.organisation_id,
        payload={"invoice_id": str(invoice.id)},
    )
    record(
        "invoice.issued",
        organisation_id=invoice.organisation_id,
        actor_id=ctx.user_id,
        resource_type="invoice",
        resource_id=invoice.id,
        metadata={"number": invoice.number, "total": str(invoice.total)},
    )
    return invoice


# ------------------------------------------------------------------ payments
def _apply_payment(invoice: Invoice, payment: Payment) -> None:
    """Mark ``payment`` completed and update the (row-locked) invoice."""
    payment.status = Payment.Status.COMPLETED
    payment.completed_at = timezone.now()
    payment.save(update_fields=["status", "completed_at", "reference", "updated_at"])
    invoice.amount_paid += payment.amount
    invoice.status = (
        Invoice.Status.PAID
        if invoice.amount_paid >= invoice.total
        else Invoice.Status.PARTIALLY_PAID
    )
    invoice.save(update_fields=["amount_paid", "status", "updated_at"])
    publish(
        "billing.payment_completed",
        organisation_id=invoice.organisation_id,
        payload={"payment_id": str(payment.id)},
    )


def _locked_open_invoice(invoice: Invoice) -> Invoice:
    locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if locked.status not in OPEN:
        raise ConflictError(_("This invoice is not open for payment."), code="not_payable")
    return locked


def _existing(idempotency_key: str) -> Payment | None:
    return (
        Payment.objects.filter(idempotency_key=idempotency_key).first() if idempotency_key else None
    )


@transaction.atomic
def record_payment(
    ctx: AccessContext,
    invoice: Invoice,
    *,
    method: str,
    amount: Decimal,
    reference: str = "",
    idempotency_key: str = "",
) -> Payment:
    """Cash, card or bank transfer: money already received, so completed immediately."""
    if (existing := _existing(idempotency_key)) is not None:
        return existing
    if method not in INSTANT_METHODS:
        raise BusinessRuleViolation(
            _("Use the mobile money endpoint for mobile money."),
            code="invalid_method",
            field="method",
        )
    invoice = _locked_open_invoice(invoice)
    if amount <= 0 or amount > invoice.balance:
        raise BusinessRuleViolation(
            _("The amount must be positive and at most the balance due."),
            code="invalid_amount",
            field="amount",
        )
    payment = Payment.objects.create(
        invoice=invoice,
        method=method,
        amount=amount,
        currency=invoice.currency,
        reference=reference,
        idempotency_key=idempotency_key,
        received_by=ctx.user,
    )
    _apply_payment(invoice, payment)
    record(
        "payment.recorded",
        organisation_id=invoice.organisation_id,
        actor_id=ctx.user_id,
        resource_type="payment",
        resource_id=payment.id,
        metadata={"method": method, "amount": str(amount)},
    )
    return payment


@transaction.atomic
def counter_sale(
    ctx: AccessContext,
    *,
    branch: Branch,
    lines: list[LineInput],
    payments: list[dict[str, Any]],
    customer: Customer | None = None,
    client_reference: UUID | None = None,
) -> Invoice:
    """Sell at the counter in one step: create, issue and take instant payments.
    Repeating the same ``client_reference`` returns the original sale."""
    if client_reference is not None and (
        existing := Invoice.objects.filter(client_reference=client_reference).first()
    ):
        return existing
    invoice = issue(
        ctx,
        create_invoice(
            ctx, branch=branch, lines=lines, customer=customer, client_reference=client_reference
        ),
    )
    for index, payment in enumerate(payments):
        record_payment(
            ctx,
            invoice,
            method=payment["method"],
            amount=payment["amount"],
            reference=payment.get("reference", ""),
            idempotency_key=f"{client_reference}:{index}" if client_reference else "",
        )
    return Invoice.objects.get(pk=invoice.pk)


@transaction.atomic
def request_mobile_money(
    ctx: AccessContext, invoice: Invoice, *, phone: str, amount: Decimal, idempotency_key: str = ""
) -> Payment:
    """Ask the customer to approve a payment on their phone. Completes asynchronously."""
    if (existing := _existing(idempotency_key)) is not None:
        return existing
    account = PaymentProviderAccount.objects.filter(provider="mtn_momo", is_active=True).first()
    if account is None:
        raise BusinessRuleViolation(
            _("Mobile money is not set up for this organisation."), code="provider_not_configured"
        )
    invoice = _locked_open_invoice(invoice)
    if amount <= 0 or amount > invoice.balance:
        raise BusinessRuleViolation(
            _("The amount must be positive and at most the balance due."),
            code="invalid_amount",
            field="amount",
        )
    payment = Payment.objects.create(
        invoice=invoice,
        method=Payment.Method.MOBILE_MONEY,
        provider="mtn_momo",
        amount=amount,
        currency=invoice.currency,
        provider_reference=uuid4(),
        payer_phone=phone,
        idempotency_key=idempotency_key,
        received_by=ctx.user,
    )
    payment_id, organisation_id = str(payment.id), str(payment.organisation_id)

    def start() -> None:
        from .tasks import start_mobile_money

        start_mobile_money.delay(payment_id=payment_id, organisation_id=organisation_id)

    transaction.on_commit(start, robust=True)
    record(
        "payment.mobile_money_requested",
        organisation_id=invoice.organisation_id,
        actor_id=ctx.user_id,
        resource_type="payment",
        resource_id=payment.id,
        metadata={"amount": str(amount)},
    )
    return payment


@transaction.atomic
def settle_mobile_money(
    payment_id: UUID | str, *, successful: bool, reason: str = "", transaction_id: str = ""
) -> Payment | None:
    """Apply the provider's confirmed outcome. Idempotent: settled payments are left alone."""
    payment = Payment.objects.select_for_update().filter(pk=payment_id).first()
    if payment is None or payment.status != Payment.Status.PENDING:
        return payment
    if not successful:
        payment.status = Payment.Status.FAILED
        payment.failure_reason = reason[:100]
        payment.save(update_fields=["status", "failure_reason", "updated_at"])
        return payment
    invoice = Invoice.objects.select_for_update().get(pk=payment.invoice_id)
    payment.reference = transaction_id[:100]
    # The customer paid: record it even if the invoice was settled another way meanwhile;
    # an overpayment shows as amount_paid > total for follow-up.
    _apply_payment(invoice, payment)
    return payment


# ------------------------------------------------------------------ voids and refunds
def _return_stock(invoice: Invoice, *, user: User, reason: str) -> None:
    for line in InvoiceLine.objects.filter(invoice=invoice, product__isnull=False):
        put_back(
            reference=("invoice_line", str(line.id)),
            kind=StockMovement.Kind.SALE_RETURN,
            user=user,
            reason=reason,
        )


@transaction.atomic
def void(ctx: AccessContext, invoice: Invoice, *, reason: str) -> Invoice:
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status not in (Invoice.Status.DRAFT, *OPEN) or invoice.amount_paid > 0:
        raise ConflictError(
            _("Only invoices without payments can be voided; refund paid ones."),
            code="not_voidable",
        )
    if Payment.objects.filter(invoice=invoice, status=Payment.Status.PENDING).exists():
        raise ConflictError(_("A mobile money payment is still pending."), code="payment_pending")
    was_issued = invoice.status != Invoice.Status.DRAFT
    if was_issued:
        _return_stock(invoice, user=ctx.user, reason=reason)
    invoice.status = Invoice.Status.VOID
    invoice.void_reason = reason
    invoice.save(update_fields=["status", "void_reason", "updated_at"])
    if was_issued:
        publish(
            "billing.invoice_voided",
            organisation_id=invoice.organisation_id,
            payload={"invoice_id": str(invoice.id)},
        )
    record(
        "invoice.voided",
        organisation_id=invoice.organisation_id,
        actor_id=ctx.user_id,
        resource_type="invoice",
        resource_id=invoice.id,
        metadata={"reason": reason},
    )
    return invoice


@transaction.atomic
def refund(ctx: AccessContext, invoice: Invoice, *, reason: str, restock: bool = True) -> Refund:
    """Full refund of what was paid. Mobile money refunds are paid out manually for now."""
    invoice = (
        Invoice.objects.select_for_update(of=("self",)).select_related("branch").get(pk=invoice.pk)
    )
    if (
        invoice.status not in (Invoice.Status.PAID, Invoice.Status.PARTIALLY_PAID)
        or invoice.amount_paid <= 0
    ):
        raise ConflictError(_("Only paid invoices can be refunded."), code="not_refundable")
    if restock:
        _return_stock(invoice, user=ctx.user, reason=reason)
    refund_row = Refund.objects.create(
        invoice=invoice,
        amount=invoice.amount_paid,
        currency=invoice.currency,
        reason=reason,
        restocked=restock,
        business_date=local_date(invoice.branch),
        created_by=ctx.user,
    )
    invoice.status = Invoice.Status.REFUNDED
    invoice.save(update_fields=["status", "updated_at"])
    publish(
        "billing.invoice_refunded",
        organisation_id=invoice.organisation_id,
        payload={"refund_id": str(refund_row.id)},
    )
    record(
        "invoice.refunded",
        organisation_id=invoice.organisation_id,
        actor_id=ctx.user_id,
        resource_type="invoice",
        resource_id=invoice.id,
        metadata={"amount": str(refund_row.amount), "restocked": restock},
    )
    return refund_row
