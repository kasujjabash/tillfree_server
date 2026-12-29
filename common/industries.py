"""Industry declarations: what an organisation can choose to run on Tillfree.

An industry app declares itself in ``<app>/industry.py``::

    INDUSTRIES = [IndustryDef(key="healthcare", ...)]

The subscriptions domain collects them (apps/subscriptions/catalogue.py). The shared
platform never names an industry in its own logic, so adding one is a new app.
"""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class ModuleDef:
    """A part of an industry that an organisation switches on or off."""

    code: str  # "<industry>.<name>", named by PermissionDef.feature
    name: str
    description: str = ""
    required: bool = False  # always on while the industry is chosen
    default: bool = True  # on when the industry is first chosen
    built: bool = True  # False: can be chosen, but its screens and API come later
    uses: tuple[str, ...] = ()  # shared modules that are available only with this one


@dataclass(frozen=True)
class NextStepDef:
    """A suggestion on the "Your workspace is ready" screen."""

    key: str
    title: str
    feature: str | None = None  # shown only when this module is on
    built: bool = True
    is_done: Callable[[], bool] | None = None  # None: done once someone ticks it


@dataclass(frozen=True)
class IndustryDef:
    key: str
    name: str
    description: str
    available: bool = True
    order: int = 100  # position on the "choose your operating environment" screen
    module: str = ""  # the app whose permissions belong to this industry
    uses: tuple[str, ...] = ()  # shared modules that always come with it
    modules: tuple[ModuleDef, ...] = ()
    organisation_types: tuple[tuple[str, str], ...] = ()  # (key, name)
    next_steps: tuple[NextStepDef, ...] = ()
