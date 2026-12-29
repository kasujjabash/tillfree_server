"""The single place where "may this person do this?" is decided.

Scopes:
- organisation-wide: needs a grant that covers every branch (branch_id=None);
- a specific branch: a grant for every branch, or for that branch;
- anywhere: held on at least one grant (used as a gate before narrowing a list
  to the permitted branches with ``permitted_branch_ids``).

Design: docs/architecture/05-identity-and-access.md §6.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from django.utils.translation import gettext_lazy as _

from apps.identity.public import User
from apps.organisations.public import Organisation
from apps.subscriptions.public import Entitlements
from common.exceptions import PermissionDeniedError
from common.permissions import PermissionDef, Sensitivity

from . import registry
from .models import Membership, SupportAccessGrant


class MFARequired(PermissionDeniedError):
    default_code = "mfa_required"
    title = _("Two-step verification is required. Sign in again with your authenticator.")


class EmailCodeRequired(MFARequired):
    """The same check, for someone who may pass it with a code sent by email."""

    default_code = "email_code_required"
    title = _("Enter the code sent to your email address.")


class ModuleNotEnabled(PermissionDeniedError):
    default_code = "module_not_enabled"
    title = _("This module is not enabled for the organisation.")


@dataclass(frozen=True)
class Grant:
    permissions: frozenset[str]
    branch_id: UUID | None  # None = every branch
    template_key: str | None = None


@dataclass(frozen=True)
class AccessContext:
    """Who is acting, in which organisation, with which grants. Built once per request."""

    user: User
    organisation: Organisation
    grants: tuple[Grant, ...]
    entitlements: Entitlements
    amr: tuple[str, ...] = ()
    email_code: bool = False  # entered a code sent by email, still remembered
    session_id: UUID | None = None
    require_mfa: bool = False
    ip_address: str | None = None
    membership: Membership | None = None
    support_grant: SupportAccessGrant | None = None

    @property
    def organisation_id(self) -> UUID:
        return self.organisation.id

    @property
    def user_id(self) -> UUID:
        return self.user.id

    @property
    def mfa_satisfied(self) -> bool:
        return "otp" in self.amr or (self.email_code and self.may_use_email_code)

    @property
    def may_use_email_code(self) -> bool:
        """Staff may verify with a code sent by email. Owners control the whole
        organisation, and support staff reach many: they need an authenticator app."""
        return self.membership is not None and not self.is_owner and not self.is_support

    @property
    def is_owner(self) -> bool:
        return any(g.template_key == registry.OWNER for g in self.grants)

    @property
    def is_support(self) -> bool:
        return self.support_grant is not None


def second_step_needed(ctx: AccessContext) -> MFARequired:
    """The error to raise when ``ctx.mfa_satisfied`` is needed and missing."""
    if ctx.may_use_email_code:
        return EmailCodeRequired(_("Enter the code sent to your email address."))
    return MFARequired(
        _("Two-step verification is required. Turn it on and sign in again with your app.")
    )


def all_permissions(ctx: AccessContext) -> frozenset[str]:
    """Everything held anywhere (any branch)."""
    return frozenset().union(*(g.permissions for g in ctx.grants))


def organisation_wide_permissions(ctx: AccessContext) -> frozenset[str]:
    return frozenset().union(*(g.permissions for g in ctx.grants if g.branch_id is None))


def permissions_at_branch(ctx: AccessContext, branch_id: UUID) -> frozenset[str]:
    return frozenset().union(
        *(g.permissions for g in ctx.grants if g.branch_id is None or g.branch_id == branch_id)
    )


def holds(ctx: AccessContext, code: str, *, branch_id: UUID | None = None) -> bool:
    if branch_id is None:
        return code in organisation_wide_permissions(ctx)
    return code in permissions_at_branch(ctx, branch_id)


def holds_anywhere(ctx: AccessContext, code: str) -> bool:
    return code in all_permissions(ctx)


def permitted_branch_ids(ctx: AccessContext, code: str) -> set[UUID] | None:
    """None if permitted in every branch, else the set of branches where it is held."""
    if holds(ctx, code):
        return None
    return {g.branch_id for g in ctx.grants if g.branch_id and code in g.permissions}


def _is_switched_on(ctx: AccessContext, permission: PermissionDef) -> bool:
    entitlements = ctx.entitlements
    return entitlements.has_module(permission.module) and entitlements.has_feature(
        permission.feature
    )


def usable(ctx: AccessContext, codes: Iterable[str]) -> list[str]:
    """The codes whose module the organisation has switched on (what a dashboard shows)."""
    return sorted(c for c in codes if _is_switched_on(ctx, registry.get_permission(c)))


def _precheck(ctx: AccessContext, code: str) -> None:
    permission = registry.get_permission(code)
    if (
        ctx.require_mfa or permission.sensitivity == Sensitivity.CLINICAL
    ) and not ctx.mfa_satisfied:
        raise second_step_needed(ctx)
    if not _is_switched_on(ctx, permission):
        raise ModuleNotEnabled(_("This module is not enabled for the organisation."))


def authorize(ctx: AccessContext, code: str, *, branch_id: UUID | None = None) -> None:
    """Require ``code`` organisation-wide (branch_id=None) or at ``branch_id``."""
    _precheck(ctx, code)
    if holds(ctx, code, branch_id=branch_id):
        return
    if holds_anywhere(ctx, code):
        raise PermissionDeniedError(
            _("You do not have this permission for this branch."), code="branch_not_permitted"
        )
    raise PermissionDeniedError(_("You do not have permission to perform this action."))


def authorize_anywhere(ctx: AccessContext, code: str) -> None:
    """Require ``code`` in at least one branch; callers then narrow by branch."""
    _precheck(ctx, code)
    if not holds_anywhere(ctx, code):
        raise PermissionDeniedError(_("You do not have permission to perform this action."))


def can_grant(ctx: AccessContext, codes: Iterable[str], *, branch_id: UUID | None) -> bool:
    """Privilege-escalation guard: you may only hand out permissions you hold yourself,
    at the scope you are granting them."""
    wanted = set(codes)
    held = (
        organisation_wide_permissions(ctx)
        if branch_id is None
        else permissions_at_branch(ctx, branch_id)
    )
    return wanted <= held


def ensure_can_grant(ctx: AccessContext, codes: Iterable[str], *, branch_id: UUID | None) -> None:
    if not can_grant(ctx, codes, branch_id=branch_id):
        raise PermissionDeniedError(
            _("You cannot grant permissions you do not hold yourself."), code="cannot_grant"
        )


def _is_clinical(code: str) -> bool:
    return registry.get_permission(code).sensitivity == Sensitivity.CLINICAL


def ensure_can_grant_template(
    ctx: AccessContext, template_key: str, *, branch_id: UUID | None, to_self: bool = False
) -> None:
    """Like ``ensure_can_grant``, with one exception: an Owner may hand out the built-in
    clinical roles without holding them (someone has to appoint the first clinician). It
    never applies to themselves or to custom roles, and every Owner is told by email."""
    module = registry.template_module(template_key)
    if not ctx.entitlements.has_module(module):
        raise ModuleNotEnabled(_("This role belongs to a module that is not enabled."))
    _ensure_template_in_reach(ctx, template_key, branch_id=branch_id, to_self=to_self)


def ensure_can_revoke_template(
    ctx: AccessContext, template_key: str, *, branch_id: UUID | None
) -> None:
    """The same rule for taking a role away, also when its module was switched off."""
    _ensure_template_in_reach(ctx, template_key, branch_id=branch_id, to_self=False)


def _ensure_template_in_reach(
    ctx: AccessContext, template_key: str, *, branch_id: UUID | None, to_self: bool
) -> None:
    codes = registry.template_permissions(template_key)
    if ctx.is_owner and not to_self:
        codes = frozenset(c for c in codes if not _is_clinical(c))
    ensure_can_grant(ctx, codes, branch_id=branch_id)


def can_manage(ctx: AccessContext, grants: Iterable[Grant]) -> bool:
    """You may manage members whose permissions are a subset of yours. An Owner may also
    manage holders of the built-in clinical roles, which they can hand out."""
    held = all_permissions(ctx)
    return all(
        code in held or (ctx.is_owner and grant.template_key is not None and _is_clinical(code))
        for grant in grants
        for code in grant.permissions
    )
