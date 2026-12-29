"""The organisations domain's interface for other domains."""

from .models import Branch, Department, Organisation, OrganisationSettings
from .services import (
    active_branch_count,
    complete_onboarding,
    create_organisation_record,
    get_branch,
    get_department,
    get_organisation,
    get_settings,
    initialise_organisation,
    list_branches,
    list_departments,
    list_organisations,
    local_date,
    mark_next_step_done,
    next_number,
    set_logo,
    set_workspace,
)

__all__ = [
    "Branch",
    "Department",
    "Organisation",
    "OrganisationSettings",
    "active_branch_count",
    "complete_onboarding",
    "create_organisation_record",
    "get_branch",
    "get_department",
    "get_organisation",
    "get_settings",
    "initialise_organisation",
    "list_branches",
    "list_departments",
    "list_organisations",
    "local_date",
    "mark_next_step_done",
    "next_number",
    "set_logo",
    "set_workspace",
]
