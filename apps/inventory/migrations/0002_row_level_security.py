from django.db import migrations

from common.tenancy.operations import EnableTenantRLS


class Migration(migrations.Migration):
    dependencies = [("inventory", "0001_initial")]

    operations = [
        EnableTenantRLS("Category"),
        EnableTenantRLS("Product"),
        EnableTenantRLS("Supplier"),
        EnableTenantRLS("StockBatch"),
        EnableTenantRLS("StockMovement", append_only=True),
        EnableTenantRLS("PurchaseOrder"),
        EnableTenantRLS("PurchaseOrderLine"),
    ]
