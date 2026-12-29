"""Customers of the organisation (people or businesses it sells to or serves)."""

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from common.tenancy.models import TenantModel
from common.validators import validate_country_code, validate_e164_phone


class Customer(TenantModel):
    class Kind(models.TextChoices):
        PERSON = "person", _("Person")
        BUSINESS = "business", _("Business")

    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.PERSON)
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=16, blank=True, validators=[validate_e164_phone])
    email = models.EmailField(blank=True)
    tax_number = models.CharField(max_length=50, blank=True)
    address_line1 = models.CharField(max_length=200, blank=True)
    locality = models.CharField(max_length=100, blank=True)
    region = models.CharField(max_length=100, blank=True)
    country_code = models.CharField(max_length=2, blank=True, validators=[validate_country_code])
    notes = models.TextField(max_length=2000, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        db_table = "customers_customer"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation", "phone"],
                condition=~models.Q(phone=""),
                name="customers_phone_unique",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["organisation", "name"], name="customers_name_idx"),
        ]

    def __str__(self) -> str:
        return self.name
