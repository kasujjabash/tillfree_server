"""Patients, their consent, who cares for them and who opened their record.

Names, sex and birth details are readable columns so staff can find people. Everything
else that identifies or describes a patient is encrypted with the organisation's key.
"""

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.encryption.public import EncryptedListField, EncryptedTextField
from common.tenancy.models import TenantModel


class Patient(TenantModel):
    class Sex(models.TextChoices):
        FEMALE = "female", _("Female")
        MALE = "male", _("Male")
        OTHER = "other", _("Other")
        INTERSEX = "intersex", _("Intersex")
        UNKNOWN = "unknown", _("Unknown")

    class Status(models.TextChoices):
        ACTIVE = "active", _("Active")
        ARCHIVED = "archived", _("Archived")
        DECEASED = "deceased", _("Deceased")

    class SensitiveFlag(models.TextChoices):
        HIV = "hiv", _("HIV")
        MENTAL_HEALTH = "mental_health", _("Mental health")
        REPRODUCTIVE_HEALTH = "reproductive_health", _("Reproductive health")

    number = models.CharField(max_length=30)
    branch = models.ForeignKey("organisations.Branch", on_delete=models.PROTECT, related_name="+")
    full_name = models.CharField(max_length=200)
    sex = models.CharField(max_length=10, choices=Sex.choices)
    # Exactly one of the two: many patients know only their approximate age.
    date_of_birth = models.DateField(null=True, blank=True)
    birth_year = models.PositiveSmallIntegerField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)

    phone = EncryptedTextField(blank=True, default="")
    phone_index = models.CharField(max_length=64, blank=True, editable=False)
    email = EncryptedTextField(blank=True, default="")
    preferred_language = EncryptedTextField(blank=True, default="")
    nin = EncryptedTextField(blank=True, default="")
    nin_index = models.CharField(max_length=64, blank=True, editable=False)
    address = EncryptedTextField(blank=True, default="")
    directions = EncryptedTextField(blank=True, default="")
    next_of_kin_name = EncryptedTextField(blank=True, default="")
    next_of_kin_relationship = EncryptedTextField(blank=True, default="")
    next_of_kin_phone = EncryptedTextField(blank=True, default="")
    # "Relevant clinical information": allergies, mobility needs and the like.
    allergies = EncryptedTextField(blank=True, default="")
    sensitive_flags = EncryptedListField(blank=True, default=list)

    client_reference = models.UUIDField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "healthcare_patient"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "number"], name="healthcare_patient_number_unique"
            ),
            models.UniqueConstraint(
                fields=["organisation", "nin_index"],
                condition=~models.Q(nin_index=""),
                name="healthcare_patient_nin_unique",
            ),
            models.UniqueConstraint(
                fields=["organisation", "client_reference"],
                name="healthcare_patient_reference_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(date_of_birth__isnull=False, birth_year__isnull=True)
                | models.Q(date_of_birth__isnull=True, birth_year__isnull=False),
                name="healthcare_patient_one_birth_value",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "branch", "-id"], name="hc_patient_branch_idx"),
            models.Index(fields=["organisation", "phone_index"], name="hc_patient_phone_idx"),
        ]

    def __str__(self) -> str:
        return self.number  # never the name: this string ends up in logs


class ConsentForm(TenantModel):
    """The organisation's consent wording. A change is a new version; old ones never change."""

    version = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    body = models.TextField(max_length=20000)
    # Empty for the standard wording, which nobody in the organisation wrote.
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        db_table = "healthcare_consentform"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "version"], name="healthcare_consentform_version_unique"
            ),
        ]

    def __str__(self) -> str:
        return f"v{self.version}"


class Consent(TenantModel):
    """One consent decision (given or withdrawn). Append-only: the latest row applies."""

    class Method(models.TextChoices):
        WRITTEN = "written", _("Written")
        VERBAL = "verbal", _("Verbal")
        THUMBPRINT = "thumbprint", _("Thumbprint")

    class GivenBy(models.TextChoices):
        PATIENT = "patient", _("Patient")
        GUARDIAN = "guardian", _("Parent, guardian or representative")

    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="consents")
    form = models.ForeignKey(ConsentForm, on_delete=models.PROTECT, related_name="+")
    granted = models.BooleanField()
    method = models.CharField(max_length=12, choices=Method.choices)
    given_by = models.CharField(max_length=10, choices=GivenBy.choices, default=GivenBy.PATIENT)
    guardian_name = EncryptedTextField(blank=True, default="")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "healthcare_consent"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "patient", "-id"], name="hc_consent_patient_idx"),
        ]

    def __str__(self) -> str:
        return str(self.id)


class CareAssignment(TenantModel):
    """Lets one member of staff see one patient, until ``active_until`` (empty = open-ended)."""

    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="care_team")
    staff = models.ForeignKey("access.Membership", on_delete=models.PROTECT, related_name="+")
    active_until = models.DateTimeField(null=True, blank=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "healthcare_careassignment"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["patient", "staff"],
                condition=models.Q(active_until__isnull=True),
                name="healthcare_careassignment_one_open",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "staff", "patient"], name="hc_care_staff_idx"),
        ]

    def __str__(self) -> str:
        return str(self.id)


class PatientAccessLog(TenantModel):
    """Who saw what about which patient. Append-only at the database level."""

    class Action(models.TextChoices):
        LIST = "list", _("Shown in a list")
        VIEW = "view", _("Opened")
        UPDATE = "update", _("Changed")

    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    resource = models.CharField(max_length=40)
    action = models.CharField(max_length=10, choices=Action.choices)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    at = models.DateTimeField(default=timezone.now, db_default=Now())

    class Meta:
        db_table = "healthcare_patientaccesslog"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "patient", "-id"], name="hc_log_patient_idx"),
        ]

    def __str__(self) -> str:
        return str(self.id)


class PatientDocument(TenantModel):
    """A letter, result or card kept with a patient. The bytes are in ``apps.documents``."""

    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="documents")
    file = models.OneToOneField("documents.FileObject", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "healthcare_patientdocument"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "patient", "-id"], name="hc_doc_patient_idx"),
        ]

    def __str__(self) -> str:
        return str(self.id)


class PatientDraft(TenantModel):
    """One member's unfinished registration, encrypted, forgotten after a week."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    data = EncryptedTextField(blank=True, default="")

    class Meta:
        db_table = "healthcare_patientdraft"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "user"], name="healthcare_patientdraft_one_each"
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)
