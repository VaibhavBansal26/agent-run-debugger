from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, IntegerField, Max, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .diff import diff_runs
from .explain import ExplainError, explain_run
from .models import Project, ProjectMembership, Run, Step
from .redact import Redactor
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
        # A subquery, because a second join would multiply the step sums above.
        child_count=Coalesce(
            Subquery(
                Run.objects.filter(parent=OuterRef("pk")).order_by().values("parent")
                .annotate(n=Count("pk")).values("n"),
                output_field=IntegerField(),
            ),
            0,
        ),
    ).order_by("-started_at")  # Meta.ordering is dropped once the query groups


# ---- Sign-in ----


def visible_runs(user):
    """Runs in projects the user belongs to. Everything the read API serves goes through this."""
    return runs_with_totals().filter(project__memberships__user=user)


MAX_TREE_RUNS = 200


def descendants_of(run):
    """Every sub-agent run below `run`, breadth first, with totals and steps.
    Capped so a runaway tree cannot produce an unbounded response."""
    found, level = [], [run.pk]
    while level and len(found) < MAX_TREE_RUNS:
        children = list(
            runs_with_totals().filter(parent_id__in=level).order_by("started_at")
            .prefetch_related("steps")[: MAX_TREE_RUNS - len(found)]
        )
        found += children
        level = [child.pk for child in children]
    return found


def membership_or_404(user, project_id, owner_only=False):
    """The user's membership of a project. Non-members get 404, so project ids do not leak."""
    membership = get_object_or_404(ProjectMembership, project_id=project_id, user=user)
    if owner_only and membership.role != ProjectMembership.Role.OWNER:
        raise PermissionDenied("Only a project owner can do this.")
    return membership


class SignupView(APIView):
    """POST {username, password} -> {token}. The new account belongs to no project."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "signup"

    def post(self, request):
        if not settings.ALLOW_SIGNUP:
            return Response({"detail": "Sign-up is turned off."}, status=403)
        username = str(request.data.get("username") or "").strip()
        password = str(request.data.get("password") or "")
        User = get_user_model()
        user = User(username=username)
        try:
            User.username_validator(username)
            if not username or len(username) > 150:
                raise ValidationError("Enter a username of up to 150 characters.")
            validate_password(password, user)
        except ValidationError as error:
            return Response({"detail": " ".join(error.messages)}, status=400)
        user.set_password(password)
        try:
            with transaction.atomic():
                user.save()
        except IntegrityError:
            return Response({"detail": "That username is taken."}, status=400)
        token = Token.objects.create(user=user)
        return Response({"token": token.key}, status=status.HTTP_201_CREATED)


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
        qs = visible_runs(self.request.user)
        params = self.request.query_params
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        if params.get("project"):
            qs = qs.filter(project__name=params["project"])
        if params.get("q"):
            qs = qs.filter(Q(name__icontains=params["q"]) | Q(error__icontains=params["q"]))
        if params.get("agent"):
            qs = qs.filter(agent=params["agent"])
        if not params.get("all"):
            qs = qs.filter(parent__isnull=True)  # sub-agent runs appear inside their parent
        return qs


class RunDetailView(generics.RetrieveAPIView):
    serializer_class = RunDetailSerializer

    def get_queryset(self):
        return visible_runs(self.request.user).select_related("parent").prefetch_related("steps")

    def retrieve(self, request, *args, **kwargs):
        run = self.get_object()
        serializer = self.get_serializer(run, context={"descendants": descendants_of(run)})
        return Response(serializer.data)


class RunEventsView(APIView):
    """Server-sent events: steps after ?after=<index>, then `done` when the run ends."""

    def get(self, request, pk):
        get_object_or_404(visible_runs(request.user), pk=pk)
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
        run_a = get_object_or_404(visible_runs(request.user), pk=pk)
        run_b = get_object_or_404(visible_runs(request.user), pk=other_pk)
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
        run = get_object_or_404(
            Run.objects.filter(project__memberships__user=request.user).prefetch_related("steps"), pk=pk
        )
        if run.status == Run.Status.RUNNING:
            return Response({"detail": "This run is still in progress."}, status=409)
        if run.explanation is None or request.data.get("regenerate"):
            try:
                run.explanation, run.explanation_model = explain_run(run, descendants=descendants_of(run))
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


# ---- Projects and members ----


def project_payload(membership):
    project = membership.project
    is_owner = membership.role == ProjectMembership.Role.OWNER
    return {
        "id": project.id,
        "name": project.name,
        "role": membership.role,
        "run_count": project.runs.count(),
        "redact_on_ingest": project.redact_on_ingest,
        # The key lets an agent write runs into the project, so only owners see it.
        "api_key": project.api_key if is_owner else None,
        "members": [
            {"user_id": m.user_id, "username": m.user.get_username(), "role": m.role}
            for m in project.memberships.select_related("user").order_by("created_at")
        ],
    }


class ProjectListView(APIView):
    def get(self, request):
        memberships = (
            ProjectMembership.objects.filter(user=request.user)
            .select_related("project")
            .order_by("project__name")
        )
        return Response([project_payload(m) for m in memberships])

    def post(self, request):
        name = str(request.data.get("name") or "").strip()
        if not name or len(name) > 200:
            return Response({"detail": "Enter a project name of up to 200 characters."}, status=400)
        try:
            with transaction.atomic():
                project = Project.objects.create(name=name)
                membership = ProjectMembership.objects.create(
                    project=project, user=request.user, role=ProjectMembership.Role.OWNER
                )
        except IntegrityError:
            return Response({"detail": "A project with that name already exists."}, status=400)
        return Response(project_payload(membership), status=status.HTTP_201_CREATED)


class ProjectDetailView(APIView):
    """PATCH {redact_on_ingest}: an owner changes a project's settings."""

    def patch(self, request, project_id):
        membership = membership_or_404(request.user, project_id, owner_only=True)
        value = request.data.get("redact_on_ingest")
        if not isinstance(value, bool):
            return Response({"detail": "redact_on_ingest must be true or false."}, status=400)
        membership.project.redact_on_ingest = value
        membership.project.save(update_fields=["redact_on_ingest"])
        return Response(project_payload(membership))


class ProjectMemberListView(APIView):
    """POST {username, role?}: an owner adds an existing user to the project."""

    def post(self, request, project_id):
        membership_or_404(request.user, project_id, owner_only=True)
        role = request.data.get("role") or ProjectMembership.Role.MEMBER
        if role not in ProjectMembership.Role.values:
            return Response({"detail": "Role must be owner or member."}, status=400)
        user = get_user_model().objects.filter(username=str(request.data.get("username") or "").strip()).first()
        if user is None:
            return Response({"detail": "No account has that username."}, status=400)
        ProjectMembership.objects.update_or_create(
            project_id=project_id, user=user, defaults={"role": role}
        )
        return Response(project_payload(membership_or_404(request.user, project_id)))


class ProjectMemberView(APIView):
    """DELETE: an owner removes a member, or a member leaves."""

    def delete(self, request, project_id, user_id):
        mine = membership_or_404(request.user, project_id)
        if user_id != request.user.id and mine.role != ProjectMembership.Role.OWNER:
            raise PermissionDenied("Only a project owner can remove other members.")
        with transaction.atomic():
            target = get_object_or_404(
                ProjectMembership.objects.select_for_update(), project_id=project_id, user_id=user_id
            )
            owners = ProjectMembership.objects.filter(
                project_id=project_id, role=ProjectMembership.Role.OWNER
            ).count()
            if target.role == ProjectMembership.Role.OWNER and owners == 1:
                return Response({"detail": "A project must keep at least one owner."}, status=400)
            target.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---- Ingest API (used by agents, needs a project API key) ----

REDACTOR = Redactor()
# The parts of a run or step that hold what the agent saw and said.
PAYLOAD_FIELDS = ("input", "output", "error", "metadata")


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

    def redacted(self, data: dict) -> dict:
        """Mask the payload fields of a run or step if this project asks for it."""
        if self.project.redact_on_ingest:
            for field in PAYLOAD_FIELDS:
                if data.get(field) is not None:
                    data[field] = REDACTOR(data[field])
        return data


class IngestRunCreateView(IngestView):
    def post(self, request):
        serializer = RunCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.redacted(serializer.validated_data)
        parent_id = serializer.validated_data.pop("parent_run_id", None)
        if parent_id and not Run.objects.filter(pk=parent_id, project=self.project).exists():
            return Response({"detail": "The parent run is not in this project."}, status=400)
        run_id = serializer.validated_data.get("id")
        if run_id and Run.objects.filter(pk=run_id).exists():
            # Say the same thing whoever owns it, so ids cannot be probed.
            return Response({"detail": "A run with this id already exists."}, status=409)
        with transaction.atomic():
            run = serializer.save(project=self.project, parent_id=parent_id)
            if parent_id:
                notify_run(run.pk)  # an open page for the parent shows the new sub-agent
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
                self.redacted(item)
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
        self.redacted(serializer.validated_data)
        with transaction.atomic():
            serializer.save(ended_at=timezone.now())
            notify_run(run.pk)
        return Response({"id": str(run.id), "status": run.status})
