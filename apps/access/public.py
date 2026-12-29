"""The access domain's interface for other domains.

API modules of other domains use the tenant view base classes and the authorisation
functions; services use ``AccessContext`` as the actor description.
"""

from .api.base import AnyBranch, IsPlatformStaff, TenantAPIMixin, TenantAPIView
from .authorization import (
    AccessContext,
    authorize,
    authorize_anywhere,
    holds,
    permitted_branch_ids,
)
from .models import Membership
from .selectors import users_holding
from .services.invitations import seats_in_use

__all__ = [
    "AccessContext",
    "AnyBranch",
    "IsPlatformStaff",
    "Membership",
    "TenantAPIMixin",
    "TenantAPIView",
    "authorize",
    "authorize_anywhere",
    "holds",
    "permitted_branch_ids",
    "seats_in_use",
    "users_holding",
]
