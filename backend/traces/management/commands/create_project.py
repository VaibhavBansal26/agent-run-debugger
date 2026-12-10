from django.core.management.base import BaseCommand

from traces.models import Project


class Command(BaseCommand):
    help = "Create a project (or fetch an existing one) and print its API key."

    def add_arguments(self, parser):
        parser.add_argument("name")

    def handle(self, *args, **options):
        project, _ = Project.objects.get_or_create(name=options["name"])
        self.stdout.write(project.api_key)
