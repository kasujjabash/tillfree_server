from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Max, QuerySet
from django.utils.translation import gettext_lazy as _

from apps.access.public import AccessContext
from apps.audit.public import record
from common.exceptions import BusinessRuleViolation, ConflictError

from ..models import Consent, ConsentForm, Patient

STANDARD_TITLE = _("Keeping your health information")
STANDARD_BODY = _(
    "%(organisation)s keeps information about you so that we can care for you: your name, "
    "contacts, next of kin, visits and what you tell us about your health.\n\n"
    "Only our staff who need it for their work may see it, and we record who opens it.\n\n"
    "We do not share it with anyone else unless you agree or the law requires it.\n\n"
    "You may ask to see your information, have mistakes corrected, or change your mind at "
    "any time. Speak to any member of our staff."
)


def ensure_form(ctx: AccessContext) -> None:
    """Give an organisation without its own wording the standard one, so that nobody has to
    write a form before the first patient."""
    if ctx.is_support or ConsentForm.objects.exists():
        return
    body = str(STANDARD_BODY) % {"organisation": ctx.organisation.name}
    try:
        with transaction.atomic():
            ConsentForm.objects.create(version=1, title=str(STANDARD_TITLE), body=body)
    except IntegrityError:
        pass  # someone else opened the page at the same moment


def list_forms() -> QuerySet[ConsentForm]:
    """Newest first: the first one is the current wording."""
    return ConsentForm.objects.order_by("-version")


@transaction.atomic
def publish_form(ctx: AccessContext, *, title: str, body: str) -> ConsentForm:
    latest = ConsentForm.objects.aggregate(v=Max("version"))["v"] or 0
    try:
        with transaction.atomic():
            form = ConsentForm.objects.create(
                version=latest + 1, title=title, body=body, published_by=ctx.user
            )
    except IntegrityError as exc:
        raise ConflictError(
            _("Someone else has just published a new version."), code="consent_form_conflict"
        ) from exc
    record(
        "healthcare.consent_form_published",
        organisation_id=ctx.organisation_id,
        actor_id=ctx.user_id,
        resource_type="consent_form",
        resource_id=form.id,
        metadata={"version": form.version},
    )
    return form


def current_consent(patient_id: UUID) -> Consent | None:
    return (
        Consent.objects.filter(patient_id=patient_id).select_related("form").order_by("-id").first()
    )


def list_consents(patient: Patient) -> QuerySet[Consent]:
    return Consent.objects.filter(patient=patient).select_related("form", "recorded_by")


@transaction.atomic
def record_consent(ctx: AccessContext, patient: Patient, data: dict[str, Any]) -> Consent:
    """Record the decision against the wording the patient was actually shown."""
    if data["given_by"] == Consent.GivenBy.GUARDIAN and not data.get("guardian_name"):
        raise BusinessRuleViolation(
            _("Enter the name of the person who gave consent."),
            code="guardian_name_required",
            field="guardian_name",
        )
    # Decisions on one patient are ordered, so "the latest row" is unambiguous.
    Patient.objects.select_for_update().only("id").get(pk=patient.pk)
    consent = Consent.objects.create(patient=patient, recorded_by=ctx.user, **data)
    record(
        "healthcare.consent_given" if consent.granted else "healthcare.consent_withdrawn",
        organisation_id=ctx.organisation_id,
        actor_id=ctx.user_id,
        resource_type="patient",
        resource_id=patient.id,
        metadata={"consent_id": str(consent.id), "form_version": consent.form.version},
    )
    return consent
