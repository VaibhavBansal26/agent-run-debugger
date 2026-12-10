from rest_framework import serializers

from .models import Run, Step


class StepSerializer(serializers.ModelSerializer):
    class Meta:
        model = Step
        fields = [
            "id", "index", "kind", "name", "input", "output", "error", "model",
            "input_tokens", "output_tokens", "cost_usd", "duration_ms", "started_at",
            "agent", "span_id",
        ]
        read_only_fields = ["id"]


class StepIngestSerializer(StepSerializer):
    """Steps sent by an agent. `index` is optional: the server appends in order."""

    index = serializers.IntegerField(required=False, min_value=0)
    started_at = serializers.DateTimeField(required=False)


class RunListSerializer(serializers.ModelSerializer):
    project = serializers.CharField(source="project.name", read_only=True)
    step_count = serializers.IntegerField(read_only=True)
    total_tokens = serializers.IntegerField(read_only=True)
    total_cost_usd = serializers.DecimalField(max_digits=14, decimal_places=6, read_only=True)
    total_duration_ms = serializers.IntegerField(read_only=True)
    child_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Run
        fields = [
            "id", "project", "name", "status", "error", "metadata", "started_at", "ended_at",
            "step_count", "total_tokens", "total_cost_usd", "total_duration_ms",
            "agent", "parent", "parent_span", "child_count",
        ]


class RunTreeNodeSerializer(RunListSerializer):
    """A run with its steps, as one node of a multi-agent tree."""

    steps = StepSerializer(many=True, read_only=True)

    class Meta(RunListSerializer.Meta):
        fields = RunListSerializer.Meta.fields + ["input", "output", "steps"]


class RunDetailSerializer(RunTreeNodeSerializer):
    # Every sub-agent run below this one, at any depth, as a flat list. Each
    # names its parent run and the step (parent_span) it was started from.
    descendants = serializers.SerializerMethodField()
    parent_run = serializers.SerializerMethodField()

    class Meta(RunTreeNodeSerializer.Meta):
        fields = RunTreeNodeSerializer.Meta.fields + [
            "explanation", "explanation_model", "explained_at", "descendants", "parent_run",
        ]

    def get_descendants(self, run):
        return RunTreeNodeSerializer(self.context.get("descendants", []), many=True).data

    def get_parent_run(self, run):
        parent = run.parent
        return parent and {"id": str(parent.id), "name": parent.name, "agent": parent.agent}


class RunCreateSerializer(serializers.ModelSerializer):
    parent_run_id = serializers.UUIDField(required=False, allow_null=True)
    # An agent that sends in the background picks the id itself, so it can
    # record steps without waiting for this request to come back.
    id = serializers.UUIDField(required=False)

    class Meta:
        model = Run
        fields = ["id", "name", "input", "metadata", "agent", "parent_run_id", "parent_span"]


class RunFinishSerializer(serializers.ModelSerializer):
    status = serializers.ChoiceField(choices=[Run.Status.SUCCESS, Run.Status.FAILED])

    class Meta:
        model = Run
        fields = ["status", "output", "error"]
