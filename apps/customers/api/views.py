from typing import Any, ClassVar

from django.db.models import QuerySet
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.exceptions import NotAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.public import TenantAPIMixin
from apps.identity.public import User
from common.api.pagination import SmallListPagination

from .. import services
from ..models import Customer

UUID_LOOKUP = r"[0-9a-f-]{36}"


def _user(request: Request) -> User:
    if not isinstance(request.user, User):
        raise NotAuthenticated()
    return request.user


class CustomerSerializer(serializers.ModelSerializer[Customer]):
    class Meta:
        model = Customer
        fields = (
            "id",
            "kind",
            "name",
            "phone",
            "email",
            "tax_number",
            "address_line1",
            "locality",
            "region",
            "country_code",
            "notes",
            "is_active",
            "created_at",
        )
        read_only_fields = ("id", "created_at")
        validators: ClassVar[list[Any]] = []  # uniqueness checked by full_clean in the service
        extra_kwargs: ClassVar[dict[str, Any]] = {"phone": {"validators": []}}


@extend_schema(
    parameters=[
        OpenApiParameter("search", str, required=False, description="Name, phone or email"),
        OpenApiParameter("include_inactive", bool, required=False),
    ]
)
class CustomerViewSet(
    TenantAPIMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet[Customer],
):
    queryset = Customer.objects.none()  # schema introspection
    serializer_class = CustomerSerializer
    pagination_class = SmallListPagination
    lookup_value_regex = UUID_LOOKUP
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": "customers.customer.view",
        "retrieve": "customers.customer.view",
        "create": "customers.customer.manage",
        "partial_update": "customers.customer.manage",
    }

    def get_queryset(self) -> QuerySet[Customer]:
        params = self.request.query_params
        return services.search(
            params.get("search", ""),
            include_inactive=params.get("include_inactive") in ("1", "true"),
        )

    @extend_schema(request=CustomerSerializer, responses={201: CustomerSerializer})
    def create(self, request: Request) -> Response:
        data = CustomerSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        customer = services.save_customer(
            instance=None, data=dict(data.validated_data), actor=_user(request)
        )
        return Response(CustomerSerializer(customer).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=CustomerSerializer, responses={200: CustomerSerializer})
    def partial_update(self, request: Request, pk: str) -> Response:
        customer = self.get_object()
        data = CustomerSerializer(customer, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        customer = services.save_customer(
            instance=customer, data=dict(data.validated_data), actor=_user(request)
        )
        return Response(CustomerSerializer(customer).data)
