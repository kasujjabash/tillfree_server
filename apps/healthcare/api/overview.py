from typing import Any, ClassVar

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.public import AnyBranch, TenantAPIView, authorize, permitted_branch_ids

from .. import permissions as perms
from ..industry import APPOINTMENTS
from ..services import overview


class OverviewQuerySerializer(serializers.Serializer[Any]):
    branch = serializers.UUIDField(required=False)


class OverviewView(TenantAPIView):
    """Totals for the dashboard: patients, today's appointments and completed visits. Never
    names or records, so it opens without two-step verification."""

    required_permissions: ClassVar[dict[str, Any]] = {"get": AnyBranch(perms.OVERVIEW_VIEW)}

    @extend_schema(parameters=[OverviewQuerySerializer], responses={200: None})
    def get(self, request: Request) -> Response:
        query = OverviewQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        branch_ids = permitted_branch_ids(self.ctx, perms.OVERVIEW_VIEW)
        if branch := query.validated_data.get("branch"):
            authorize(self.ctx, perms.OVERVIEW_VIEW, branch_id=branch)
            branch_ids = {branch}
        return Response(
            overview.overview(
                self.ctx.organisation,
                branch_ids=branch_ids,
                with_appointments=self.ctx.entitlements.has_feature(APPOINTMENTS),
            )
        )
