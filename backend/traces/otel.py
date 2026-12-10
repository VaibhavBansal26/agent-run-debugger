"""OpenTelemetry intake: accept traces over OTLP/HTTP and show them as runs.

An agent that already emits OpenTelemetry traces adds an exporter:

    OTEL_EXPORTER_OTLP_ENDPOINT=<this backend>/otel
    OTEL_EXPORTER_OTLP_HEADERS=x-agentdebug-key=<project API key>

Each trace becomes a run. Spans that describe a model call or a tool call
become its steps, and a span for an agent nested inside another becomes a
sub-agent run. Spans are recognised by the attributes that the common
instrumentation libraries set: the OpenTelemetry GenAI conventions
(gen_ai.*), OpenInference (openinference.span.kind, llm.*, input.value) and
OpenLLMetry (traceloop.*). Anything else in a trace (HTTP, database spans) is
used only to work out what is nested inside what.

Spans arrive when they end, so children come before their parents and a trace
can span several requests. Each span is kept, already reduced to what the
debugger shows and already redacted, and the trace's runs are rebuilt from all
of its spans whenever more arrive.
"""

import base64
import gzip
import json
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from agentdebug.core import CACHE_WRITE_MULTIPLIER, PRICES
from django.db import connection, transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from .models import OtelSpan, Project, Run, Step
from .redact import Redactor
from .stream import notify_run

REDACTOR = Redactor()
NAMESPACE = uuid.UUID("6f1d1a52-8c0e-4a8e-9b6e-2f6c1d0e7a11")
IDLE = timedelta(minutes=30)
MAX_BODY = 20 * 1024 * 1024

LLM_OPERATIONS = {"chat", "text_completion", "generate_content", "completion"}
TOOL_OPERATIONS = {"execute_tool", "embeddings"}
AGENT_OPERATIONS = {"invoke_agent", "create_agent"}
OPENINFERENCE_TOOLS = {"TOOL", "RETRIEVER", "EMBEDDING", "RERANKER"}


# ---- decoding ----


def attribute_value(value: dict):
    """An OTLP AnyValue as a plain Python value."""
    if "stringValue" in value:
        return value["stringValue"]
    if "intValue" in value:
        return int(value["intValue"])
    if "doubleValue" in value:
        return value["doubleValue"]
    if "boolValue" in value:
        return value["boolValue"]
    if "arrayValue" in value:
        return [attribute_value(item) for item in value["arrayValue"].get("values", [])]
    if "kvlistValue" in value:
        return attributes_of(value["kvlistValue"].get("values", []))
    if "bytesValue" in value:
        return "<bytes>"
    return None


def attributes_of(pairs) -> dict:
    return {pair["key"]: attribute_value(pair.get("value") or {}) for pair in pairs or [] if "key" in pair}


def parsed(value):
    """Instrumentation libraries put JSON in string attributes; show it as JSON."""
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def family(attrs: dict, prefix: str):
    """Attributes such as gen_ai.prompt.0.content gathered under their prefix."""
    found = {key[len(prefix):]: parsed(value) for key, value in attrs.items() if key.startswith(prefix)}
    return found or None


def first(attrs: dict, *names):
    for name in names:
        if attrs.get(name) not in (None, ""):
            return attrs[name]
    return None


def moment(nanos) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(nanos) / 1e9, tz=dt_timezone.utc) if int(nanos) else None
    except (TypeError, ValueError):
        return None


def reduce_span(span: dict, binary_ids: bool) -> dict | None:
    """What the debugger keeps of one span."""

    def span_id(value) -> str:
        if not value:
            return ""
        return base64.b64decode(value).hex() if binary_ids else str(value).lower()

    trace_id, own_id = span_id(span.get("traceId")), span_id(span.get("spanId"))
    if not trace_id or not own_id:
        return None
    attrs = attributes_of(span.get("attributes"))
    events = [(event.get("name", ""), attributes_of(event.get("attributes"))) for event in span.get("events") or []]

    operation = str(attrs.get("gen_ai.operation.name") or "")
    openinference = str(attrs.get("openinference.span.kind") or "").upper()
    traceloop = str(attrs.get("traceloop.span.kind") or "").lower()
    if operation in AGENT_OPERATIONS or openinference == "AGENT" or traceloop == "agent":
        kind = "agent"
    elif operation in TOOL_OPERATIONS or openinference in OPENINFERENCE_TOOLS or traceloop == "tool":
        kind = "tool"
    elif (operation in LLM_OPERATIONS or openinference == "LLM" or "llm.request.type" in attrs
          or "gen_ai.request.model" in attrs or "llm.model_name" in attrs):
        kind = "llm"
    else:
        kind = "other"

    prompt_events = [dict(body, event=name) for name, body in events
                     if name.startswith("gen_ai.") and name != "gen_ai.choice" and body]
    choice_events = [body for name, body in events if name == "gen_ai.choice" and body]
    given = first(attrs, "gen_ai.input.messages", "input.value", "traceloop.entity.input",
                  "gen_ai.tool.call.arguments", "tool.parameters")
    produced = first(attrs, "gen_ai.output.messages", "output.value", "traceloop.entity.output",
                     "gen_ai.tool.call.result")
    span_input = (parsed(given) if given is not None else None) or family(attrs, "gen_ai.prompt.") \
        or family(attrs, "llm.input_messages.") or prompt_events or None
    span_output = (parsed(produced) if produced is not None else None) or family(attrs, "gen_ai.completion.") \
        or family(attrs, "llm.output_messages.") or choice_events or None
    if kind == "llm" and attrs.get("gen_ai.system_instructions") and isinstance(span_input, (list, dict)):
        span_input = {"system": parsed(attrs["gen_ai.system_instructions"]), "messages": span_input}

    status = span.get("status") or {}
    failed = str(status.get("code", "")) in ("2", "STATUS_CODE_ERROR")
    error = ""
    if failed:
        exception = next((body for name, body in events if name == "exception"), {})
        error = status.get("message") or ": ".join(
            str(part) for part in (exception.get("exception.type"), exception.get("exception.message")) if part
        ) or str(attrs.get("error.type") or "The span ended with an error.")

    if kind == "tool":
        name = first(attrs, "gen_ai.tool.name", "tool.name", "traceloop.entity.name") or span.get("name")
    else:
        name = span.get("name")
    model = str(first(attrs, "gen_ai.response.model", "gen_ai.request.model", "llm.model_name") or "")
    return {
        "trace_id": trace_id,
        "span_id": own_id,
        "parent_id": span_id(span.get("parentSpanId")),
        "kind": kind,
        "started_at": moment(span.get("startTimeUnixNano")),
        "ended_at": moment(span.get("endTimeUnixNano")),
        "data": {
            "name": str(name or "span")[:300],
            "agent": str(first(attrs, "gen_ai.agent.name", "agent.name", "traceloop.entity.name") or "")[:100]
            if kind == "agent" else "",
            "model": model[:100],
            "input": span_input,
            "output": span_output,
            "error": error,
            "input_tokens": int(first(attrs, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens",
                                      "llm.token_count.prompt") or 0),
            "output_tokens": int(first(attrs, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens",
                                       "llm.token_count.completion") or 0),
            "cache_read": int(first(attrs, "gen_ai.usage.cache_read_input_tokens",
                                    "gen_ai.usage.cache_read.input_tokens") or 0),
            "cache_write": int(first(attrs, "gen_ai.usage.cache_creation_input_tokens",
                                     "gen_ai.usage.cache_creation.input_tokens") or 0),
            "failed": failed,
        },
    }


# ---- spans -> runs ----


def cost_of(data: dict) -> float:
    if data["model"] not in PRICES:
        return 0.0
    input_price, output_price, cache_read_price = PRICES[data["model"]]
    return round((data["input_tokens"] * input_price + data["cache_write"] * input_price * CACHE_WRITE_MULTIPLIER
                  + data["cache_read"] * cache_read_price + data["output_tokens"] * output_price) / 1_000_000, 6)


def run_id_for(project, trace_id: str, span_id: str = "") -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"{project.pk}:{trace_id}:{span_id}")


def rebuild_trace(project, trace_id: str) -> None:
    """Recreate a trace's runs and steps from every span received for it so far."""
    with connection.cursor() as cursor:
        # One rebuild of a trace at a time, however many batches arrive together.
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"otel:{project.pk}:{trace_id}"])
    spans = {span.span_id: span for span in OtelSpan.objects.filter(project=project, trace_id=trace_id)}
    if not spans:
        return

    def ancestors(span):
        seen = set()
        while span.parent_id in spans and span.parent_id not in seen:
            seen.add(span.parent_id)
            span = spans[span.parent_id]
            yield span

    def owner(span):
        """The nearest agent span above this one, or None for the trace's own run."""
        return next((up for up in ancestors(span) if up.kind == "agent"), None)

    root = next((span for span in spans.values() if not span.parent_id), None)
    steps = [span for span in spans.values() if span.kind in ("llm", "tool")]

    def repeats(span):
        """Some libraries emit two spans for one model call: one with the
        messages and a bare one beside it. Counting both would double the tokens."""
        if span.kind != "llm" or span.data["input"] or span.data["output"]:
            return False
        same = ("model", "input_tokens", "output_tokens")
        return any(
            other is not span and other.kind == "llm" and other.parent_id == span.parent_id
            and (other.data["input"] or other.data["output"])
            and all(other.data[field] == span.data[field] for field in same)
            and other.started_at and span.started_at and other.ended_at and span.ended_at
            and other.started_at <= span.ended_at and span.started_at <= other.ended_at
            for other in steps
        )

    steps = [span for span in steps if not repeats(span)]
    agents = [span for span in spans.values() if span.kind == "agent"]
    top_agents = [span for span in agents if owner(span) is None]
    # A trace is usually "request -> agent -> calls". When one agent holds
    # everything, show it as the run itself instead of as its only sub-agent.
    main = root
    if len(top_agents) == 1 and all(owner(step) is not None for step in steps) and (root is None or root.kind != "agent"):
        if root is not None or all(top_agents[0] in list(ancestors(s)) or s is top_agents[0] for s in spans.values()):
            main = top_agents[0]
    trace_run_id = run_id_for(project, trace_id)

    def run_of(agent_span):
        if agent_span is None or agent_span is main:
            return trace_run_id
        return run_id_for(project, trace_id, agent_span.span_id)

    earliest = min((span.started_at for span in spans.values() if span.started_at), default=timezone.now())

    def save_run(run_id, span, parent_id=None, parent_span=""):
        data = span.data if span is not None else {}
        finished = span is not None and span.ended_at is not None
        values = {
            "project": project,
            "name": (data.get("name") or f"trace {trace_id[:8]}")[:300],
            "agent": data.get("agent") or "",
            "input": data.get("input"),
            "output": data.get("output"),
            "error": data.get("error") or "",
            "status": (Run.Status.FAILED if data.get("failed") else Run.Status.SUCCESS) if finished else Run.Status.RUNNING,
            "ended_at": span.ended_at if finished else None,
            "parent_id": parent_id,
            "parent_span": parent_span,
            "metadata": {"recorded": "by opentelemetry", "trace_id": trace_id},
        }
        Run.objects.update_or_create(pk=run_id, defaults=values)
        # started_at is set on creation by the model; put the span's own time there.
        Run.objects.filter(pk=run_id).update(started_at=(span.started_at if span and span.started_at else earliest))

    save_run(trace_run_id, main)
    # Parents before children, so the foreign key always has something to point at.
    for agent in sorted((a for a in agents if a is not main), key=lambda a: len(list(ancestors(a)))):
        above = next((up for up in ancestors(agent) if up.kind in ("llm", "tool", "agent")), None)
        save_run(run_id_for(project, trace_id, agent.span_id), agent, parent_id=run_of(owner(agent)),
                 parent_span=above.span_id if above is not None and above.kind != "agent" else "")

    run_ids = {trace_run_id, *(run_id_for(project, trace_id, a.span_id) for a in agents if a is not main)}
    # Which span stands for the trace's run can change as spans arrive; drop
    # any run an earlier rebuild made that no span stands for now.
    Run.objects.filter(project=project, metadata__recorded="by opentelemetry", metadata__trace_id=trace_id) \
        .exclude(pk__in=run_ids).delete()
    Step.objects.filter(run_id__in=run_ids).delete()
    by_run: dict = {}
    for step in steps:
        by_run.setdefault(run_of(owner(step)), []).append(step)
    rows = []
    for run_id, members in by_run.items():
        members.sort(key=lambda span: (span.started_at or earliest, span.span_id))
        for index, span in enumerate(members):
            data = span.data
            duration = (span.ended_at - span.started_at) if span.started_at and span.ended_at else timedelta()
            rows.append(Step(
                run_id=run_id, index=index, kind=span.kind, name=data["name"], span_id=span.span_id,
                agent=(owner(span).data.get("agent") if owner(span) is not None else "") or "",
                model=data["model"], input=data["input"], output=data["output"], error=data["error"],
                input_tokens=data["input_tokens"] + data["cache_read"] + data["cache_write"],
                output_tokens=data["output_tokens"], cost_usd=cost_of(data),
                duration_ms=max(int(duration.total_seconds() * 1000), 0), started_at=span.started_at or earliest,
            ))
    Step.objects.bulk_create(rows)
    for run_id in run_ids:
        notify_run(run_id)


def expire_stale(project) -> None:
    """A trace whose first span never arrives would look like a run in progress for ever."""
    cutoff = timezone.now() - IDLE
    waiting = Run.objects.filter(project=project, status=Run.Status.RUNNING, parent__isnull=True,
                                 metadata__recorded="by opentelemetry", started_at__lt=cutoff)
    for run in waiting[:50]:
        trace_id = run.metadata.get("trace_id", "")
        if not OtelSpan.objects.filter(project=project, trace_id=trace_id, received_at__gte=cutoff).exists():
            run.status, run.ended_at = Run.Status.FAILED, timezone.now()
            run.error = "No spans for 30 minutes and the trace's first span never arrived."
            run.save(update_fields=["status", "ended_at", "error"])


# ---- the endpoint ----


def reply(request, status=200, message=""):
    """Answer in the encoding the exporter used. An empty body is a valid, empty protobuf response."""
    if "json" in request.content_type:
        return JsonResponse({"message": message} if message else {}, status=status)
    return HttpResponse(message.encode() if status >= 400 else b"", status=status,
                        content_type="text/plain" if status >= 400 else "application/x-protobuf")


@csrf_exempt
def intake(request, signal: str, key: str = ""):
    if request.method != "POST":
        return HttpResponse(status=405)
    header = request.headers.get("Authorization", "")
    key = key or request.headers.get("x-agentdebug-key") or header.removeprefix("Bearer ").strip()
    project = Project.objects.filter(api_key=key).first() if key else None
    if project is None:
        return reply(request, 401, "Missing or invalid project API key.")
    if signal != "traces":
        return reply(request)  # metrics and logs are accepted and dropped

    body = request.body
    try:
        if request.headers.get("Content-Encoding", "").lower() == "gzip":
            body = gzip.decompress(body)
        if len(body) > MAX_BODY:
            return reply(request, 413, "The request is too large.")
        if "json" in request.content_type:
            payload, binary_ids = json.loads(body), False
        else:
            message = ExportTraceServiceRequest()
            message.ParseFromString(body)
            payload, binary_ids = MessageToDict(message), True
    except (ValueError, OSError, DecodeError):
        return reply(request, 400, "The body is not an OTLP trace export.")

    reduced = []
    for resource in payload.get("resourceSpans") or []:
        for scope in resource.get("scopeSpans") or []:
            for span in scope.get("spans") or []:
                item = reduce_span(span, binary_ids)
                if item is not None:
                    reduced.append(item)

    if project.redact_on_ingest:
        for item in reduced:
            for field in ("input", "output", "error"):
                if item["data"][field]:
                    item["data"][field] = REDACTOR(item["data"][field])

    with transaction.atomic():
        for item in reduced:
            OtelSpan.objects.update_or_create(
                project=project, trace_id=item["trace_id"], span_id=item["span_id"],
                defaults={key: item[key] for key in ("parent_id", "kind", "started_at", "ended_at", "data")},
            )
        for trace_id in sorted({item["trace_id"] for item in reduced}):
            rebuild_trace(project, trace_id)
        expire_stale(project)
    return reply(request)
