"""Industries without an app of their own: Business Operations is made of the shared
modules, and the others are planned."""

from common.industries import IndustryDef

_PLANNED = "Planned industry experience."

INDUSTRIES = [
    IndustryDef(
        key="business",
        name="Business Operations",
        description="Sales, inventory, customers, suppliers, procurement, expenses.",
        order=20,
        module="business",
        uses=("customers", "inventory", "billing", "finance", "people"),
        organisation_types=(
            ("retail_business", "Shop or retail business"),
            ("service_business", "Service business"),
        ),
    ),
    IndustryDef(key="education", name="Education", description=_PLANNED, order=30, available=False),
    IndustryDef(key="logistics", name="Logistics", description=_PLANNED, order=40, available=False),
    IndustryDef(
        key="hospitality", name="Hospitality", description=_PLANNED, order=50, available=False
    ),
]
