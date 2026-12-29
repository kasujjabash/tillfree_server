from django.db import migrations

from common.tenancy.operations import EnableTenantRLS


class Migration(migrations.Migration):
    dependencies = [("organisations", "0003_numbersequence")]

    operations = [
        EnableTenantRLS("NumberSequence"),
    ]
