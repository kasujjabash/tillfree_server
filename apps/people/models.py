"""Staff profiles: employment details for members of the organisation.

A profile extends a Membership (who has access) with who the person is at work. Personal
details are encrypted at rest and readable only with ``people.staff.view_personal``.
Payroll is out of scope here.
"""

from typing import ClassVar

from django.db import models
from django.utils.translation import gettext_lazy as _

from common.tenancy.models import TenantModel
from common.validators import validate_e164_phone


class StaffProfile(TenantModel):
    class EmploymentType(models.TextChoices):
        FULL_TIME = "full_time", _("Full time")
        PART_TIME = "part_time", _("Part time")
        CONTRACT = "contract", _("Contract")
        VOLUNTEER = "volunteer", _("Volunteer")

    class Status(models.TextChoices):
        ACTIVE = "active", _("Active")
        ON_LEAVE = "on_leave", _("On leave")
        ENDED = "ended", _("Employment ended")

    membership = models.OneToOneField(
        "access.Membership", on_delete=models.CASCADE, related_name="staff_profile"
    )
    employee_number = models.CharField(max_length=30, blank=True)
    job_title = models.CharField(max_length=100, blank=True)
    branch = models.ForeignKey(
        "organisations.Branch", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    employment_type = models.CharField(
        max_length=16, choices=EmploymentType.choices, default=EmploymentType.FULL_TIME
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    work_phone = models.CharField(max_length=16, blank=True, validators=[validate_e164_phone])
    # Personal details (sensitive): encrypted, shown only with people.staff.view_personal.
    date_of_birth_encrypted = models.TextField(blank=True)
    national_id_encrypted = models.TextField(blank=True)
    emergency_contact_name = models.CharField(max_length=150, blank=True)
    emergency_contact_phone_encrypted = models.TextField(blank=True)

    class Meta:
        db_table = "people_staffprofile"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "employee_number"],
                condition=~models.Q(employee_number=""),
                name="people_employee_number_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(end_date__isnull=True)
                | models.Q(start_date__isnull=True)
                | models.Q(end_date__gte=models.F("start_date")),
                name="people_dates_valid",
            ),
        ]

    def __str__(self) -> str:
        return self.job_title or str(self.membership_id)
