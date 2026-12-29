"""The customers domain's interface for other domains."""

from .models import Customer
from .services import get_customer

__all__ = ["Customer", "get_customer"]
