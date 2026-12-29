from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.access.public import AccessContext, holds
from apps.audit.public import record
from apps.encryption.public import blind_index
from apps.organisations.public import local_date, next_number
from common.exceptions import BusinessRuleViolation, ConflictError
from common.tenancy.models import assign_tenant

from ..models import Patient, PatientDraft
from ..permissions import CLINICAL_INFO_VIEW, PATIENT_VIEW_ALL
from ..policy import visible_patients
from .care import assign
from .consent import record_consent
from .directory import directory

EDITABLE = (
    "branch",
    "full_name",
    "sex",
    "date_of_birth",
    "birth_year",
    "status",
    "phone",
    "email",
    "preferred_language",
    "nin",
    "address",
    "directions",
    "next_of_kin_name",
    "next_of_kin_relationship",
    "next_of_kin_phone",
    "allergies",
)
PHONE_LABEL = "patient.phone"
NIN_LABEL = "patient.nin"
EARLIEST_BIRTH_YEAR = 1900


def _normalise_nin(nin: str) -> str:
    return "".join(nin.split()).upper()


# ------------------------------------------------------------------ reading
def list_patients(ctx: AccessContext) -> QuerySet[Patient]:
    """For lists: identity and contacts. Other encrypted columns are not loaded."""
    return directory(visible_patients(ctx))


def search_patients(
    ctx: AccessContext, *, query: str = "", phone: str = "", nin: str = ""
) -> QuerySet[Patient]:
    """Part of a name or number; phone and NIN match exactly."""
    patients = list_patients(ctx)
    if query:
        patients = patients.filter(Q(full_name__icontains=query) | Q(number__iexact=query))
    if phone:
        patients = patients.filter(phone_index=blind_index(phone, label=PHONE_LABEL))
    if nin:
        patients = patients.filter(nin_index=blind_index(_normalise_nin(nin), label=NIN_LABEL))
    return patients


# ------------------------------------------------------------------ writing
def _apply(patient: Patient, data: dict[str, Any]) -> list[str]:
    data = dict(data)
    if "nin" in data:
        data["nin"] = _normalise_nin(data["nin"])
    # Learning the exact date replaces the estimate, and the other way round.
    if data.get("date_of_birth"):
        data.setdefault("birth_year", None)
    elif data.get("birth_year"):
        data.setdefault("date_of_birth", None)
    changed = [f for f in EDITABLE if f in data and getattr(patient, f, None) != data[f]]
    for field in changed:
        setattr(patient, field, data[field])
    patient.phone_index = blind_index(patient.phone, label=PHONE_LABEL)
    patient.nin_index = blind_index(patient.nin, label=NIN_LABEL)
    return changed


def _check(patient: Patient, changed: list[str]) -> None:
    if (patient.date_of_birth is None) == (patient.birth_year is None):
        raise BusinessRuleViolation(
            _("Enter either the date of birth or an estimated birth year."),
            code="birth_required",
            field="date_of_birth",
        )
    today = local_date(patient.branch)
    if patient.date_of_birth and not (
        patient.date_of_birth.year >= EARLIEST_BIRTH_YEAR and patient.date_of_birth <= today
    ):
        raise BusinessRuleViolation(
            _("Check the date of birth."), code="invalid_birth", field="date_of_birth"
        )
    if patient.birth_year and not EARLIEST_BIRTH_YEAR <= patient.birth_year <= today.year:
        raise BusinessRuleViolation(
            _("Check the birth year."), code="invalid_birth", field="birth_year"
        )
    if "branch" in changed and not patient.branch.is_active:
        raise BusinessRuleViolation(
            _("This branch is inactive."), code="branch_inactive", field="branch"
        )
    if (
        patient.nin_index
        and Patient.objects.filter(nin_index=patient.nin_index).exclude(pk=patient.pk).exists()
    ):
        raise ConflictError(
            _("A patient with this NIN is already registered."), code="duplicate_nin"
        )


def _replayed(ctx: AccessContext, client_reference: UUID | None) -> Patient | None:
    if client_reference is None:
        return None
    existing = Patient.objects.filter(client_reference=client_reference).first()
    if existing is not None and existing.created_by_id != ctx.user_id:
        raise ConflictError(_("This reference is already used."), code="reference_in_use")
    return existing


@transaction.atomic
def register_patient(
    ctx: AccessContext,
    *,
    data: dict[str, Any],
    consent: dict[str, Any],
    client_reference: UUID | None = None,
) -> tuple[Patient, bool]:
    """Register a patient with their consent; returns ``(patient, created)``.

    Repeating a ``client_reference`` returns the patient registered the first time, so a
    phone that lost its connection can safely send the request again.
    """
    if not consent["granted"]:
        raise BusinessRuleViolation(
            _("A patient can be registered only with their consent."),
            code="consent_required",
            field="consent",
        )
    if (existing := _replayed(ctx, client_reference)) is not None:
        return existing, False
    # Holds the organisation's sequence row until commit, so registrations run one at a
    # time from here and the checks below cannot race.
    number = next_number("patient", prefix="PT", period=str(timezone.now().year))
    if (existing := _replayed(ctx, client_reference)) is not None:
        return existing, False
    patient = Patient(number=number, client_reference=client_reference, created_by=ctx.user)
    changed = _apply(patient, data)
    _check(patient, changed)
    assign_tenant(patient)
    patient.full_clean()
    patient.save()
    record_consent(ctx, patient, consent)
    PatientDraft.objects.filter(user=ctx.user).delete()
    if ctx.membership and not holds(ctx, PATIENT_VIEW_ALL, branch_id=patient.branch_id):
        assign(ctx, patient, staff=ctx.membership)  # or they could not open it again
    record(
        "healthcare.patient_registered",
        organisation_id=ctx.organisation_id,
        actor_id=ctx.user_id,
        resource_type="patient",
        resource_id=patient.id,
    )
    return patient, True


def _without_overwriting(
    ctx: AccessContext, patient: Patient, data: dict[str, Any]
) -> dict[str, Any]:
    """Someone who may not read the clinical information can only add to it."""
    if "allergies" not in data or holds(ctx, CLINICAL_INFO_VIEW, branch_id=patient.branch_id):
        return data
    added = data["allergies"].strip()
    data = {k: v for k, v in data.items() if k != "allergies"}
    if added:
        data["allergies"] = f"{patient.allergies}\n{added}" if patient.allergies else added
    return data


@transaction.atomic
def update_patient(ctx: AccessContext, patient: Patient, data: dict[str, Any]) -> Patient:
    patient = Patient.objects.select_for_update().get(pk=patient.pk)
    changed = _apply(patient, _without_overwriting(ctx, patient, data))
    if not changed:
        return patient
    _check(patient, changed)
    patient.full_clean()
    patient.save()
    _record_update(ctx, patient, changed)
    return patient


@transaction.atomic
def set_sensitive_flags(ctx: AccessContext, patient: Patient, flags: list[str]) -> Patient:
    patient = Patient.objects.select_for_update().get(pk=patient.pk)
    patient.sensitive_flags = sorted(set(flags))
    patient.save(update_fields=["sensitive_flags", "updated_at"])
    _record_update(ctx, patient, ["sensitive_flags"])
    return patient


def _record_update(ctx: AccessContext, patient: Patient, fields: list[str]) -> None:
    record(
        "healthcare.patient_updated",
        organisation_id=ctx.organisation_id,
        actor_id=ctx.user_id,
        resource_type="patient",
        resource_id=patient.id,
        metadata={"fields": fields},  # names only, never the values
    )
