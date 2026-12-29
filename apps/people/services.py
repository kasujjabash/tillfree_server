from datetime import date
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from apps.access.public import Membership
from apps.audit.public import record
from common.crypto import decrypt, encrypt
from common.exceptions import BusinessRuleViolation, ConflictError
from common.tenancy.models import assign_tenant

from .models import StaffProfile

WORK_FIELDS = (
    "employee_number",
    "job_title",
    "branch",
    "employment_type",
    "status",
    "start_date",
    "end_date",
    "work_phone",
    "emergency_contact_name",
)
PERSONAL_FIELDS = ("date_of_birth", "national_id", "emergency_contact_phone")


def personal_details(profile: StaffProfile) -> dict[str, Any]:
    def read(value: str) -> str | None:
        return decrypt(value) if value else None

    dob = read(profile.date_of_birth_encrypted)
    return {
        "date_of_birth": date.fromisoformat(dob) if dob else None,
        "national_id": read(profile.national_id_encrypted),
        "emergency_contact_phone": read(profile.emergency_contact_phone_encrypted),
    }


def _set_personal(profile: StaffProfile, changes: dict[str, Any]) -> list[str]:
    changed = []
    for field in PERSONAL_FIELDS:
        if field not in changes:
            continue
        value = changes[field]
        stored = (
            encrypt(value.isoformat() if isinstance(value, date) else str(value)) if value else ""
        )
        setattr(profile, f"{field}_encrypted", stored)
        changed.append(field)
    return changed


def list_profiles(*, branch_ids: set[UUID] | None = None) -> QuerySet[StaffProfile]:
    profiles = StaffProfile.objects.select_related("membership__user", "branch").order_by(
        "membership__user__full_name"
    )
    return profiles.filter(branch_id__in=branch_ids) if branch_ids is not None else profiles


def get_profile(profile_id: UUID | str) -> StaffProfile | None:
    return list_profiles().filter(pk=profile_id).first()


@transaction.atomic
def create_profile(
    *, membership: Membership, data: dict[str, Any], actor_id: UUID, personal_allowed: bool
) -> StaffProfile:
    if StaffProfile.objects.filter(membership=membership).exists():
        raise ConflictError(_("This member already has a staff profile."), code="profile_exists")
    profile = StaffProfile(membership=membership)
    return _save(
        profile, data, actor_id=actor_id, personal_allowed=personal_allowed, action="staff.created"
    )


@transaction.atomic
def update_profile(
    profile: StaffProfile, data: dict[str, Any], *, actor_id: UUID, personal_allowed: bool
) -> StaffProfile:
    return _save(
        profile, data, actor_id=actor_id, personal_allowed=personal_allowed, action="staff.updated"
    )


def _save(
    profile: StaffProfile,
    data: dict[str, Any],
    *,
    actor_id: UUID,
    personal_allowed: bool,
    action: str,
) -> StaffProfile:
    if not personal_allowed and any(field in data for field in PERSONAL_FIELDS):
        raise BusinessRuleViolation(
            _("You may not change personal details."), code="personal_details_forbidden"
        )
    changed = [f for f in WORK_FIELDS if f in data]
    for field in changed:
        setattr(profile, field, data[field])
    changed += _set_personal(profile, data)
    assign_tenant(profile)
    profile.full_clean(exclude=["membership"])
    profile.save()
    record(
        action,
        organisation_id=profile.organisation_id,
        actor_id=actor_id,
        resource_type="staff_profile",
        resource_id=profile.id,
        metadata={"fields": changed},  # names only, never the values
    )
    return profile
