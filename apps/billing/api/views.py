"""Billing API: counter sales, invoices, payments (cash, card, bank, MTN MoMo), voids, refunds."""

from decimal import Decimal
from typing import Any, ClassVar
from uuid import UUID

from django.db.models import QuerySet
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from apps.access.public import (
    AnyBranch,
    TenantAPIMixin,
    TenantAPIView,
    authorize,
    holds,
    permitted_branch_ids,
)
from apps.customers.public import Customer
from apps.inventory.public import Product
from apps.organisations.public import Branch
from common.api.fields import TenantRelatedField, money_field, quantity_input
from common.exceptions import NotFoundError
from common.validators import validate_e164_phone

from .. import services
from ..models import BillingSettings, Invoice, InvoiceLine, Payment

UUID_LOOKUP = r"[0-9a-f-]{36}"
# Payment methods that complete immediately (mobile money has its own endpoint).
INSTANT_METHOD_CHOICES = [m for m in Payment.Method.choices if m[0] != "mobile_money"]
COST = "inventory.cost.view"


# ------------------------------------------------------------------ serializers
class LineInputSerializer(serializers.Serializer[Any]):
    product = TenantRelatedField(Product, required=False, allow_null=True, default=None)
    description = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default=""
    )
    quantity = quantity_input(min_value=Decimal("0.001"))
    unit_price = money_field(required=False, allow_null=True, default=None, min_value=Decimal(0))
    discount = money_field(required=False, default=Decimal(0), min_value=Decimal(0))
    tax_code = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")


class InvoiceCreateSerializer(serializers.Serializer[Any]):
    branch = TenantRelatedField(Branch)
    customer = TenantRelatedField(Customer, required=False, allow_null=True, default=None)
    lines = LineInputSerializer(many=True, allow_empty=False)
    client_reference = serializers.UUIDField(required=False, allow_null=True, default=None)
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    due_date = serializers.DateField(required=False, allow_null=True, default=None)


class SalePaymentSerializer(serializers.Serializer[Any]):
    method = serializers.ChoiceField(choices=INSTANT_METHOD_CHOICES)
    amount = money_field(min_value=Decimal("0.0001"))
    reference = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")


class CounterSaleSerializer(InvoiceCreateSerializer):
    payments = SalePaymentSerializer(many=True, required=False, default=list)


class PaymentInputSerializer(SalePaymentSerializer):
    pass


class MobileMoneySerializer(serializers.Serializer[Any]):
    phone = serializers.CharField(max_length=16, validators=[validate_e164_phone])
    amount = money_field(min_value=Decimal("0.0001"))


class ReasonSerializer(serializers.Serializer[Any]):
    reason = serializers.CharField(max_length=300)


class RefundInputSerializer(ReasonSerializer):
    restock = serializers.BooleanField(default=True)


class LineSerializer(serializers.ModelSerializer[InvoiceLine]):
    class Meta:
        model = InvoiceLine
        fields = (
            "id",
            "product",
            "description",
            "quantity",
            "unit_price",
            "discount",
            "tax_code",
            "tax_rate",
            "line_subtotal",
            "line_tax",
            "line_total",
            "cost_total",
        )


class PaymentSerializer(serializers.ModelSerializer[Payment]):
    class Meta:
        model = Payment
        fields = (
            "id",
            "invoice",
            "method",
            "provider",
            "amount",
            "currency",
            "status",
            "reference",
            "failure_reason",
            "completed_at",
            "created_at",
        )


class InvoiceSerializer(serializers.ModelSerializer[Invoice]):
    lines = LineSerializer(many=True, read_only=True)
    payments = PaymentSerializer(many=True, read_only=True)
    balance = money_field(read_only=True)

    class Meta:
        model = Invoice
        fields = (
            "id",
            "number",
            "client_reference",
            "branch",
            "customer",
            "status",
            "currency",
            "prices_include_tax",
            "subtotal",
            "discount_total",
            "tax_total",
            "total",
            "amount_paid",
            "balance",
            "cost_total",
            "issued_at",
            "business_date",
            "due_date",
            "notes",
            "void_reason",
            "lines",
            "payments",
            "created_at",
        )

    def to_representation(self, instance: Invoice) -> dict[str, Any]:
        data = super().to_representation(instance)
        if not self.context.get("can_see_cost"):
            data.pop("cost_total", None)
            for line in data.get("lines", []):
                line.pop("cost_total", None)
        return data


class InvoiceSummarySerializer(InvoiceSerializer):
    class Meta(InvoiceSerializer.Meta):
        fields = tuple(  # type: ignore[assignment]
            f for f in InvoiceSerializer.Meta.fields if f not in ("lines", "payments")
        )


class BillingSettingsSerializer(serializers.ModelSerializer[BillingSettings]):
    class Meta:
        model = BillingSettings
        fields = (
            "vat_registered",
            "tax_number",
            "prices_include_tax",
            "invoice_prefix",
            "receipt_footer",
        )


class MomoAccountSerializer(serializers.Serializer[Any]):
    environment = serializers.ChoiceField(choices=["sandbox", "production"])
    api_user = serializers.CharField(max_length=100, write_only=True)
    api_key = serializers.CharField(max_length=200, write_only=True)
    subscription_key = serializers.CharField(max_length=200, write_only=True)
    target_environment = serializers.CharField(max_length=50, write_only=True)


def _to_lines(raw: list[dict[str, Any]]) -> list[services.LineInput]:
    return [services.LineInput(**line) for line in raw]


# ------------------------------------------------------------------ views
class BillingContextMixin(TenantAPIMixin):
    def _context(self) -> dict[str, Any]:
        return {"can_see_cost": holds(self.ctx, COST)}

    def _invoice(self, pk: str, *, permission: str) -> Invoice:
        invoice = services.get_invoice(pk)
        if invoice is None:
            raise NotFoundError("Invoice not found.")
        # Hide invoices of branches the caller cannot see; then check the action there.
        allowed = permitted_branch_ids(self.ctx, "billing.invoice.view")
        if allowed is not None and invoice.branch_id not in allowed:
            raise NotFoundError("Invoice not found.")
        authorize(self.ctx, permission, branch_id=invoice.branch_id)
        return invoice


@extend_schema(
    parameters=[
        OpenApiParameter("status", str, required=False),
        OpenApiParameter("customer", str, required=False),
        OpenApiParameter("branch", str, required=False),
        OpenApiParameter(
            "date_from", str, required=False, description="Business date (YYYY-MM-DD)"
        ),
        OpenApiParameter("date_to", str, required=False),
    ]
)
class InvoiceViewSet(BillingContextMixin, mixins.ListModelMixin, viewsets.GenericViewSet[Invoice]):
    queryset = Invoice.objects.none()  # schema introspection
    serializer_class = InvoiceSummarySerializer
    lookup_value_regex = UUID_LOOKUP
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": AnyBranch("billing.invoice.view"),
        "retrieve": AnyBranch("billing.invoice.view"),
        "create": AnyBranch("billing.invoice.create"),
        "issue": AnyBranch("billing.invoice.create"),
        "void": AnyBranch("billing.invoice.void"),
        "refund": AnyBranch("billing.refund.create"),
        "payments": AnyBranch("billing.payment.record"),
        "mobile_money": AnyBranch("billing.payment.record"),
    }

    def get_queryset(self) -> QuerySet[Invoice]:
        items = services.invoices(branch_ids=permitted_branch_ids(self.ctx, "billing.invoice.view"))
        params = self.request.query_params
        filters = {
            "status": params.get("status"),
            "customer_id": params.get("customer"),
            "branch_id": params.get("branch"),
            "business_date__gte": params.get("date_from"),
            "business_date__lte": params.get("date_to"),
        }
        query = InvoiceQuerySerializer(data={k: v for k, v in filters.items() if v})
        query.is_valid(raise_exception=True)
        return items.filter(**query.validated_data)

    def get_serializer_context(self) -> dict[str, Any]:
        return {**super().get_serializer_context(), **self._context()}

    def _detail(self, invoice: Invoice, code: int = status.HTTP_200_OK) -> Response:
        fresh = services.get_invoice(invoice.pk)
        return Response(InvoiceSerializer(fresh, context=self._context()).data, status=code)

    @extend_schema(responses={200: InvoiceSerializer})
    def retrieve(self, request: Request, pk: str) -> Response:
        return self._detail(self._invoice(pk, permission="billing.invoice.view"))

    @extend_schema(request=InvoiceCreateSerializer, responses={201: InvoiceSerializer})
    def create(self, request: Request) -> Response:
        data = InvoiceCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        authorize(self.ctx, "billing.invoice.create", branch_id=v["branch"].id)
        invoice = services.create_invoice(
            self.ctx,
            branch=v["branch"],
            customer=v["customer"],
            lines=_to_lines(v["lines"]),
            client_reference=v["client_reference"],
            notes=v["notes"],
            due_date=v["due_date"],
        )
        return self._detail(invoice, status.HTTP_201_CREATED)

    @extend_schema(request=None, responses={200: InvoiceSerializer})
    @action(detail=True, methods=["post"])
    def issue(self, request: Request, pk: str) -> Response:
        return self._detail(
            services.issue(self.ctx, self._invoice(pk, permission="billing.invoice.create"))
        )

    @extend_schema(request=ReasonSerializer, responses={200: InvoiceSerializer})
    @action(detail=True, methods=["post"])
    def void(self, request: Request, pk: str) -> Response:
        invoice = self._invoice(pk, permission="billing.invoice.void")
        data = ReasonSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return self._detail(services.void(self.ctx, invoice, reason=data.validated_data["reason"]))

    @extend_schema(request=RefundInputSerializer, responses={200: InvoiceSerializer})
    @action(detail=True, methods=["post"])
    def refund(self, request: Request, pk: str) -> Response:
        invoice = self._invoice(pk, permission="billing.refund.create")
        data = RefundInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        services.refund(self.ctx, invoice, **data.validated_data)
        return self._detail(invoice)

    @extend_schema(
        request=PaymentInputSerializer,
        responses={201: PaymentSerializer},
        parameters=[
            OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=False)
        ],
    )
    @action(detail=True, methods=["post"])
    def payments(self, request: Request, pk: str) -> Response:
        invoice = self._invoice(pk, permission="billing.payment.record")
        data = PaymentInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        payment = services.record_payment(
            self.ctx,
            invoice,
            **data.validated_data,
            idempotency_key=request.headers.get("Idempotency-Key", "")[:64],
        )
        return Response(PaymentSerializer(payment).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        request=MobileMoneySerializer,
        responses={202: PaymentSerializer},
        parameters=[
            OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=False)
        ],
    )
    @action(detail=True, methods=["post"], url_path="mobile-money")
    def mobile_money(self, request: Request, pk: str) -> Response:
        invoice = self._invoice(pk, permission="billing.payment.record")
        data = MobileMoneySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        payment = services.request_mobile_money(
            self.ctx,
            invoice,
            **data.validated_data,
            idempotency_key=request.headers.get("Idempotency-Key", "")[:64],
        )
        return Response(PaymentSerializer(payment).data, status=status.HTTP_202_ACCEPTED)


class InvoiceQuerySerializer(serializers.Serializer[Any]):
    status = serializers.ChoiceField(choices=Invoice.Status.choices, required=False)
    customer_id = serializers.UUIDField(required=False)
    branch_id = serializers.UUIDField(required=False)
    business_date__gte = serializers.DateField(required=False)
    business_date__lte = serializers.DateField(required=False)


class CounterSaleView(BillingContextMixin, TenantAPIView):
    """Sell at the counter in one call. Send a ``client_reference`` (UUID generated on the
    device) so retries and offline sync never record the sale twice."""

    required_permissions: ClassVar[dict[str, Any]] = {"post": AnyBranch("billing.invoice.create")}

    @extend_schema(request=CounterSaleSerializer, responses={201: InvoiceSerializer})
    def post(self, request: Request) -> Response:
        data = CounterSaleSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        authorize(self.ctx, "billing.invoice.create", branch_id=v["branch"].id)
        if v["payments"]:
            authorize(self.ctx, "billing.payment.record", branch_id=v["branch"].id)
        invoice = services.counter_sale(
            self.ctx,
            branch=v["branch"],
            customer=v["customer"],
            lines=_to_lines(v["lines"]),
            payments=v["payments"],
            client_reference=v["client_reference"],
        )
        fresh = services.get_invoice(invoice.pk)
        return Response(
            InvoiceSerializer(fresh, context=self._context()).data, status=status.HTTP_201_CREATED
        )


class PaymentDetailView(BillingContextMixin, TenantAPIView):
    """Poll a payment's status (e.g. while the customer approves mobile money)."""

    required_permissions: ClassVar[dict[str, Any]] = {"get": AnyBranch("billing.invoice.view")}

    @extend_schema(responses={200: PaymentSerializer})
    def get(self, request: Request, payment_id: UUID) -> Response:
        payment = services.get_payment(payment_id)
        if payment is None:
            raise NotFoundError("Payment not found.")
        self._invoice(str(payment.invoice_id), permission="billing.invoice.view")
        return Response(PaymentSerializer(payment).data)


class BillingSettingsView(TenantAPIView):
    required_permissions: ClassVar[dict[str, Any]] = {
        "get": AnyBranch("billing.invoice.view"),
        "patch": "billing.settings.manage",
    }

    @extend_schema(responses={200: BillingSettingsSerializer})
    def get(self, request: Request) -> Response:
        return Response(BillingSettingsSerializer(services.settings_for()).data)

    @extend_schema(request=BillingSettingsSerializer, responses={200: BillingSettingsSerializer})
    def patch(self, request: Request) -> Response:
        data = BillingSettingsSerializer(services.settings_for(), data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        return Response(
            BillingSettingsSerializer(
                services.update_settings(dict(data.validated_data), actor_id=self.ctx.user_id)
            ).data
        )


class MomoAccountView(TenantAPIView):
    """Your MTN MoMo Collections credentials. Write-only: secrets are never returned."""

    required_permissions: ClassVar[dict[str, Any]] = {
        "get": "billing.settings.manage",
        "put": "billing.settings.manage",
    }

    @extend_schema(responses={200: None})
    def get(self, request: Request) -> Response:
        account = services.provider_account("mtn_momo")
        return Response(
            {
                "configured": account is not None,
                "environment": account.environment if account else None,
            }
        )

    @extend_schema(request=MomoAccountSerializer, responses={200: None})
    def put(self, request: Request) -> Response:
        data = MomoAccountSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = dict(data.validated_data)
        environment = v.pop("environment")
        account = services.configure_provider(
            provider="mtn_momo", environment=environment, credentials=v, actor_id=self.ctx.user_id
        )
        return Response({"configured": True, "environment": account.environment})


class MomoCallbackThrottle(AnonRateThrottle):
    rate = "120/min"


class MomoCallbackView(APIView):
    """MTN calls this when a payment changes. The body is ignored: we only schedule a
    status check with MTN itself, so a forged callback cannot mark anything paid."""

    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = (MomoCallbackThrottle,)

    @extend_schema(request=None, responses={202: None})
    def post(self, request: Request, organisation_id: UUID, payment_id: UUID) -> Response:
        from ..tasks import check_mobile_money

        check_mobile_money.delay(payment_id=str(payment_id), organisation_id=str(organisation_id))
        return Response(status=status.HTTP_202_ACCEPTED)

    put = post  # MTN may use PUT for callbacks
