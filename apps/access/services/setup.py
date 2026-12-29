"""Where an organisation is in onboarding, and what to do next."""

from typing import Any

from django.utils.translation import gettext as _

from apps.organisations.public import (
    active_branch_count,
    complete_onboarding,
    get_settings,
    list_departments,
    mark_next_step_done,
)
from apps.subscriptions.public import chosen
from common.exceptions import ConflictError, NotFoundError

from ..authorization import AccessContext
from ..models import Invitation, Membership

REVIEW_ROLES = "review_roles"


def _next_steps(ctx: AccessContext, ticked: list[str]) -> list[dict[str, Any]]:
    steps = [
        {
            "key": step.key,
            "title": step.title,
            "built": step.built,
            "done": step.key in ticked or bool(step.is_done and step.is_done()),
        }
        for industry in chosen(ctx.organisation.industries)
        for step in industry.next_steps
        if ctx.entitlements.has_feature(step.feature)
    ]
    return [
        *steps,
        {
            "key": REVIEW_ROLES,
            "title": _("Review role permissions"),
            "built": True,
            "done": REVIEW_ROLES in ticked,
        },
    ]


def status(ctx: AccessContext) -> dict[str, Any]:
    organisation, settings = ctx.organisation, get_settings(ctx.organisation_id)
    industries = chosen(organisation.industries)
    branches = active_branch_count()
    invited = Invitation.objects.exclude(status=Invitation.Status.REVOKED).count()
    details = (
        organisation.organisation_type,
        organisation.size,
        organisation.contact_email,
        organisation.contact_phone,
    )
    steps = [
        {"key": "organisation", "done": all(details), "optional": False},
        {"key": "industry", "done": bool(industries), "optional": False},
        {"key": "branches", "done": branches > 0, "optional": False},
        {"key": "modules", "done": bool(industries), "optional": False},
        {"key": "team", "done": invited > 0, "optional": True},
    ]
    current = next((s["key"] for s in steps if not s["done"] and not s["optional"]), None)
    return {
        "completed_at": settings.onboarding_completed_at,
        "current_step": current,
        "steps": steps,
        "summary": {
            "organisation_name": organisation.name,
            "industries": [i.name for i in industries],
            "branches": branches,
            "departments": list_departments().count(),
            "modules": len(ctx.entitlements.features),
            "invitations_sent": invited,
            "members": Membership.objects.filter(status=Membership.Status.ACTIVE).count(),
        },
        "next_steps": _next_steps(ctx, settings.next_steps_done),
    }


def complete(ctx: AccessContext) -> dict[str, Any]:
    state = status(ctx)
    if state["current_step"]:
        raise ConflictError(
            _("Finish this step first: %(step)s.") % {"step": state["current_step"]},
            code="onboarding_incomplete",
            field=state["current_step"],
        )
    complete_onboarding(get_settings(ctx.organisation_id), actor_id=ctx.user_id)
    return status(ctx)


def tick_next_step(ctx: AccessContext, key: str) -> dict[str, Any]:
    if key not in {s["key"] for s in status(ctx)["next_steps"]}:
        raise NotFoundError(_("Not found."))
    mark_next_step_done(get_settings(ctx.organisation_id), key)
    return status(ctx)
