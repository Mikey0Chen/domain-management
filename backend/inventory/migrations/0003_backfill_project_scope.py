import django.db.models.deletion
from django.db import migrations, models


def backfill(apps, schema_editor):
    Domain = apps.get_model("inventory", "DemoDomain")
    Project = apps.get_model("inventory", "Project")
    for label in Domain.objects.values_list("project", flat=True).distinct():
        project, _ = Project.objects.get_or_create(name=label)
        Domain.objects.filter(project=label, project_scope__isnull=True).update(
            project_scope=project
        )


class Migration(migrations.Migration):
    dependencies = [("inventory", "0002_project_auditevent_changes_auditevent_role_and_more")]
    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="demodomain",
            name="project_scope",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, to="inventory.project"
            ),
        ),
    ]
