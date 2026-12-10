"""Proxy mode: record an agent written in any language.

The agent sets its Anthropic base URL to

    <this backend>/proxy/<project API key>

and changes nothing else. Each request is forwarded to the Claude API as it
is, the response is returned as it is, and requests to /v1/messages are
recorded on the way through: grouped into runs by the conversation they carry,
with tool steps read from the messages. Everything else under the base URL
(token counting, models, files, batches) is forwarded without being recorded.

The agent's Anthropic credentials pass through in the request headers. They are
sent on to the Claude API and are never stored, logged or recorded.
"""

import hashlib
import json
import time
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

import httpx2
from agentdebug.core import CACHE_WRITE_MULTIPLIER, PRICES
from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import Project, Run, Step
from .redact import Redactor
from .stream import notify_run

REDACTOR = Redactor()
IDLE = timedelta(minutes=30)  # a proxied run with no activity for this long is given up on
# Upstream failures an SDK retries by itself. The run stays open for the retry.
RETRYABLE = {408, 409, 429, 500, 502, 503, 504, 529}
# Never forwarded in either direction: they describe one hop, not the message.
HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
    "transfer-encoding", "upgrade", "host", "content-length", "accept-encoding", "content-encoding",
}

_http = None


def http() -> httpx2.Client:
    global _http
    if _http is None:
        # Long read timeout: a non-streamed reply can take minutes.
        _http = httpx2.Client(timeout=httpx2.Timeout(600.0, connect=10.0))
    return _http


def api_error(status: int, kind: str, message: str) -> JsonResponse:
    """An error in the Claude API's own shape, so SDKs report it properly."""
    return JsonResponse({"type": "error", "error": {"type": kind, "message": message}}, status=status)


# ---- the conversation -> run bookkeeping ----


def fingerprints(body: dict) -> list:
    """One fingerprint per prefix of the conversation: entry k-1 identifies the
    system prompt plus the first k messages. cache_control markers are ignored,
    because agents move them from turn to turn."""

    def clean(value):
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items() if key != "cache_control"}
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    digest = hashlib.sha1(json.dumps(clean(body.get("system")), sort_keys=True).encode())
    prints = []
    messages = body.get("messages")
    for message in messages if isinstance(messages, list) else []:
        digest = hashlib.sha1(digest.digest() + json.dumps(clean(message), sort_keys=True).encode())
        prints.append(digest.hexdigest())
    return prints


def blocks(body: dict, kind: str) -> list:
    found = []
    messages = body.get("messages")
    for message in messages if isinstance(messages, list) else []:
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == kind:
                found.append(block)
    return found


def first_user_text(body: dict) -> str:
    messages = body.get("messages")
    for message in messages if isinstance(messages, list) else []:
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "text":
                    return block.get("text") or ""
    return ""


def redacted(project, value):
    return REDACTOR(value) if project.redact_on_ingest and value is not None else value


def add_steps(run, steps: list) -> None:
    """Append steps to a run. The caller holds the run's row lock."""
    last = run.steps.aggregate(m=Max("index"))["m"]
    start = 0 if last is None else last + 1
    Step.objects.bulk_create([Step(run=run, index=start + i, **step) for i, step in enumerate(steps)])


def open_run(project, body: dict, agent: str):
    """Find the run this request continues, or start one. Records the tool
    steps the request answers. Returns the run."""
    prints = fingerprints(body)
    answered = {block.get("tool_use_id") for block in blocks(body, "tool_result")}
    now = timezone.now()
    with transaction.atomic():
        proxied = Run.objects.select_for_update().filter(project=project, status=Run.Status.RUNNING).exclude(proxy_prefix="")
        for stale in proxied.filter(proxy_touched__lt=now - IDLE):
            stale.status, stale.ended_at, stale.proxy_prefix = Run.Status.FAILED, now, ""
            stale.error = "No request for 30 minutes; the agent probably stopped."
            stale.save(update_fields=["status", "ended_at", "proxy_prefix", "error"])
            notify_run(stale.pk)

        run = None
        candidates = list(proxied.filter(proxy_prefix__in=prints)) if prints else []
        # A run whose conversation this request extends, longest match first. Two
        # users can send identical openings, so prefer the run whose tool calls
        # these messages answer. The same conversation again is a retry, and
        # only continues a run whose last request failed.
        for length in range(len(prints), 0, -1):
            matching = [c for c in candidates if c.proxy_prefix == prints[length - 1]]
            if length == len(prints):
                matching = [c for c in matching if c.proxy_state.get("retry")]
            if matching:
                run = next((c for c in matching if answered & set(c.proxy_state.get("tools", {}))), matching[0])
                break

        if run is None:
            text = " ".join(REDACTOR.text(first_user_text(body)).split())
            run = Run.objects.create(
                project=project,
                name=(text[:80] + "…" if len(text) > 80 else text) or "Claude call",
                agent=agent,
                input=redacted(project, {"system": body.get("system"), "messages": body.get("messages")}),
                metadata={"recorded": "by proxy"},
                proxy_state={},
            )

        # Tool steps: each tool_result that answers a tool_use from the last reply.
        wanted = run.proxy_state.get("tools", {})
        replied_at = run.proxy_state.get("replied_at")
        gap_ms = int((now.timestamp() - replied_at) * 1000) if replied_at else 0
        steps = []
        for block in blocks(body, "tool_result"):
            use = wanted.pop(block.get("tool_use_id"), None)
            if use is not None:
                steps.append({
                    "kind": Step.Kind.TOOL,
                    "name": (use.get("name") or "tool")[:300],
                    "agent": run.agent,
                    "input": redacted(project, use.get("input")),
                    "output": redacted(project, block.get("content")),
                    "error": "The tool reported an error (is_error)." if block.get("is_error") else "",
                    # Read from the conversation, so the time is the whole gap
                    # between Claude's reply and this request.
                    "duration_ms": max(gap_ms, 0),
                    "started_at": datetime.fromtimestamp(replied_at, tz=dt_timezone.utc) if replied_at else now,
                })
        if steps:
            add_steps(run, steps)
        run.proxy_prefix = prints[-1] if prints else hashlib.sha1(str(run.pk).encode()).hexdigest()
        run.proxy_state = {"tools": {}, "retry": False}
        run.proxy_touched = now
        run.save(update_fields=["proxy_prefix", "proxy_state", "proxy_touched"])
        notify_run(run.pk)
    return run


def cost_of(model: str, usage: dict) -> tuple:
    """(prompt tokens, output tokens, estimated cost in USD)."""
    usage = usage or {}
    fresh = usage.get("input_tokens") or 0
    cache_read = usage.get("cache_read_input_tokens") or 0
    cache_write = usage.get("cache_creation_input_tokens") or 0
    output = usage.get("output_tokens") or 0
    cost = 0.0
    if model in PRICES:
        input_price, output_price, cache_read_price = PRICES[model]
        cost = (fresh * input_price + cache_write * input_price * CACHE_WRITE_MULTIPLIER
                + cache_read * cache_read_price + output * output_price) / 1_000_000
    return fresh + cache_read + cache_write, output, round(cost, 6)


def record_reply(run_id, project, body: dict, started, status: int, message: dict | None, error: str) -> None:
    """Store the model call as a step and move the run on. Never raises."""
    try:
        message = message or {}
        model = message.get("model") or body.get("model") or ""
        prompt_tokens, output_tokens, cost = cost_of(model, message.get("usage"))
        now = timezone.now()
        content = message.get("content")
        content = content if isinstance(content, list) else []
        stop = message.get("stop_reason")
        with transaction.atomic():
            run = Run.objects.select_for_update().get(pk=run_id)
            add_steps(run, [{
                "kind": Step.Kind.LLM,
                "name": "messages",
                "agent": run.agent,
                "model": str(model)[:100],
                "input": redacted(project, {key: value for key, value in body.items() if key != "model"}),
                "output": redacted(project, {"content": content, "stop_reason": stop}) if message else None,
                "error": redacted(project, error),
                "input_tokens": prompt_tokens,
                "output_tokens": output_tokens,
                "cost_usd": cost,
                "duration_ms": int((now - started).total_seconds() * 1000),
                "started_at": started,
            }])
            run.proxy_touched = now
            if error and status in RETRYABLE:
                run.proxy_state = {"tools": {}, "retry": True}   # the SDK will send it again
            elif error:
                run.status, run.ended_at, run.error, run.proxy_prefix = Run.Status.FAILED, now, redacted(project, error), ""
            elif stop in ("tool_use", "pause_turn"):
                run.proxy_state = {
                    "tools": {b["id"]: {"name": b.get("name"), "input": b.get("input")}
                              for b in content if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id")},
                    "retry": False,
                    "replied_at": now.timestamp(),
                }
            else:
                text = "".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text")
                run.status, run.ended_at, run.proxy_prefix = Run.Status.SUCCESS, now, ""
                run.output = redacted(project, {"text": text, "stop_reason": stop})
            run.save()
            notify_run(run.pk)
    except Exception:  # recording must never break the agent's request
        import logging
        logging.getLogger(__name__).exception("proxy: could not record a reply")


class StreamedMessage:
    """Rebuilds the final message from the server-sent events of a streamed reply."""

    def __init__(self):
        self.message = None
        self.error = ""
        self._buffer = b""
        self._json = {}

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            line = line.strip()
            if line.startswith(b"data:"):
                try:
                    self._event(json.loads(line[5:]))
                except Exception:
                    pass  # an event we do not understand must not stop the relay

    def _event(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "message_start":
            self.message = {**event["message"], "content": []}
        elif kind == "error":
            detail = event.get("error") or {}
            self.error = f"{detail.get('type', 'error')}: {detail.get('message', '')}"
        elif self.message is None:
            return
        elif kind == "content_block_start":
            self.message["content"].append(dict(event["content_block"]))
        elif kind == "content_block_delta":
            block, delta = self.message["content"][event["index"]], event["delta"]
            if delta.get("type") == "text_delta":
                block["text"] = block.get("text", "") + delta["text"]
            elif delta.get("type") == "thinking_delta":
                block["thinking"] = block.get("thinking", "") + delta["thinking"]
            elif delta.get("type") == "input_json_delta":
                self._json[event["index"]] = self._json.get(event["index"], "") + delta["partial_json"]
        elif kind == "content_block_stop":
            text = self._json.pop(event["index"], "")
            if text:
                try:
                    self.message["content"][event["index"]]["input"] = json.loads(text)
                except ValueError:  # cut off part-way; keep what arrived
                    self.message["content"][event["index"]]["input"] = text
        elif kind == "message_delta":
            self.message["stop_reason"] = (event.get("delta") or {}).get("stop_reason")
            usage = {k: v for k, v in (event.get("usage") or {}).items() if v is not None}
            self.message["usage"] = {**(self.message.get("usage") or {}), **usage}


# ---- the view ----


def error_text(status: int, payload) -> str:
    detail = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(detail, dict):
        return f"{status} {detail.get('type', 'error')}: {detail.get('message', '')}"
    return f"The Claude API answered {status}."


@csrf_exempt
def proxy(request, rest: str):
    # The project key is the first part of the path, or the x-agentdebug-key header.
    key, _, path = rest.partition("/")
    if not key.startswith("adb_"):
        key, path = request.headers.get("x-agentdebug-key", ""), rest
    project = Project.objects.filter(api_key=key).first() if key else None
    if project is None:
        return api_error(401, "authentication_error",
                         "Agent Run Debugger proxy: missing or invalid project key in the base URL.")

    headers = {
        name: value for name, value in request.headers.items()
        if name.lower() not in HOP_HEADERS and not name.lower().startswith("x-agentdebug-") and value
    }
    headers["accept-encoding"] = "identity"
    url = f"{settings.ANTHROPIC_UPSTREAM_URL.rstrip('/')}/{path}"
    if request.META.get("QUERY_STRING"):
        url += "?" + request.META["QUERY_STRING"]
    raw = request.body

    body = None
    if request.method == "POST" and path.rstrip("/").endswith("v1/messages"):
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
    run = None
    if isinstance(body, dict):
        try:
            run = open_run(project, body, request.headers.get("x-agentdebug-agent", "")[:100])
        except Exception:
            import logging
            logging.getLogger(__name__).exception("proxy: could not open a run")
    started = timezone.now()

    def recorded(status, message, error):
        if run is not None:
            record_reply(run.pk, project, body, started, status, message, error)

    try:
        upstream = http().send(http().build_request(request.method, url, headers=headers, content=raw), stream=True)
    except httpx2.HTTPError as problem:
        recorded(502, None, f"Could not reach the Claude API: {type(problem).__name__}")
        return api_error(502, "api_error", f"Agent Run Debugger proxy could not reach the Claude API: {type(problem).__name__}")

    passed = {name: value for name, value in upstream.headers.items() if name.lower() not in HOP_HEADERS}
    content_type = upstream.headers.get("content-type", "")

    if "text/event-stream" in content_type:
        rebuilt = StreamedMessage()

        def relay():
            failure = ""
            try:
                for chunk in upstream.iter_bytes():
                    rebuilt.feed(chunk)
                    yield chunk
            except httpx2.HTTPError as problem:
                failure = f"The stream from the Claude API broke: {type(problem).__name__}"
            except GeneratorExit:
                failure = "The agent closed the stream before the reply finished."
                raise
            finally:
                upstream.close()
                recorded(upstream.status_code, rebuilt.message, rebuilt.error or failure)

        response = StreamingHttpResponse(relay(), status=upstream.status_code)
        passed["Cache-Control"] = "no-cache"
        passed["X-Accel-Buffering"] = "no"
    else:
        try:
            data = upstream.read()
        finally:
            upstream.close()
        if run is not None:
            try:
                payload = json.loads(data)
            except ValueError:
                payload = None
            if upstream.status_code >= 400:
                recorded(upstream.status_code, None, error_text(upstream.status_code, payload))
            else:
                recorded(upstream.status_code, payload if isinstance(payload, dict) else None, "")
        response = HttpResponse(data, status=upstream.status_code)

    for name, value in passed.items():
        response[name] = value
    return response
