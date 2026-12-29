from typing import ClassVar

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.encryption.public import EncryptedTextField
from common.tenancy.models import TenantModel

from .patients import Patient


class Appointment(TenantModel):
    class Kind(models.TextChoices):
        CLINIC = "clinic", _("Clinic visit")
        HOME_VISIT = "home_visit", _("Home visit")
        BEDSIDE = "bedside", _("Bedside care")
        MOBILE_CLINIC = "mobile_clinic", _("Mobile clinic")

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", _("Scheduled")
        CONFIRMED = "confirmed", _("Confirmed")
        COMPLETED = "completed", _("Completed")
        CANCELLED = "cancelled", _("Cancelled")
        NO_SHOW = "no_show", _("Did not attend")

    OPEN = (Status.SCHEDULED, Status.CONFIRMED)

    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="appointments")
    branch = models.ForeignKey("organisations.Branch", on_delete=models.PROTECT, related_name="+")
    staff = models.ForeignKey(
        "access.Membership", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SCHEDULED)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    reason = EncryptedTextField(blank=True, default="")
    cancellation_reason = EncryptedTextField(blank=True, default="")
    client_reference = models.UUIDField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "healthcare_appointment"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="healthcare_appointment_times_valid",
            ),
            models.UniqueConstraint(
                fields=["organisation", "client_reference"],
                name="healthcare_appointment_reference_unique",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "starts_at"], name="hc_appt_start_idx"),
            models.Index(fields=["organisation", "staff", "starts_at"], name="hc_appt_staff_idx"),
            models.Index(fields=["patient", "starts_at"], name="hc_appt_patient_idx"),
        ]

    def __str__(self) -> str:
        return str(self.id)
