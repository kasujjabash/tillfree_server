"""Inviting many people at once. Every row succeeds or fails on its own."""

import csv
import io
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from apps.organisations.public import list_branches
from common.exceptions import BusinessRuleViolation, DomainError

from .. import registry, selectors
from ..authorization import AccessContext
from ..models import Invitation
from .invitations import create_invitation

MAX_ROWS = 100


@dataclass(frozen=True)
class RowResult:
    row: int  # 1 = the first person
    email: str
    invitation: Invitation | None = None
    code: str = ""
    detail: str = ""
    field: str | None = None


def invite_one(ctx: AccessContext, row: int, person: dict[str, Any]) -> RowResult:
    try:
        # A savepoint: a failed row leaves nothing behind and sends no email.
        with transaction.atomic():
            invitation = create_invitation(ctx, **person)
    except DomainError as exc:
        return RowResult(row, person["email"], None, exc.code, str(exc.message), exc.field)
    return RowResult(row, invitation.email, invitation)


def _match(name: str, options: dict[str, Any]) -> Any:
    return options.get(" ".join(name.lower().split()))


def read_csv(text: str) -> list[dict[str, Any]]:
    """Rows shaped like the JSON form. ``role`` is a role's name or key, ``branch`` a branch
    name or empty. A name that is not found becomes an ``error`` on that row."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    headers = [(h or "").strip().lower() for h in reader.fieldnames or []]
    if not {"email", "role"} <= set(headers):
        raise BusinessRuleViolation(
            _("The first line must name the columns: name, email, role, branch."),
            code="invalid_csv",
            field="csv",
        )
    reader.fieldnames = headers
    templates = {
        label.lower(): key
        for key in registry.template_keys()
        for label in (key, registry.template_name(key))
    }
    roles = {" ".join(r.name.lower().split()): r.id for r in selectors.list_roles()}
    branches = {" ".join(b.name.lower().split()): b.id for b in list_branches()}
    people: list[dict[str, Any]] = []
    try:
        for line in reader:
            cells = {k: (v or "").strip() for k, v in line.items() if isinstance(v, str | None)}
            if not any(cells.values()):
                continue
            if len(people) == MAX_ROWS:
                raise BusinessRuleViolation(
                    _("Invite at most %(max)s people at a time.") % {"max": MAX_ROWS},
                    code="too_many_rows",
                    field="csv",
                )
            person: dict[str, Any] = {
                "email": cells.get("email", ""),
                "full_name": cells.get("name", ""),
            }
            template_key = _match(cells.get("role", ""), templates)
            role_id = _match(cells.get("role", ""), roles)
            branch_name = cells.get("branch", "")
            if template_key:
                person["template_key"] = template_key
            elif role_id:
                person["role"] = str(role_id)
            else:
                person["error"] = ("role", "unknown_role", _("There is no role with this name."))
            if branch_name:
                branch_id = _match(branch_name, branches)
                if branch_id is None:
                    person["error"] = (
                        "branch",
                        "unknown_branch",
                        _("There is no branch with this name."),
                    )
                else:
                    person["branch"] = str(branch_id)
            people.append(person)
    except csv.Error as exc:
        raise BusinessRuleViolation(
            _("The file is not a valid CSV."), code="invalid_csv", field="csv"
        ) from exc
    if not people:
        raise BusinessRuleViolation(_("The file is empty."), code="invalid_csv", field="csv")
    return people
