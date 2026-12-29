"""One account per role in a demo organisation, for development only."""

from typing import Any

import pyotp
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.access import registry
from apps.access.models import Membership, RoleAssignment
from apps.access.selectors import my_memberships
from apps.access.services.onboarding import create_organisation
from apps.identity.public import User, ensure_demo_user
from apps.organisations.public import (
    Organisation,
    complete_onboarding,
    create_branch,
    get_settings,
    list_branches,
)
from apps.subscriptions.public import choose_modules, entitlements_for
from common.permissions import Sensitivity
from common.tenancy.context import tenant_context, user_context

DETAILS = {
    "name": "Tillfree Demo Clinic",
    "country_code": "UG",
    "organisation_type": "private_healthcare_provider",
    "size": "11-50",
    "contact_email": "clinic@demo.tillfree.test",
    "contact_phone": "+256414230118",
}


def _needs_two_steps(template_key: str) -> bool:
    return any(
        registry.get_permission(code).sensitivity == Sensitivity.CLINICAL
        for code in registry.template_permissions(template_key)
    )


class Command(BaseCommand):
    help = "Create (or reset) the demo organisation and one user for every role."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--password", required=True, help="Shared by all demo users.")
        parser.add_argument(
            "--totp-secret", required=True, help="Authenticator key of users who see patients."
        )
        parser.add_argument("--industry", default="healthcare")

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError("Demo users can only be created in development.")
        try:
            pyotp.TOTP(options["totp_secret"]).now()
        except ValueError as exc:
            raise CommandError("--totp-secret must be base32 (A-Z and 2-7).") from exc
        try:
            with transaction.atomic():
                self._create(options["password"], options["totp_secret"], options["industry"])
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc

    def _create(self, password: str, totp_secret: str, industry: str) -> None:
        owner = ensure_demo_user("owner", full_name="Demo Owner", password=password)
        organisation = self._organisation(owner, industry)
        self._report(owner, "Owner", two_steps=False)
        with tenant_context(organisation.id):
            modules = entitlements_for(organisation)
            for key in registry.template_keys():
                module = registry.template_module(key)
                if key == registry.OWNER or not modules.has_module(module):
                    continue
                label, two_steps = registry.template_name(key), _needs_two_steps(key)
                user = ensure_demo_user(
                    key.removeprefix(f"{module}_"),
                    full_name=f"Demo {label}",
                    password=password,
                    totp_secret=totp_secret if two_steps else None,
                )
                membership, _created = Membership.objects.get_or_create(user=user)
                if not RoleAssignment.objects.filter(membership=membership).exists():
                    RoleAssignment.objects.create(
                        membership=membership, template_key=key, granted_by=owner
                    )
                self._report(user, label, two_steps=two_steps)

    def _organisation(self, owner: User, industry: str) -> Organisation:
        with user_context(owner.id):
            memberships = my_memberships(owner)
        if memberships:
            return memberships[0].organisation
        organisation = create_organisation(owner, DETAILS)
        with tenant_context(organisation.id):
            choose_modules(
                organisation,
                entitlements_for(organisation),
                industries=[industry],
                actor_id=owner.id,
            )
            if not list_branches().exists():
                create_branch(organisation, {"name": "Kampala"}, actor_id=owner.id)
            complete_onboarding(get_settings(organisation.id), actor_id=owner.id)
        return organisation

    def _report(self, user: User, role: str, *, two_steps: bool) -> None:
        self.stdout.write(f"{user.email:42} {role:24} {'+ code' if two_steps else ''}".rstrip())
