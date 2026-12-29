"""Reports and exports. Profit and cost figures need ``inventory.cost.view`` as well."""

from datetime import date
from typing import Any, ClassVar
from uuid import UUID

from django.db.models import QuerySet
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.exceptions import NotAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.public import (
    AnyBranch,
    TenantAPIMixin,
    TenantAPIView,
    authorize,
    authorize_anywhere,
    holds,
    permitted_branch_ids,
)
from apps.identity.public import User
from apps.organisations.public import Branch, local_date
from common.exceptions import PermissionDeniedError

from .. import overview, services
from ..models import ReportExport

RANGE_PARAMS = [
    OpenApiParameter("date_from", date, required=False, description="Business date; default today"),
    OpenApiParameter("date_to", date, required=False),
]
EXPORT_REQUIRES = {
    ReportExport.Kind.SALES_INVOICES: "finance.report.view",
    ReportExport.Kind.STOCK_LEVELS: "inventory.stock.view",
    ReportExport.Kind.CUSTOMERS: "customers.customer.view",
}


class RangeSerializer(serializers.Serializer[Any]):
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)


class ExportRequestSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=ReportExport.Kind.choices)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["kind"] == ReportExport.Kind.SALES_INVOICES and not (
            attrs.get("date_from") and attrs.get("date_to")
        ):
            raise serializers.ValidationError(
                "Sales exports need date_from and date_to.", code="required"
            )
        return attrs


class ExportSerializer(serializers.ModelSerializer[ReportExport]):
    class Meta:
        model = ReportExport
        fields = ("id", "kind", "params", "status", "file_id", "row_count", "error", "created_at")


def _user(request: Request) -> User:
    if not isinstance(request.user, User):
        raise NotAuthenticated()
    return request.user


class ReportMixin(TenantAPIMixin):
    def _range(self, request: Request) -> tuple[date, date]:
        data = RangeSerializer(data=request.query_params)
        data.is_valid(raise_exception=True)
        today = local_date(self.ctx.organisation)
        date_from = data.validated_data.get("date_from", today)
        return date_from, data.validated_data.get("date_to", date_from)


class SalesReportView(ReportMixin, TenantAPIView):
    """Sales, tax, voids, refunds and payments by method (profit with cost permission)."""

    required_permissions: ClassVar[dict[str, Any]] = {"get": AnyBranch("finance.report.view")}

    @extend_schema(parameters=RANGE_PARAMS, responses={200: None})
    def get(self, request: Request) -> Response:
        date_from, date_to = self._range(request)
        report = services.sales_report(
            date_from=date_from,
            date_to=date_to,
            branch_ids=permitted_branch_ids(self.ctx, "finance.report.view"),
            include_cost=holds(self.ctx, "inventory.cost.view"),
        )
        return Response({"currency": self.ctx.organisation.base_currency, **report})


class TopProductsView(ReportMixin, TenantAPIView):
    required_permissions: ClassVar[dict[str, Any]] = {"get": AnyBranch("finance.report.view")}

    @extend_schema(parameters=RANGE_PARAMS, responses={200: None})
    def get(self, request: Request) -> Response:
        date_from, date_to = self._range(request)
        rows = services.top_products(
            date_from=date_from,
            date_to=date_to,
            branch_ids=permitted_branch_ids(self.ctx, "finance.report.view"),
            include_cost=holds(self.ctx, "inventory.cost.view"),
        )
        return Response({"currency": self.ctx.organisation.base_currency, "products": rows})


class OverviewQuerySerializer(serializers.Serializer[Any]):
    branch = serializers.UUIDField(required=False)


class OverviewView(TenantAPIView):
    """Business dashboard. Any member may ask; each block is null without its permission:
    ``sales`` finance.report.view, ``receivables`` and ``recent_sales`` billing.invoice.view,
    ``stock`` inventory.stock.view."""

    required_permissions: ClassVar[dict[str, Any]] = {"get": None}

    def _reach(self, code: str, branch: UUID | None) -> overview.Reach:
        """The branches whose figures the member may see: None for all, empty for none."""
        try:
            if branch:
                authorize(self.ctx, code, branch_id=branch)
                return {branch}
            authorize_anywhere(self.ctx, code)
        except PermissionDeniedError:
            return set()
        return permitted_branch_ids(self.ctx, code)

    @extend_schema(parameters=[OverviewQuerySerializer], responses={200: None})
    def get(self, request: Request) -> Response:
        query = OverviewQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        branch = query.validated_data.get("branch")
        place = Branch.objects.filter(pk=branch).first() if branch else None
        return Response(
            {
                "currency": self.ctx.organisation.base_currency,
                **overview.overview(
                    today=local_date(place or self.ctx.organisation),
                    sales=self._reach("finance.report.view", branch),
                    invoices=self._reach("billing.invoice.view", branch),
                    stock=self._reach("inventory.stock.view", branch),
                ),
            }
        )


class ExportViewSet(
    TenantAPIMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet[ReportExport],
):
    """Background CSV exports. When ``status`` is ``ready``, download ``file_id`` via
    /files/{id}/download/. Exports are sensitive files visible to their requester."""

    queryset = ReportExport.objects.none()  # schema introspection
    serializer_class = ExportSerializer
    lookup_value_regex = r"[0-9a-f-]{36}"
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": "finance.export.create",
        "retrieve": "finance.export.create",
        "create": "finance.export.create",
    }

    def get_queryset(self) -> QuerySet[ReportExport]:
        return services.my_exports(self.ctx.user)

    @extend_schema(request=ExportRequestSerializer, responses={202: ExportSerializer})
    def create(self, request: Request) -> Response:
        data = ExportRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        authorize(self.ctx, EXPORT_REQUIRES[v["kind"]])  # exports cover every branch
        params = {k: str(v[k]) for k in ("date_from", "date_to") if v.get(k)}
        if "date_from" in params:
            services.check_range(v["date_from"], v["date_to"])
        export = services.request_export(kind=v["kind"], params=params, user=_user(request))
        return Response(ExportSerializer(export).data, status=status.HTTP_202_ACCEPTED)
