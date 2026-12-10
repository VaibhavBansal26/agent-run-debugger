import secrets
import uuid

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.db import models


def generate_api_key() -> str:
    return "adb_" + secrets.token_urlsafe(24)


class Project(models.Model):
    name = models.CharField(max_length=200, unique=True)
    api_key = models.CharField(max_length=64, unique=True, default=generate_api_key)
    # Mask customer data and secrets in everything this project's agents send,
    # before it is stored (see traces/redact.py). On for new projects.
    redact_on_ingest = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class ProjectMembership(models.Model):
    """Who may see a project's runs. Owners may also manage members and see the API key."""

    class Role(models.TextChoices):
        OWNER = "owner"
        MEMBER = "member"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="project_memberships")
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "user"], name="one_membership_per_user_and_project")
        ]

    def __str__(self):
        return f"{self.user} is {self.role} of {self.project}"


class Run(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running"
        SUCCESS = "success"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="runs")
    name = models.CharField(max_length=300)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    input = models.JSONField(null=True, blank=True)
    output = models.JSONField(null=True, blank=True)
    error = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    # Multi-agent: a sub-agent's run points at the run that started it and, when
    # known, at the step it was started from (that step's span_id). The step is
    # stored only when it ends, so the link is by span id, not by row.
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="children")
    parent_span = models.CharField(max_length=64, blank=True)
    agent = models.CharField(max_length=100, blank=True)
    # Proxy mode bookkeeping (traces/proxy.py): the fingerprint of the
    # conversation this run is waiting to be continued from, the tool calls
    # Claude asked for last, and when the run was last heard from.
    proxy_prefix = models.CharField(max_length=40, blank=True, db_index=True)
    proxy_state = models.JSONField(default=dict, blank=True)
    proxy_touched = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    # Written by Claude on request; see traces/explain.py for the shape.
    explanation = models.JSONField(null=True, blank=True)
    explanation_model = models.CharField(max_length=100, blank=True)
    explained_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["project", "-started_at"])]

    def __str__(self):
        return f"{self.name} ({self.status})"


class Step(models.Model):
    class Kind(models.TextChoices):
        LLM = "llm"
        TOOL = "tool"
        NOTE = "note"

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="steps")
    index = models.PositiveIntegerField()
    kind = models.CharField(max_length=10, choices=Kind.choices)
    name = models.CharField(max_length=300)
    input = models.JSONField(null=True, blank=True)
    output = models.JSONField(null=True, blank=True)
    error = models.TextField(blank=True)
    model = models.CharField(max_length=100, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=12, decimal_places=6, default=0)
    duration_ms = models.PositiveIntegerField(default=0)
    agent = models.CharField(max_length=100, blank=True)
    span_id = models.CharField(max_length=64, blank=True)
    started_at = models.DateTimeField()

    class Meta:
        ordering = ["index"]
        constraints = [
            models.UniqueConstraint(fields=["run", "index"], name="unique_step_index_per_run")
        ]
        indexes = [
            GinIndex(fields=["input"], name="step_input_gin"),
            GinIndex(fields=["output"], name="step_output_gin"),
        ]

    def __str__(self):
        return f"#{self.index} {self.kind}:{self.name}"


class OtelSpan(models.Model):
    """One span received over OpenTelemetry, reduced to what the debugger shows
    (see traces/otel.py). A trace's runs are rebuilt from these as spans arrive."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="otel_spans")
    trace_id = models.CharField(max_length=32)
    span_id = models.CharField(max_length=16)
    parent_id = models.CharField(max_length=16, blank=True)
    kind = models.CharField(max_length=10)  # llm, tool, agent or other
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    data = models.JSONField(default=dict)
    received_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "trace_id", "span_id"], name="one_row_per_span")
        ]
