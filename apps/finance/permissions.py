from common.permissions import PermissionDef, Sensitivity

PERMISSIONS = [
    PermissionDef(
        "finance.report.view", "See sales, payments and profit reports", Sensitivity.SENSITIVE
    ),
    PermissionDef("finance.export.create", "Export data to CSV files", Sensitivity.SENSITIVE),
]
