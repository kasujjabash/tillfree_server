from common.permissions import PermissionDef, RoleTemplateDef, Sensitivity

PERMISSIONS = [
    PermissionDef("billing.invoice.view", "See invoices and sales"),
    PermissionDef("billing.invoice.create", "Make sales and create invoices"),
    PermissionDef("billing.invoice.void", "Void unpaid invoices"),
    PermissionDef("billing.payment.record", "Take payments"),
    PermissionDef("billing.refund.create", "Refund paid invoices"),
    PermissionDef(
        "billing.settings.manage",
        "Change tax settings and payment provider credentials",
        Sensitivity.SENSITIVE,
    ),
]

ROLE_TEMPLATES = [
    RoleTemplateDef(
        key="cashier",
        name="Cashier",
        description="Sells at the counter and takes payments.",
        permissions=(
            "billing.invoice.view",
            "billing.invoice.create",
            "billing.payment.record",
            "inventory.product.view",
            "customers.customer.view",
            "customers.customer.manage",
            "organisations.branch.view",
        ),
    ),
]
