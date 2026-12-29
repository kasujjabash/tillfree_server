from django.db import migrations

from common.tenancy.operations import EnableTenantRLS


class Migration(migrations.Migration):
    dependencies = [("healthcare", "0001_initial")]

    operations = [
        EnableTenantRLS("Patient"),
        EnableTenantRLS("ConsentForm", append_only=True),
        EnableTenantRLS("Consent", append_only=True),
        EnableTenantRLS("CareAssignment"),
        EnableTenantRLS("PatientAccessLog", append_only=True),
        EnableTenantRLS("Appointment"),
    ]
