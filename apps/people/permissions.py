from common.permissions import PermissionDef, Sensitivity

PERMISSIONS = [
    PermissionDef("people.staff.view", "See staff profiles (work details)"),
    PermissionDef("people.staff.manage", "Create and edit staff profiles"),
    PermissionDef(
        "people.staff.view_personal",
        "See and edit staff personal details (date of birth, national ID, emergency phone)",
        Sensitivity.SENSITIVE,
    ),
]
