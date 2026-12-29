from common.industries import IndustryDef, ModuleDef, NextStepDef

from .models import Appointment, Patient

PATIENTS = "healthcare.patients"
APPOINTMENTS = "healthcare.appointments"

INDUSTRIES = [
    IndustryDef(
        key="healthcare",
        name="Healthcare Management",
        description="Home treatment, bedside care, nursing, labs, medicine delivery.",
        order=10,
        module="healthcare",
        uses=("people", "finance"),
        modules=(
            ModuleDef(PATIENTS, "Patients", required=True),
            ModuleDef(APPOINTMENTS, "Appointments"),
            ModuleDef("healthcare.home_care", "Home Care", built=False),
            ModuleDef("healthcare.bedside_care", "Bedside Care", default=False, built=False),
            ModuleDef("healthcare.staff_scheduling", "Staff Scheduling", built=False),
            ModuleDef("healthcare.laboratory", "Laboratory", built=False),
            ModuleDef(
                "healthcare.medicines_delivery",
                "Medicines & Delivery",
                built=False,
                uses=("inventory",),
            ),
            ModuleDef("healthcare.clinical_records", "Clinical Records", built=False),
            ModuleDef("healthcare.billing", "Billing", uses=("billing", "customers")),
        ),
        organisation_types=(
            ("private_healthcare_provider", "Private healthcare provider"),
            ("public_healthcare_provider", "Public healthcare provider"),
            ("nonprofit_healthcare_provider", "Non-profit or faith-based healthcare provider"),
        ),
        next_steps=(
            NextStepDef(
                "register_patient",
                "Register your first patient",
                feature=PATIENTS,
                is_done=lambda: Patient.objects.exists(),
            ),
            NextStepDef(
                "create_appointment",
                "Create an appointment or home visit",
                feature=APPOINTMENTS,
                is_done=lambda: Appointment.objects.exists(),
            ),
            NextStepDef(
                "print_qr_labels",
                "Print QR labels for patient cards",
                feature=PATIENTS,
                built=False,
            ),
        ),
    ),
]
