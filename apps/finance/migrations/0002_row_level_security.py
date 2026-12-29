from django.db import migrations

from common.tenancy.operations import EnableTenantRLS


class Migration(migrations.Migration):
    dependencies = [("finance", "0001_initial")]

    operations = [
        EnableTenantRLS("DailySales"),
        EnableTenantRLS("DailyPayments"),
        EnableTenantRLS("ReportExport"),
    ]
