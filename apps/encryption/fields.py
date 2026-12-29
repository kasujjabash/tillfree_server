"""Model fields that are plaintext in Python and encrypted in the database.

They cannot be filtered on (only ``isnull``): store a ``blind_index`` next to a value that
must be searchable. Reading or writing needs an active tenant context.
"""

import json
from typing import Any

from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper

from .services import decrypt_value, encrypt_value


class EncryptedTextField(models.TextField):
    @property
    def _label(self) -> str:
        return f"{self.model._meta.db_table}.{self.column}"

    def _serialise(self, value: Any) -> str:
        return str(value) if value else ""

    def _deserialise(self, text: str) -> Any:
        return text

    def get_db_prep_save(self, value: Any, connection: BaseDatabaseWrapper) -> Any:
        text = self._serialise(value)
        return encrypt_value(text, label=self._label) if text else ""

    def from_db_value(self, value: str | None, _expression: Any, _connection: Any) -> Any:
        return self._deserialise(decrypt_value(value, label=self._label) if value else "")

    def get_lookup(self, lookup_name: str) -> Any:
        return super().get_lookup(lookup_name) if lookup_name == "isnull" else None


class EncryptedListField(EncryptedTextField):
    """A list of short strings, encrypted as one value."""

    def to_python(self, value: Any) -> Any:
        return value

    def _serialise(self, value: Any) -> str:
        return json.dumps(value) if value else ""

    def _deserialise(self, text: str) -> Any:
        return json.loads(text) if text else []
