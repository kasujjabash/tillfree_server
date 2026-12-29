from typing import Any, ClassVar

from django.db.models import QuerySet
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.public import (
    AnyBranch,
    Membership,
    TenantAPIMixin,
    authorize,
    holds,
    permitted_branch_ids,
)
from apps.organisations.public import Branch
from common.api.fields import TenantRelatedField
from common.api.pagination import SmallListPagination
from common.exceptions import NotFoundError

from .. import services
from ..models import StaffProfile

UUID_LOOKUP = r"[0-9a-f-]{36}"
PERSONAL = "people.staff.view_personal"


class StaffSerializer(serializers.ModelSerializer[StaffProfile]):
    membership = TenantRelatedField(Membership)
    branch = TenantRelatedField(Branch, required=False, allow_null=True)
    full_name = serializers.CharField(source="membership.user.full_name", read_only=True)
    email = serializers.EmailField(source="membership.user.email", read_only=True)
    date_of_birth = serializers.DateField(required=False, allow_null=True, write_only=True)
    national_id = serializers.CharField(
        required=False, allow_blank=True, max_length=50, write_only=True
    )
    emergency_contact_phone = serializers.CharField(
        required=False, allow_blank=True, max_length=16, write_only=True
    )

    class Meta:
        model = StaffProfile
        fields = (
            "id",
            "membership",
            "full_name",
            "email",
            "employee_number",
            "job_title",
            "branch",
            "employment_type",
            "status",
            "start_date",
            "end_date",
            "work_phone",
            "emergency_contact_name",
            "date_of_birth",
            "national_id",
            "emergency_contact_phone",
            "created_at",
        )
        read_only_fields = ("id", "created_at")
        validators: ClassVar[list[Any]] = []

    def to_representation(self, instance: StaffProfile) -> dict[str, Any]:
        data = super().to_representation(instance)
        if self.context.get("personal"):
            details = services.personal_details(instance)
            data["personal"] = {k: (str(v) if v else None) for k, v in details.items()}
        return data


class StaffViewSet(
    TenantAPIMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet[StaffProfile],
):
    """Staff profiles. Personal details appear under ``personal`` only for holders of
    people.staff.view_personal."""

    queryset = StaffProfile.objects.none()  # schema introspection
    serializer_class = StaffSerializer
    pagination_class = SmallListPagination
    lookup_value_regex = UUID_LOOKUP
    filter_backends = ()
    required_permissions: ClassVar[dict[str, Any]] = {
        "list": AnyBranch("people.staff.view"),
        "retrieve": AnyBranch("people.staff.view"),
        "create": AnyBranch("people.staff.manage"),
        "partial_update": AnyBranch("people.staff.manage"),
    }

    def get_queryset(self) -> QuerySet[StaffProfile]:
        return services.list_profiles(
            branch_ids=permitted_branch_ids(self.ctx, "people.staff.view")
        )

    def get_serializer_context(self) -> dict[str, Any]:
        return {**super().get_serializer_context(), "personal": holds(self.ctx, PERSONAL)}

    def _authorize_branch(self, branch: Branch | None) -> None:
        authorize(self.ctx, "people.staff.manage", branch_id=branch.id if branch else None)

    @extend_schema(request=StaffSerializer, responses={201: StaffSerializer})
    def create(self, request: Request) -> Response:
        data = StaffSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = dict(data.validated_data)
        self._authorize_branch(v.get("branch"))
        profile = services.create_profile(
            membership=v.pop("membership"),
            data=v,
            actor_id=self.ctx.user_id,
            personal_allowed=holds(self.ctx, PERSONAL),
        )
        return Response(
            StaffSerializer(profile, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(request=StaffSerializer, responses={200: StaffSerializer})
    def partial_update(self, request: Request, pk: str) -> Response:
        profile = services.get_profile(pk)
        if profile is None:
            raise NotFoundError("Staff profile not found.")
        self._authorize_branch(profile.branch)
        data = StaffSerializer(profile, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        v = dict(data.validated_data)
        v.pop("membership", None)
        if "branch" in v:
            self._authorize_branch(v["branch"])
        profile = services.update_profile(
            profile, v, actor_id=self.ctx.user_id, personal_allowed=holds(self.ctx, PERSONAL)
        )
        return Response(StaffSerializer(profile, context=self.get_serializer_context()).data)
