from django.db import migrations

from common.tenancy.operations import EnableTenantRLS


class Migration(migrations.Migration):
    dependencies = [("billing", "0001_initial")]

    operations = [
        EnableTenantRLS("BillingSettings"),
        EnableTenantRLS("Invoice"),
        EnableTenantRLS("InvoiceLine"),
        EnableTenantRLS("Payment"),
        EnableTenantRLS("Refund"),
        EnableTenantRLS("PaymentProviderAccount"),
    ]
