"""Give every existing organisation a main branch: its oldest active one."""

from django.db import migrations

from common.tenancy.context import tenant_context


def choose_main_branches(apps, schema_editor):
    Organisation = apps.get_model("organisations", "Organisation")
    Branch = apps.get_model("organisations", "Branch")
    for organisation_id in Organisation.objects.values_list("id", flat=True):
        with tenant_context(organisation_id):  # row-level security applies here too
            branches = Branch._base_manager.filter(organisation_id=organisation_id)
            oldest = branches.filter(is_active=True).order_by("created_at", "id").first()
            if oldest is not None and not branches.filter(is_main=True).exists():
                branches.filter(pk=oldest.pk).update(is_main=True)


class Migration(migrations.Migration):
    dependencies = [("organisations", "0005_onboarding")]

    operations = [migrations.RunPython(choose_main_branches, migrations.RunPython.noop)]
