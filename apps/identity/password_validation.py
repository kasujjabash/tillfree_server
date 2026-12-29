from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from .models import User


class CompositionValidator:
    """At least one lower-case letter, one upper-case letter, and one number or symbol."""

    def validate(self, password: str, user: User | None = None) -> None:
        if not any(c.islower() for c in password) or not any(c.isupper() for c in password):
            raise ValidationError(
                _("Use upper and lower case letters."), code="password_needs_mixed_case"
            )
        if all(c.isalpha() or c.isspace() for c in password):
            raise ValidationError(
                _("Add a number or symbol."), code="password_needs_number_or_symbol"
            )

    def get_help_text(self) -> str:
        return _("Use upper and lower case letters, and a number or symbol.")
