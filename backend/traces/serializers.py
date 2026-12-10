from rest_framework import serializers

from .models import Run, Step


class StepSerializer(serializers.ModelSerializer):
    class Meta:
        model = Step
        fields = [
            "id", "index", "kind", "name", "input", "output", "error", "model",
            "input_tokens", "output_tokens", "cost_usd", "duration_ms", "started_at",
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

    class Meta:
        model = Run
        fields = [
            "id", "project", "name", "status", "error", "metadata", "started_at", "ended_at",
            "step_count", "total_tokens", "total_cost_usd", "total_duration_ms",
        ]


class RunDetailSerializer(RunListSerializer):
    steps = StepSerializer(many=True, read_only=True)

    class Meta(RunListSerializer.Meta):
        fields = RunListSerializer.Meta.fields + [
            "input", "output", "steps", "explanation", "explanation_model", "explained_at",
        ]


class RunCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Run
        fields = ["id", "name", "input", "metadata"]
        read_only_fields = ["id"]


class RunFinishSerializer(serializers.ModelSerializer):
    status = serializers.ChoiceField(choices=[Run.Status.SUCCESS, Run.Status.FAILED])

    class Meta:
        model = Run
        fields = ["status", "output", "error"]
