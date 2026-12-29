"""The industries Tillfree offers, collected from every app's ``industry.py``.

What an organisation chose lives on the organisation (``industries`` and ``modules``).
``narrow`` turns that choice into the modules it may use.
"""

from collections.abc import Iterable
from importlib import import_module

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _

from common.exceptions import BusinessRuleViolation
from common.industries import IndustryDef

_industries: dict[str, IndustryDef] = {}

GENERAL_TYPES = (
    ("private_company", "Private company"),
    ("nonprofit", "Non-profit organisation"),
    ("government", "Government body"),
    ("other", "Other"),
)


def load() -> None:
    """Called once from SubscriptionsConfig.ready()."""
    _industries.clear()
    found: list[IndustryDef] = []
    for config in apps.get_app_configs():
        try:
            declared = import_module(f"{config.name}.industry")
        except ModuleNotFoundError as exc:
            if exc.name == f"{config.name}.industry":
                continue
            raise
        found.extend(declared.INDUSTRIES)
    for industry in sorted(found, key=lambda i: i.order):
        if industry.key in _industries:
            raise ImproperlyConfigured(f"Industry {industry.key} is declared twice.")
        if any(not m.code.startswith(f"{industry.key}.") for m in industry.modules):
            raise ImproperlyConfigured(f"Modules of {industry.key} must start with its key.")
        _industries[industry.key] = industry


def industries() -> list[IndustryDef]:
    return list(_industries.values())


def chosen(keys: Iterable[str]) -> list[IndustryDef]:
    wanted = set(keys)
    return [i for i in _industries.values() if i.key in wanted]


def organisation_types() -> list[dict[str, str | None]]:
    """``industry`` is the one to suggest on the next screen."""
    items: list[dict[str, str | None]] = [
        {"key": key, "name": name, "industry": industry.key}
        for industry in _industries.values()
        for key, name in industry.organisation_types
    ]
    return items + [{"key": k, "name": n, "industry": None} for k, n in GENERAL_TYPES]


def validate_organisation_type(value: str) -> None:
    if value and value not in {t["key"] for t in organisation_types()}:
        raise BusinessRuleViolation(
            _("Choose an organisation type from the list."),
            code="unknown_organisation_type",
            field="organisation_type",
        )


def active_features(industry_keys: Iterable[str], selected: Iterable[str]) -> frozenset[str]:
    """The chosen modules that count: their industry is on, and required ones always are."""
    picked = set(selected)
    return frozenset(
        m.code for i in chosen(industry_keys) for m in i.modules if m.required or m.code in picked
    )


def narrow(
    modules: Iterable[str], industry_keys: Iterable[str], features: frozenset[str]
) -> frozenset[str]:
    """Limit the plan's modules to what the organisation chose.

    Before an industry is chosen the shared modules are available and no industry is.
    """
    own = {i.module for i in _industries.values() if i.module}
    picked = chosen(industry_keys)
    if not picked:
        return frozenset(modules) - own
    managed = own.union(
        *(i.uses for i in _industries.values()),
        *(m.uses for i in _industries.values() for m in i.modules),
    )
    kept = {i.module for i in picked}.union(
        *(i.uses for i in picked),
        *(m.uses for i in picked for m in i.modules if m.code in features),
    )
    return frozenset(m for m in modules if m not in managed or m in kept)
