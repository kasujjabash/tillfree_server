"""Inventory API: catalogue, suppliers, stock operations, purchase orders, alerts.

Costs are shown only to holders of ``inventory.cost.view``. Stock operations are checked
against the branch they affect.
"""

from decimal import Decimal
from typing import Any, ClassVar
from uuid import UUID

from django.db.models import QuerySet
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.public import (
    AnyBranch,
    TenantAPIMixin,
    TenantAPIView,
    authorize,
    holds,
    permitted_branch_ids,
)
from apps.identity.public import User
from apps.organisations.public import Branch, get_branch, local_date
from common.api.fields import TenantRelatedField, money_field, quantity_input
from common.api.pagination import SmallListPagination

from .. import services, stock
from ..models import (
    Category,
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    StockBatch,
    StockMovement,
    Supplier,
)

UUID_LOOKUP = r"[0-9a-f-]{36}"


def _is_uuid(value: str | None) -> bool:
    try:
        UUID(str(value))
    except ValueError:
        return False
    return True


def _branch_param(request: Request) -> Branch | None:
    """``?branch=<id>``: a branch of the current organisation, or None."""
    branch_id = request.query_params.get("branch")
    return get_branch(branch_id) if branch_id and _is_uuid(branch_id) else None


def _user(request: Request) -> User:
    if not isinstance(request.user, User):
        raise NotAuthenticated()
    return request.user


class CostHidingSerializer(serializers.ModelSerializer[Any]):
    """Drops cost fields unless the viewer holds inventory.cost.view."""

    cost_fields: ClassVar[tuple[str, ...]] = ("unit_cost",)

    def to_representation(self, instance: Any) -> dict[str, Any]:
        data = super().to_representation(instance)
        if not self.context.get("can_see_cost"):
            for field in self.cost_fields:
                data.pop(field, None)
        return data


# ------------------------------------------------------------------ serializers
class CategorySerializer(serializers.ModelSerializer[Category]):
    parent = TenantRelatedField(Category, required=False, allow_null=True)  # type: ignore[assignment]

    class Meta:
        model = Category
        fields = ("id", "name", "parent")
        validators: ClassVar[list[Any]] = []


class ProductSerializer(serializers.ModelSerializer[Product]):
    category = TenantRelatedField(Category, required=False, allow_null=True)
    sale_price = money_field(min_value=Decimal(0))
    reorder_level = quantity_input(required=False, min_value=Decimal(0))
    stock_on_hand = quantity_input(read_only=True)

    class Meta:
        model = Product
        fields = (
            "id",
            "name",
            "kind",
            "sku",
            "barcode",
            "category",
            "unit",
            "sale_price",
            "currency",
            "tax_code",
            "track_stock",
            "track_expiry",
            "reorder_level",
            "attributes",
            "is_active",
            "stock_on_hand",
        )
        read_only_fields = ("id", "currency")
        validators: ClassVar[list[Any]] = []

    def to_representation(self, instance: Product) -> dict[str, Any]:
        data = super().to_representation(instance)
        if not self.context.get("can_see_stock"):
            data.pop("stock_on_hand", None)
        return data


class SupplierSerializer(serializers.ModelSerializer[Supplier]):
    class Meta:
        model = Supplier
        fields = ("id", "name", "phone", "email", "tax_number", "address", "is_active")


class BatchSerializer(CostHidingSerializer):
    product_name = serializers.CharField(source="product.name", read_only=True)

    class Meta:
        model = StockBatch
        fields = (
            "id",
            "product",
            "product_name",
            "branch",
            "batch_number",
            "expiry_date",
            "unit_cost",
            "quantity_received",
            "quantity_remaining",
            "received_at",
        )


class MovementSerializer(CostHidingSerializer):
    product_name = serializers.CharField(source="product.name", read_only=True)

    class Meta:
        model = StockMovement
        fields = (
            "id",
            "created_at",
            "product",
            "product_name",
            "branch",
            "batch",
            "kind",
            "quantity",
            "unit_cost",
            "reference_type",
            "reference_id",
            "reason",
        )


class ReceiveSerializer(serializers.Serializer[Any]):
    product = TenantRelatedField(Product)
    branch = TenantRelatedField(Branch)
    quantity = quantity_input(min_value=Decimal("0.001"))
    unit_cost = money_field(min_value=Decimal(0))
    batch_number = serializers.CharField(
        max_length=50, required=False, allow_blank=True, default=""
    )
    expiry_date = serializers.DateField(required=False, allow_null=True, default=None)
    supplier = TenantRelatedField(Supplier, required=False, allow_null=True, default=None)


class WriteOffSerializer(serializers.Serializer[Any]):
    batch = TenantRelatedField(StockBatch)
    quantity = quantity_input(min_value=Decimal("0.001"))
    kind = serializers.ChoiceField(choices=sorted(StockMovement.LOSS_KINDS))
    reason = serializers.CharField(max_length=300)


class CountSerializer(serializers.Serializer[Any]):
    product = TenantRelatedField(Product)
    branch = TenantRelatedField(Branch)
    counted = quantity_input(min_value=Decimal(0))
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class TransferSerializer(serializers.Serializer[Any]):
    product = TenantRelatedField(Product)
    from_branch = TenantRelatedField(Branch)
    to_branch = TenantRelatedField(Branch)
    quantity = quantity_input(min_value=Decimal("0.001"))


class POLineSerializer(CostHidingSerializer):
    product = TenantRelatedField(Product)
    quantity_ordered = quantity_input(min_value=Decimal("0.001"))
    unit_cost = money_field(min_value=Decimal(0))

    class Meta:
        model = PurchaseOrderLine
        fields = ("id", "product", "quantity_ordered", "quantity_received", "unit_cost")
        read_only_fields = ("id", "quantity_received")


class PurchaseOrderSerializer(serializers.ModelSerializer[PurchaseOrder]):
    supplier = TenantRelatedField(Supplier)
    branch = TenantRelatedField(Branch)
    lines = POLineSerializer(many=True)

    class Meta:
        model = PurchaseOrder
        fields = (
            "id",
            "number",
            "supplier",
            "branch",
            "status",
            "currency",
            "expected_date",
            "notes",
            "ordered_at",
            "lines",
            "created_at",
        )
        read_only_fields = ("id", "number", "status", "currency", "ordered_at", "created_at")


class ReceiptLineSerializer(serializers.Serializer[Any]):
    line = TenantRelatedField(PurchaseOrderLine)
    quantity = quantity_input(min_value=Decimal("0.001"))
    batch_number = serializers.CharField(
        max_length=50, required=False, allow_blank=True, default=""
    )
    expiry_date = serializers.DateField(required=False, allow_null=True, default=None)


class ReceiptSerializer(serializers.Serializer[Any]):
    receipts = ReceiptLineSerializer(many=True)


# ------------------------------------------------------------------ catalogue
class CategoryViewSet(TenantAPIMixin, mixins.ListModelMixin, viewsets.GenericViewSet[Category]):
    queryset = Category.objects.none()  # schema introspection
    serializer_class = CategorySerializer
    pagination_class = SmallListPagination
    lookup_value_regex = UUID_LOOKUP
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": "inventory.product.view",
        "create": "inventory.product.manage",
        "partial_update": "inventory.product.manage",
    }

    def get_queryset(self) -> QuerySet[Category]:
        return services.categories()

    @extend_schema(request=CategorySerializer, responses={201: CategorySerializer})
    def create(self, request: Request) -> Response:
        data = CategorySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(
            CategorySerializer(
                services.save_category(instance=None, data=dict(data.validated_data))
            ).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(request=CategorySerializer, responses={200: CategorySerializer})
    def partial_update(self, request: Request, pk: str) -> Response:
        category = self.get_object()
        data = CategorySerializer(category, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        return Response(
            CategorySerializer(
                services.save_category(instance=category, data=dict(data.validated_data))
            ).data
        )


@extend_schema(
    parameters=[
        OpenApiParameter("search", str, required=False, description="Name, SKU or barcode"),
        OpenApiParameter("branch", str, required=False, description="Stock on hand for one branch"),
        OpenApiParameter("include_inactive", bool, required=False),
    ]
)
class ProductViewSet(
    TenantAPIMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet[Product],
):
    queryset = Product.objects.none()  # schema introspection
    serializer_class = ProductSerializer
    pagination_class = SmallListPagination
    lookup_value_regex = UUID_LOOKUP
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": "inventory.product.view",
        "retrieve": "inventory.product.view",
        "create": "inventory.product.manage",
        "partial_update": "inventory.product.manage",
    }

    def get_queryset(self) -> QuerySet[Product]:
        params = self.request.query_params
        return services.products(
            search=params.get("search", ""),
            include_inactive=params.get("include_inactive") in ("1", "true"),
            branch=_branch_param(self.request),
        )

    def get_serializer_context(self) -> dict[str, Any]:
        return {
            **super().get_serializer_context(),
            "can_see_stock": holds(self.ctx, "inventory.stock.view")
            or bool(permitted_branch_ids(self.ctx, "inventory.stock.view")),
        }

    @extend_schema(request=ProductSerializer, responses={201: ProductSerializer})
    def create(self, request: Request) -> Response:
        data = ProductSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        product = services.save_product(
            organisation=self.ctx.organisation,
            instance=None,
            data=dict(data.validated_data),
            actor_id=self.ctx.user_id,
        )
        return Response(ProductSerializer(product).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=ProductSerializer, responses={200: ProductSerializer})
    def partial_update(self, request: Request, pk: str) -> Response:
        product = self.get_object()
        data = ProductSerializer(product, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        product = services.save_product(
            organisation=self.ctx.organisation,
            instance=product,
            data=dict(data.validated_data),
            actor_id=self.ctx.user_id,
        )
        return Response(ProductSerializer(product).data)


class SupplierViewSet(
    TenantAPIMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet[Supplier],
):
    queryset = Supplier.objects.none()  # schema introspection
    serializer_class = SupplierSerializer
    pagination_class = SmallListPagination
    lookup_value_regex = UUID_LOOKUP
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": "inventory.supplier.manage",
        "retrieve": "inventory.supplier.manage",
        "create": "inventory.supplier.manage",
        "partial_update": "inventory.supplier.manage",
    }

    def get_queryset(self) -> QuerySet[Supplier]:
        return services.suppliers(include_inactive=True)

    @extend_schema(request=SupplierSerializer, responses={201: SupplierSerializer})
    def create(self, request: Request) -> Response:
        data = SupplierSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(
            SupplierSerializer(
                services.save_supplier(instance=None, data=dict(data.validated_data))
            ).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(request=SupplierSerializer, responses={200: SupplierSerializer})
    def partial_update(self, request: Request, pk: str) -> Response:
        supplier = self.get_object()
        data = SupplierSerializer(supplier, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        return Response(
            SupplierSerializer(
                services.save_supplier(instance=supplier, data=dict(data.validated_data))
            ).data
        )


# ------------------------------------------------------------------ stock
class StockListMixin(TenantAPIMixin):
    def _cost_context(self) -> dict[str, Any]:
        return {"can_see_cost": holds(self.ctx, "inventory.cost.view")}


class BatchViewSet(StockListMixin, mixins.ListModelMixin, viewsets.GenericViewSet[StockBatch]):
    queryset = StockBatch.objects.none()  # schema introspection
    serializer_class = BatchSerializer
    pagination_class = SmallListPagination
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {"list": AnyBranch("inventory.stock.view")}

    def get_queryset(self) -> QuerySet[StockBatch]:
        items = services.batches(branch_ids=permitted_branch_ids(self.ctx, "inventory.stock.view"))
        product = self.request.query_params.get("product")
        return (
            items.filter(product_id=product)
            if product and _is_uuid(product)
            else items.order_by("expiry_date")
        )

    def get_serializer_context(self) -> dict[str, Any]:
        return {**super().get_serializer_context(), **self._cost_context()}


class MovementViewSet(
    StockListMixin, mixins.ListModelMixin, viewsets.GenericViewSet[StockMovement]
):
    """The stock ledger, newest first."""

    queryset = StockMovement.objects.none()  # schema introspection
    serializer_class = MovementSerializer
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {"list": AnyBranch("inventory.stock.view")}

    def get_queryset(self) -> QuerySet[StockMovement]:
        items = services.movements(
            branch_ids=permitted_branch_ids(self.ctx, "inventory.stock.view")
        )
        product = self.request.query_params.get("product")
        return items.filter(product_id=product) if product and _is_uuid(product) else items

    def get_serializer_context(self) -> dict[str, Any]:
        return {**super().get_serializer_context(), **self._cost_context()}


class ReceiveView(TenantAPIView):
    required_permissions: ClassVar[dict[str, Any]] = {"post": AnyBranch("inventory.stock.receive")}

    @extend_schema(request=ReceiveSerializer, responses={201: BatchSerializer})
    def post(self, request: Request) -> Response:
        data = ReceiveSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        authorize(self.ctx, "inventory.stock.receive", branch_id=v["branch"].id)
        batch = stock.receive(user=_user(request), **v)
        return Response(
            BatchSerializer(
                batch, context={"can_see_cost": holds(self.ctx, "inventory.cost.view")}
            ).data,
            status=status.HTTP_201_CREATED,
        )


class WriteOffView(TenantAPIView):
    required_permissions: ClassVar[dict[str, Any]] = {"post": AnyBranch("inventory.stock.adjust")}

    @extend_schema(request=WriteOffSerializer, responses={201: MovementSerializer})
    def post(self, request: Request) -> Response:
        data = WriteOffSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        authorize(self.ctx, "inventory.stock.adjust", branch_id=v["batch"].branch_id)
        movement = stock.write_off(user=_user(request), **v)
        return Response(MovementSerializer(movement).data, status=status.HTTP_201_CREATED)


class CountView(TenantAPIView):
    required_permissions: ClassVar[dict[str, Any]] = {"post": AnyBranch("inventory.stock.adjust")}

    @extend_schema(request=CountSerializer, responses={200: None})
    def post(self, request: Request) -> Response:
        data = CountSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        authorize(self.ctx, "inventory.stock.adjust", branch_id=v["branch"].id)
        adjustment = stock.count(user=_user(request), **v)
        return Response(
            {
                "adjustment": str(adjustment),
                "on_hand": str(stock.on_hand(v["product"], v["branch"])),
            }
        )


class TransferView(TenantAPIView):
    required_permissions: ClassVar[dict[str, Any]] = {"post": AnyBranch("inventory.stock.adjust")}

    @extend_schema(request=TransferSerializer, responses={200: None})
    def post(self, request: Request) -> Response:
        data = TransferSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        authorize(self.ctx, "inventory.stock.adjust", branch_id=v["from_branch"].id)
        authorize(self.ctx, "inventory.stock.adjust", branch_id=v["to_branch"].id)
        moved = stock.transfer(
            user=_user(request),
            product=v["product"],
            source=v["from_branch"],
            destination=v["to_branch"],
            quantity=v["quantity"],
        )
        return Response(
            {"batches": len(moved), "quantity": str(sum((a.quantity for a in moved), Decimal(0)))}
        )


class AlertsView(TenantAPIView):
    required_permissions: ClassVar[dict[str, Any]] = {"get": AnyBranch("inventory.stock.view")}

    @extend_schema(
        parameters=[
            OpenApiParameter("branch", str, required=False),
            OpenApiParameter("days", int, required=False),
        ],
        responses={200: None},
    )
    def get(self, request: Request) -> Response:
        branch = _branch_param(request)
        authorize(self.ctx, "inventory.stock.view", branch_id=branch.id if branch else None)
        days = min(max(int(request.query_params.get("days", "90") or 90), 1), 365)
        found = services.alerts(
            branch=branch, days=days, today=local_date(branch or self.ctx.organisation)
        )
        return Response(
            {
                "low_stock": found.low_stock,
                "expiring": found.expiring,
                "expired": found.expired,
                "days": days,
            }
        )


class ValuationView(TenantAPIView):
    required_permissions: ClassVar[dict[str, Any]] = {"get": "inventory.cost.view"}

    @extend_schema(
        parameters=[OpenApiParameter("branch", str, required=False)], responses={200: None}
    )
    def get(self, request: Request) -> Response:
        branch = _branch_param(request)
        result = services.valuation(branch=branch)
        return Response(
            {
                "value_at_cost": str(result["value_at_cost"]),
                "currency": self.ctx.organisation.base_currency,
            }
        )


# ------------------------------------------------------------------ purchase orders
class PurchaseOrderViewSet(
    TenantAPIMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet[PurchaseOrder],
):
    queryset = PurchaseOrder.objects.none()  # schema introspection
    serializer_class = PurchaseOrderSerializer
    pagination_class = SmallListPagination
    lookup_value_regex = UUID_LOOKUP
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": "inventory.supplier.manage",
        "retrieve": "inventory.supplier.manage",
        "create": "inventory.supplier.manage",
        "order": "inventory.supplier.manage",
        "cancel": "inventory.supplier.manage",
        "receive": AnyBranch("inventory.stock.receive"),
    }

    def get_queryset(self) -> QuerySet[PurchaseOrder]:
        return services.purchase_orders()

    def get_serializer_context(self) -> dict[str, Any]:
        return {
            **super().get_serializer_context(),
            "can_see_cost": holds(self.ctx, "inventory.cost.view"),
        }

    @extend_schema(request=PurchaseOrderSerializer, responses={201: PurchaseOrderSerializer})
    def create(self, request: Request) -> Response:
        data = PurchaseOrderSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        order = services.create_purchase_order(
            organisation=self.ctx.organisation,
            supplier=v["supplier"],
            branch=v["branch"],
            lines=[
                {
                    "product": line["product"],
                    "quantity": line["quantity_ordered"],
                    "unit_cost": line["unit_cost"],
                }
                for line in v["lines"]
            ],
            user=_user(request),
            expected_date=v.get("expected_date"),
            notes=v.get("notes", ""),
        )
        return Response(
            PurchaseOrderSerializer(order, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(request=None, responses={200: PurchaseOrderSerializer})
    @action(detail=True, methods=["post"])
    def order(self, request: Request, pk: str) -> Response:
        order = services.mark_ordered(self.get_object(), user=_user(request))
        return Response(PurchaseOrderSerializer(order, context=self.get_serializer_context()).data)

    @extend_schema(request=ReceiptSerializer, responses={200: PurchaseOrderSerializer})
    @action(detail=True, methods=["post"])
    def receive(self, request: Request, pk: str) -> Response:
        order = self.get_object()
        authorize(self.ctx, "inventory.stock.receive", branch_id=order.branch_id)
        data = ReceiptSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        order = services.receive_purchase_order(
            order, receipts=data.validated_data["receipts"], user=_user(request)
        )
        return Response(
            PurchaseOrderSerializer(
                services.purchase_orders().get(pk=order.pk), context=self.get_serializer_context()
            ).data
        )

    @extend_schema(request=None, responses={200: PurchaseOrderSerializer})
    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk: str) -> Response:
        order = services.cancel_purchase_order(self.get_object(), user=_user(request))
        return Response(PurchaseOrderSerializer(order, context=self.get_serializer_context()).data)
