from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from traces.models import Project, ProjectMembership


class Command(BaseCommand):
    help = "Create a project (or fetch an existing one) and print its API key."

    def add_arguments(self, parser):
        parser.add_argument("name")
        parser.add_argument("--owner", help="username to make an owner, so they can see the project in the UI")

    def handle(self, *args, **options):
        project, _ = Project.objects.get_or_create(name=options["name"])
        if options["owner"]:
            user = get_user_model().objects.filter(username=options["owner"]).first()
            if user is None:
                raise CommandError(f"No user named {options['owner']!r}.")
            ProjectMembership.objects.update_or_create(
                project=project, user=user, defaults={"role": ProjectMembership.Role.OWNER}
            )
        self.stdout.write(project.api_key)
