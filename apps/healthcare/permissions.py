"""Everything that shows who a patient is counts as clinical, and using it needs two-step
verification. Owners may see, register and edit patients and book appointments (in a small
clinic the owner is often at the front desk). They and receptionists can add clinical
information and documents but not read them, and owners never see the sensitive flags.
Administrators hold none of it."""

from common.permissions import PermissionDef, RoleTemplateDef, Sensitivity

PATIENT_VIEW = "healthcare.patient.view"
PATIENT_VIEW_ALL = "healthcare.patient.view_all"
PATIENT_REGISTER = "healthcare.patient.register"
PATIENT_UPDATE = "healthcare.patient.update"
CLINICAL_INFO_VIEW = "healthcare.clinical_info.view"
PATIENT_EXPORT = "healthcare.patient.export"
FLAGS_VIEW = "healthcare.sensitive_flag.view"
FLAGS_MANAGE = "healthcare.sensitive_flag.manage"
CARE_TEAM_MANAGE = "healthcare.care_team.manage"
ACCESS_LOG_VIEW = "healthcare.access_log.view"
APPOINTMENT_VIEW = "healthcare.appointment.view"
APPOINTMENT_MANAGE = "healthcare.appointment.manage"
OVERVIEW_VIEW = "healthcare.overview.view"
CONSENT_FORM_VIEW = "healthcare.consent_form.view"
CONSENT_FORM_MANAGE = "healthcare.consent_form.manage"

_C = Sensitivity.CLINICAL
_APPOINTMENTS = "healthcare.appointments"

PERMISSIONS = [
    PermissionDef(PATIENT_VIEW, "See patients you care for", _C, owner=True),
    PermissionDef(
        PATIENT_VIEW_ALL, "See every patient of the branch, not only your own", _C, owner=True
    ),
    PermissionDef(PATIENT_REGISTER, "Register patients and record their consent", _C, owner=True),
    PermissionDef(
        PATIENT_UPDATE, "Edit patient details and record consent changes", _C, owner=True
    ),
    PermissionDef(CLINICAL_INFO_VIEW, "See allergies, care needs and patient documents", _C),
    PermissionDef(PATIENT_EXPORT, "Download the patient list as a file", _C, owner=True),
    PermissionDef(FLAGS_VIEW, "See HIV, mental health and reproductive health flags", _C),
    PermissionDef(FLAGS_MANAGE, "Set HIV, mental health and reproductive health flags", _C),
    PermissionDef(CARE_TEAM_MANAGE, "Assign staff to patients and end assignments", _C),
    PermissionDef(ACCESS_LOG_VIEW, "See who opened a patient's record", _C),
    PermissionDef(
        APPOINTMENT_VIEW,
        "See appointments of patients you may see",
        _C,
        _APPOINTMENTS,
        owner=True,
    ),
    PermissionDef(
        APPOINTMENT_MANAGE,
        "Book, change and close appointments",
        _C,
        _APPOINTMENTS,
        owner=True,
    ),
    PermissionDef(
        OVERVIEW_VIEW, "See patient and visit totals, never names", Sensitivity.SENSITIVE
    ),
    PermissionDef(CONSENT_FORM_VIEW, "Read the consent wording"),
    PermissionDef(CONSENT_FORM_MANAGE, "Publish new consent wording"),
]

_BASE = (
    "organisations.branch.view",
    "organisations.department.view",
    CONSENT_FORM_VIEW,
    PATIENT_VIEW,
    APPOINTMENT_VIEW,
)

ROLE_TEMPLATES = [
    RoleTemplateDef(
        key="healthcare_receptionist",
        name="Receptionist",
        description="Registers patients and books appointments. No sensitive flags.",
        permissions=(
            *_BASE,
            PATIENT_VIEW_ALL,
            PATIENT_REGISTER,
            PATIENT_UPDATE,
            APPOINTMENT_MANAGE,
            "access.membership.view",
        ),
    ),
    RoleTemplateDef(
        key="healthcare_nurse",
        name="Nurse",
        description="Cares for assigned patients.",
        permissions=(
            *_BASE,
            PATIENT_REGISTER,
            PATIENT_UPDATE,
            APPOINTMENT_MANAGE,
            CLINICAL_INFO_VIEW,
        ),
    ),
    RoleTemplateDef(
        key="healthcare_professional",
        name="Healthcare Professional",
        description="Treats assigned patients, including sensitive flags.",
        permissions=(
            *_BASE,
            PATIENT_REGISTER,
            PATIENT_UPDATE,
            APPOINTMENT_MANAGE,
            CLINICAL_INFO_VIEW,
            FLAGS_VIEW,
            FLAGS_MANAGE,
        ),
    ),
    RoleTemplateDef(
        key="healthcare_clinical_lead",
        name="Clinical lead",
        description="Oversees all patients, care teams and who opened which record.",
        permissions=(
            *_BASE,
            PATIENT_VIEW_ALL,
            PATIENT_REGISTER,
            PATIENT_UPDATE,
            APPOINTMENT_MANAGE,
            CLINICAL_INFO_VIEW,
            PATIENT_EXPORT,
            FLAGS_VIEW,
            FLAGS_MANAGE,
            CARE_TEAM_MANAGE,
            ACCESS_LOG_VIEW,
            CONSENT_FORM_MANAGE,
            OVERVIEW_VIEW,
            "access.membership.view",
        ),
    ),
    # No patient data until the Laboratory and Medicines & Delivery modules are built and
    # say exactly what these two need to see.
    RoleTemplateDef(
        key="healthcare_laboratory",
        name="Laboratory Personnel",
        description="Works in the laboratory. No patient records yet.",
        permissions=("organisations.branch.view", "organisations.department.view"),
    ),
    RoleTemplateDef(
        key="healthcare_delivery",
        name="Delivery Personnel",
        description="Delivers medicines. No patient records.",
        permissions=("organisations.branch.view",),
    ),
]
