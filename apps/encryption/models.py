"""One data-encryption key per organisation, stored only in wrapped (encrypted) form."""

from typing import ClassVar

from django.db import models

from common.tenancy.models import TenantModel


class DataKey(TenantModel):
    wrapped_key = models.TextField(editable=False)  # "<master key id>:<sealed key>"
    is_active = models.BooleanField(default=True)  # encrypts new data; old keys still decrypt

    class Meta:
        db_table = "encryption_datakey"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organisation"],
                condition=models.Q(is_active=True),
                name="encryption_one_active_key",
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)
