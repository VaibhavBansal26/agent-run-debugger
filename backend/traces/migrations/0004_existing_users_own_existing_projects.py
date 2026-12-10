from django.conf import settings
from django.db import migrations


def grant(apps, schema_editor):
    """Before memberships existed every user could see every project. Keep that
    for the users and projects that already exist; new ones start with nothing."""
    Project = apps.get_model("traces", "Project")
    Membership = apps.get_model("traces", "ProjectMembership")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    Membership.objects.bulk_create(
        [Membership(project=project, user=user, role="owner")
         for project in Project.objects.all() for user in User.objects.all()],
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):
    dependencies = [("traces", "0003_project_membership")]
    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
