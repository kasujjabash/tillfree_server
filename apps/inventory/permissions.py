from common.permissions import PermissionDef, RoleTemplateDef, Sensitivity

PERMISSIONS = [
    PermissionDef("inventory.product.view", "See products and prices"),
    PermissionDef("inventory.product.manage", "Create and edit products and categories"),
    PermissionDef("inventory.stock.view", "See stock levels, batches and movements"),
    PermissionDef("inventory.stock.receive", "Receive stock and purchase orders"),
    PermissionDef("inventory.stock.adjust", "Write off, count and transfer stock"),
    PermissionDef("inventory.supplier.manage", "Manage suppliers and purchase orders"),
    PermissionDef("inventory.cost.view", "See costs and stock value", Sensitivity.SENSITIVE),
]

ROLE_TEMPLATES = [
    RoleTemplateDef(
        key="storekeeper",
        name="Storekeeper",
        description="Receives, counts and moves stock.",
        permissions=(
            "inventory.product.view",
            "inventory.stock.view",
            "inventory.stock.receive",
            "inventory.stock.adjust",
            "inventory.supplier.manage",
            "organisations.branch.view",
        ),
    ),
]
