from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from traces.models import Project, Run, Step
from traces.redact import Redactor

FIELDS = ("input", "output", "error", "metadata")


class Command(BaseCommand):
    help = (
        "Mask customer data in runs a project has already stored. Without --apply it "
        "only reports what would change. With --apply the original values are "
        "overwritten and cannot be recovered. Stored explanations of changed runs "
        "are removed, because they may quote the original data."
    )

    def add_arguments(self, parser):
        parser.add_argument("project")
        parser.add_argument("--apply", action="store_true", help="write the changes")

    def handle(self, *args, **options):
        project = Project.objects.filter(name=options["project"]).first()
        if project is None:
            raise CommandError(f"No project named {options['project']!r}.")
        redact = Redactor()
        apply = options["apply"]
        changed_runs, changed_steps, touched = 0, 0, set()

        def scrub(row, fields):
            dirty = []
            for field in fields:
                before = getattr(row, field)
                after = redact(before) if before is not None else None
                if after != before:
                    setattr(row, field, after)
                    dirty.append(field)
            return dirty

        with transaction.atomic():
            for step in Step.objects.filter(run__project=project).iterator(chunk_size=500):
                dirty = scrub(step, ("input", "output", "error"))
                if dirty:
                    changed_steps += 1
                    touched.add(step.run_id)
                    if apply:
                        step.save(update_fields=dirty)
            for run in Run.objects.filter(project=project).iterator(chunk_size=500):
                dirty = scrub(run, FIELDS)
                if dirty:
                    changed_runs += 1
                    touched.add(run.pk)
                    if apply:
                        run.save(update_fields=dirty)
            if apply:
                # An explanation of a run above a changed sub-agent run may quote it too.
                stale = set(touched)
                frontier = set(touched)
                while frontier:
                    frontier = set(
                        Run.objects.filter(pk__in=frontier, parent__isnull=False).values_list("parent_id", flat=True)
                    ) - stale
                    stale |= frontier
                Run.objects.filter(pk__in=stale).exclude(explanation=None).update(
                    explanation=None, explanation_model="", explained_at=None
                )

        verb = "Redacted" if apply else "Would redact"
        self.stdout.write(f"{verb} {changed_steps} steps and {changed_runs} runs in {project.name}.")
        if not apply and (changed_steps or changed_runs):
            self.stdout.write("Nothing was changed. Run again with --apply to overwrite the stored values.")
