from typing import Any
from uuid import UUID

from rest_framework.request import Request
from rest_framework.response import Response

from apps.access.public import TenantAPIMixin

UUID_LOOKUP = r"[0-9a-f-]{36}"


class PatientDataMixin(TenantAPIMixin):
    """Responses with patient data: never stored by a browser, proxy or service worker."""

    lookup_value_regex = UUID_LOOKUP

    def finalize_response(
        self, request: Request, response: Response, *args: Any, **kwargs: Any
    ) -> Response:
        final: Response = super().finalize_response(  # type: ignore[misc]
            request, response, *args, **kwargs
        )
        final["Cache-Control"] = "private, no-store"
        return final


def branch_id_of(data: dict[str, Any], fallback: UUID) -> UUID:
    branch = data.get("branch")
    return branch.id if branch is not None else fallback
