from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.db.models.functions import Coalesce
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .diff import diff_runs
from .explain import ExplainError, explain_run
from .models import Project, Run, Step
from .stream import notify_run, run_events
from .serializers import (
    RunCreateSerializer,
    RunDetailSerializer,
    RunFinishSerializer,
    RunListSerializer,
    StepIngestSerializer,
    StepSerializer,
)


def runs_with_totals():
    return Run.objects.select_related("project").annotate(
        step_count=Count("steps"),
        total_tokens=Coalesce(Sum("steps__input_tokens"), 0)
        + Coalesce(Sum("steps__output_tokens"), 0),
        total_cost_usd=Coalesce(Sum("steps__cost_usd"), 0, output_field=Step._meta.get_field("cost_usd")),
        total_duration_ms=Coalesce(Sum("steps__duration_ms"), 0),
    ).order_by("-started_at")  # Meta.ordering is dropped once the query groups


# ---- Sign-in ----


class LoginView(ObtainAuthToken):
    """POST {username, password} -> {token}. Limited to 10 attempts a minute per address."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"


class LogoutView(APIView):
    """Deletes the caller's token, which signs that user out everywhere."""

    def post(self, request):
        request.auth.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    def get(self, request):
        return Response({"username": request.user.get_username()})


# ---- Read API (used by the frontend, needs a signed-in user) ----


class RunListView(generics.ListAPIView):
    serializer_class = RunListSerializer

    def get_queryset(self):
        qs = runs_with_totals()
        params = self.request.query_params
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        if params.get("project"):
            qs = qs.filter(project__name=params["project"])
        if params.get("q"):
            qs = qs.filter(Q(name__icontains=params["q"]) | Q(error__icontains=params["q"]))
        return qs


class RunDetailView(generics.RetrieveAPIView):
    serializer_class = RunDetailSerializer

    def get_queryset(self):
        return runs_with_totals().prefetch_related("steps")


class RunEventsView(APIView):
    """Server-sent events: steps after ?after=<index>, then `done` when the run ends."""

    def get(self, request, pk):
        get_object_or_404(Run, pk=pk)
        try:
            after = int(request.query_params.get("after", -1))
        except ValueError:
            after = -1
        response = StreamingHttpResponse(run_events(pk, after), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response


class RunDiffView(APIView):
    def get(self, request, pk, other_pk):
        run_a = get_object_or_404(runs_with_totals(), pk=pk)
        run_b = get_object_or_404(runs_with_totals(), pk=other_pk)
        first, rows = diff_runs(list(run_a.steps.all()), list(run_b.steps.all()))
        return Response(
            {
                "a": RunListSerializer(run_a).data,
                "b": RunListSerializer(run_b).data,
                "first_divergence": first,
                "rows": [
                    {
                        "position": r["position"],
                        "changed": r["changed"],
                        "a": StepSerializer(r["a"]).data if r["a"] else None,
                        "b": StepSerializer(r["b"]).data if r["b"] else None,
                    }
                    for r in rows
                ],
            }
        )


class RunExplainView(APIView):
    """Ask Claude why a run went wrong. The result is stored on the run.

    Each call that reaches Claude costs money. Pass {"regenerate": true} to
    replace a stored explanation; otherwise the stored one is returned.
    """

    def post(self, request, pk):
        run = get_object_or_404(Run.objects.prefetch_related("steps"), pk=pk)
        if run.status == Run.Status.RUNNING:
            return Response({"detail": "This run is still in progress."}, status=409)
        if run.explanation is None or request.data.get("regenerate"):
            try:
                run.explanation, run.explanation_model = explain_run(run)
            except ExplainError as error:
                return Response({"detail": str(error)}, status=error.status)
            run.explained_at = timezone.now()
            run.save(update_fields=["explanation", "explanation_model", "explained_at"])
        return Response(
            {
                "explanation": run.explanation,
                "explanation_model": run.explanation_model,
                "explained_at": run.explained_at,
            }
        )


# ---- Ingest API (used by agents, needs a project API key) ----


class IngestView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]  # the project API key is checked in initial()

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        header = request.headers.get("Authorization", "")
        key = header.removeprefix("Bearer ").strip()
        project = Project.objects.filter(api_key=key).first() if key else None
        if project is None:
            raise AuthenticationFailed("Missing or invalid project API key.")
        self.project = project


class IngestRunCreateView(IngestView):
    def post(self, request):
        serializer = RunCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        run = serializer.save(project=self.project)
        return Response({"id": str(run.id)}, status=status.HTTP_201_CREATED)


class IngestStepsView(IngestView):
    def post(self, request, pk):
        run = get_object_or_404(Run, pk=pk, project=self.project)
        payload = request.data if isinstance(request.data, list) else [request.data]
        serializer = StepIngestSerializer(data=payload, many=True)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            # Lock the run so concurrent batches cannot hand out the same index.
            Run.objects.select_for_update().get(pk=run.pk)
            last = run.steps.aggregate(m=Max("index"))["m"]
            next_index = 0 if last is None else last + 1
            steps = []
            for item in serializer.validated_data:
                item.setdefault("started_at", timezone.now())
                if "index" not in item:
                    item["index"] = next_index
                next_index = max(next_index, item["index"]) + 1
                steps.append(Step(run=run, **item))
            Step.objects.bulk_create(steps)
            notify_run(run.pk)
        return Response({"created": len(steps)}, status=status.HTTP_201_CREATED)


class IngestRunFinishView(IngestView):
    def post(self, request, pk):
        run = get_object_or_404(Run, pk=pk, project=self.project)
        serializer = RunFinishSerializer(run, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save(ended_at=timezone.now())
        notify_run(run.pk)
        return Response({"id": str(run.id), "status": run.status})
