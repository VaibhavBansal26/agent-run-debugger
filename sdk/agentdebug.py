"""Tiny client for sending agent runs to the debugger. Standard library only.

    client = Client("http://127.0.0.1:8000", api_key)
    with client.run("answer question", input={"question": "..."}) as run:
        with run.step("llm", "plan", input=messages, model="claude-fable-5-2") as step:
            step.output = {...}
            step.usage(input_tokens=120, output_tokens=40, cost_usd=0.0012)

Or record Claude calls automatically (needs the `anthropic` package):

    claude = instrument(anthropic.Anthropic(), client)
    with client.run("answer question", input={"question": "..."}):
        claude.messages.create(...)        # recorded as an "llm" step

    @tool                                   # recorded as a "tool" step
    def lookup_order(order_id): ...

Mask customer data before it leaves your process:

    client = Client(url, api_key, redact=True)             # built-in rules
    client = Client(url, api_key, redact=Redactor(keys=["notes"]))

Several agents:

    with client.run("plan trip", agent="orchestrator"):
        with client.run("find flights", agent="researcher"):   # a sub-agent run,
            ...                                                # linked to its parent
        pool.submit(in_run(worker), ...)     # keep the open run in another thread
        send_to_other_service(handoff())     # there: client.run(..., parent=ticket)
"""

import contextvars
import functools
import inspect
import json
import re
import time
import urllib.request
import uuid
import warnings
from datetime import datetime, timezone

# The run that instrumented calls and @tool functions record into.
_current_run: "contextvars.ContextVar[Run | None]" = contextvars.ContextVar("agentdebug_run", default=None)
# The step that is open right now; a sub-agent run started inside it is shown under it.
_current_step: "contextvars.ContextVar[Step | None]" = contextvars.ContextVar("agentdebug_step", default=None)
# Label set with `as_agent(...)`, for agents that share one run.
_current_agent: "contextvars.ContextVar[str | None]" = contextvars.ContextVar("agentdebug_agent", default=None)


def _agent_label(run) -> str:
    return _current_agent.get() or (run.agent if run is not None else "") or ""


def _json_default(value):
    """Make SDK objects (pydantic models) and other odd values JSON-safe."""
    if isinstance(value, type):  # e.g. a pydantic class passed as output_format
        return value.__name__
    for method in ("to_dict", "model_dump"):
        if hasattr(value, method):
            return getattr(value, method)()
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    return str(value)


# ---------------------------------------------------------------------------
# Redaction (the same code as backend/traces/redact.py; see the notes there)
# ---------------------------------------------------------------------------

REDACTED = "[redacted]"

# Compared against the words of a key ("shippingAddress" -> shipping, address)
# and against each pair of neighbouring words joined ("api_key" -> apikey).
SENSITIVE_KEYS = frozenset("""
    password passwd pwd secret token authorization cookie apikey
    card cardnumber cvv cvc iban accountnumber routingnumber sortcode
    ssn passport taxid nationalid dob birth birthdate
    email phone mobile address street postcode zipcode zip
    firstname lastname fullname surname customername
""".split())


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, char in enumerate(reversed(digits)):
        n = int(char)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _card(match) -> str:
    digits = re.sub(r"\D", "", match.group())
    return "[card]" if _luhn_ok(digits) else match.group()


# Order matters: secrets and emails first, so later rules do not split them.
PATTERNS = (
    (re.compile(r"\b(?:sk|pk|rk|adb)[-_][A-Za-z0-9_-]{16,}"), "[secret]"),
    (re.compile(r"\b(Bearer|Token)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [secret]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"), "[email]"),
    # 13 to 19 digits, optionally grouped, that pass the card checksum.
    (re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])"), _card),
    (re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])"), "[ssn]"),
    # International with a leading +, or the North American 3-3-4 shape. Bare
    # runs of digits are left alone: they are usually order or tracking numbers.
    (re.compile(r"(?<![\w+])\+\d[\d\s().-]{7,16}\d(?!\d)"), "[phone]"),
    (re.compile(r"(?<![\d-])\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}(?![\d-])"), "[phone]"),
)

_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def _normalise(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


class Redactor:
    """`Redactor()(payload)` returns a redacted copy of the payload.

    keys      extra key names whose values are always masked, e.g. ["notes"]
    patterns  extra (regex, replacement) pairs applied to every string
    allow     key names to leave alone even though a built-in rule matches
    builtin   set False to use only your own keys and patterns
    """

    def __init__(self, keys=(), patterns=(), allow=(), builtin=True):
        self.keys = {_normalise(key) for key in keys} | (SENSITIVE_KEYS if builtin else frozenset())
        self.allow = {_normalise(key) for key in allow}
        self.patterns = (PATTERNS if builtin else ()) + tuple(
            (re.compile(pattern) if isinstance(pattern, str) else pattern, replacement)
            for pattern, replacement in patterns
        )

    def key_is_sensitive(self, key) -> bool:
        if not isinstance(key, str):
            return False
        whole = _normalise(key)
        if whole in self.allow:
            return False
        words = [word.lower() for word in _WORD.findall(key)]
        candidates = {whole, *words, *(a + b for a, b in zip(words, words[1:]))}
        return not candidates.isdisjoint(self.keys)

    def text(self, value: str) -> str:
        for pattern, replacement in self.patterns:
            value = pattern.sub(replacement, value)
        return value

    def __call__(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {
                key: REDACTED if self.key_is_sensitive(key) and item not in (None, "", [], {}) and item is not False
                and item is not True else self(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self(item) for item in value]
        return value


# The parts of a run or step that hold what the agent saw and said.
_PAYLOAD_FIELDS = ("input", "output", "error", "metadata")


class Client:
    def __init__(self, base_url: str, api_key: str, redact=False):
        """`redact` masks customer data and secrets before anything is sent, so
        it never leaves this process: True for the built-in rules, a
        `Redactor(...)` for your own, or any function taking and returning a
        JSON value. Names of runs, steps and agents are never redacted."""
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.redact = Redactor() if redact is True else (redact or None)

    def _prepare(self, body) -> bytes:
        if self.redact is None:
            return json.dumps(body, default=_json_default).encode()
        # Turn SDK objects into plain JSON first, so the rules see every value.
        plain = json.loads(json.dumps(body, default=_json_default))
        for item in plain if isinstance(plain, list) else [plain]:
            for field in _PAYLOAD_FIELDS:
                if item.get(field) is not None:
                    item[field] = self.redact(item[field])
        return json.dumps(plain).encode()

    def _post(self, path: str, body):
        return self._send(path, self._prepare(body))

    def _send(self, path: str, data: bytes):
        request = urllib.request.Request(
            f"{self.base_url}/api/ingest/{path}",
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def run(self, name: str, input=None, metadata=None, agent: str = "", parent=None) -> "Run":
        """Start a run. `agent` labels whose run it is.

        Started while another run of the same project is open, it becomes that
        run's sub-agent run, shown under the step that is open at that moment.
        `parent` overrides this: a ticket from `handoff()` (for a sub-agent in
        another process), a Run, or False to force a top-level run.
        """
        agent = agent or _current_agent.get() or ""
        body = {"name": name, "input": input, "metadata": metadata or {}, "agent": agent}
        if parent is None:
            current = _current_run.get()
            if current is not None and current.client.api_key == self.api_key:
                parent = handoff()
        elif isinstance(parent, Run):
            parent = {"run_id": parent.id, "span_id": ""}
        if parent:
            body["parent_run_id"] = parent["run_id"]
            body["parent_span"] = parent.get("span_id") or ""
        created = self._post("runs/", body)
        return Run(self, created["id"], agent)


class Run:
    def __init__(self, client: Client, run_id: str, agent: str = ""):
        self.client = client
        self.id = run_id
        self.agent = agent
        self.output = None

    def step(self, kind: str, name: str, input=None, model: str = "", agent: str = "") -> "Step":
        return Step(self, kind, name, input, model, agent)

    def __enter__(self):
        self._token = _current_run.set(self)
        # Steps of the run that started this one are not this run's steps, and
        # an `as_agent` label from outside does not apply inside a sub-agent.
        self._step_token = _current_step.set(None)
        self._agent_token = _current_agent.set(None)
        return self

    def __exit__(self, exc_type, exc, tb):
        _current_agent.reset(self._agent_token)
        _current_step.reset(self._step_token)
        _current_run.reset(self._token)
        body = {"status": "failed" if exc else "success", "output": self.output}
        if exc:
            body["error"] = f"{exc_type.__name__}: {exc}"
        self.client._post(f"runs/{self.id}/finish/", body)
        return False


class Step:
    def __init__(self, run: Run, kind: str, name: str, input, model: str, agent: str = ""):
        self.run = run
        self.span_id = uuid.uuid4().hex
        self.body = {
            "kind": kind, "name": name, "input": input, "model": model,
            "agent": agent or _agent_label(run), "span_id": self.span_id,
        }
        self.output = None

    def usage(self, input_tokens: int = 0, output_tokens: int = 0, cost_usd: float = 0.0):
        self.body.update(
            input_tokens=input_tokens, output_tokens=output_tokens, cost_usd=round(cost_usd, 6)
        )

    def __enter__(self):
        self.body["started_at"] = datetime.now(timezone.utc).isoformat()
        self._t0 = time.perf_counter()
        self._token = _current_step.set(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        _current_step.reset(self._token)
        self.body["duration_ms"] = int((time.perf_counter() - self._t0) * 1000)
        self.body["output"] = self.output
        if exc:
            self.body["error"] = f"{exc_type.__name__}: {exc}"
        self.run.client._post(f"runs/{self.run.id}/steps/", self.body)
        return False


# ---------------------------------------------------------------------------
# Several agents
# ---------------------------------------------------------------------------


class as_agent:
    """Label the steps recorded inside this block, for agents that share a run.

        with as_agent("researcher"):
            claude.messages.create(...)     # step labelled "researcher"
    """

    def __init__(self, name: str):
        self.name = name

    def __enter__(self):
        self._token = _current_agent.set(self.name)
        return self

    def __exit__(self, *exc_info):
        _current_agent.reset(self._token)
        return False


def handoff():
    """A small dict naming the open run and step, or None outside a run.

    Send it to a sub-agent in another process or service (it is plain JSON) and
    pass it there as `client.run(..., parent=ticket)`. That run is then shown
    under this step. Both sides must use the same project's API key.
    """
    run = _current_run.get()
    if run is None:
        return None
    step = _current_step.get()
    return {"run_id": run.id, "span_id": step.span_id if step is not None else ""}


def in_run(function):
    """Wrap a function so it keeps the run, step and agent label that are open
    now when it is called later in another thread.

        pool.submit(in_run(research), topic)

    Threads do not inherit these by themselves; asyncio tasks do.
    """
    captured = (_current_run.get(), _current_step.get(), _current_agent.get())

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        variables = (_current_run, _current_step, _current_agent)
        tokens = [variable.set(value) for variable, value in zip(variables, captured)]
        try:
            return function(*args, **kwargs)
        finally:
            for variable, token in zip(variables, tokens):
                variable.reset(token)

    return wrapper


# ---------------------------------------------------------------------------
# Automatic recording
# ---------------------------------------------------------------------------


def tool(function=None, *, name=None):
    """Decorator: record each call of a tool function as a "tool" step.

    Records into the run that is currently open (`with client.run(...)`).
    Outside a run the function is called normally and nothing is recorded.
    """

    def decorate(fn):
        step_name = name or fn.__name__
        signature = inspect.signature(fn)

        def arguments(args, kwargs):
            try:
                return dict(signature.bind(*args, **kwargs).arguments)
            except TypeError:
                return {"args": list(args), "kwargs": kwargs}

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                run = _current_run.get()
                if run is None:
                    return await fn(*args, **kwargs)
                with run.step("tool", step_name, input=arguments(args, kwargs)) as step:
                    step.output = await fn(*args, **kwargs)
                    return step.output

            return async_wrapper

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            run = _current_run.get()
            if run is None:
                return fn(*args, **kwargs)
            with run.step("tool", step_name, input=arguments(args, kwargs)) as step:
                step.output = fn(*args, **kwargs)
                return step.output

        return wrapper

    return decorate(function) if function is not None else decorate


# US dollars per million tokens: (input, output, cache read). Used for the cost
# estimate on each step. Models not listed are recorded with a cost of 0.
PRICES = {
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
}
CACHE_WRITE_MULTIPLIER = 1.25  # 5-minute cache writes cost 1.25x input


def _usage_numbers(model, usage):
    """(prompt tokens, output tokens, estimated cost) from a usage dict."""
    usage = usage or {}
    fresh = usage.get("input_tokens") or 0
    cache_read = usage.get("cache_read_input_tokens") or 0
    cache_write = usage.get("cache_creation_input_tokens") or 0
    output = usage.get("output_tokens") or 0
    cost = 0.0
    if model in PRICES:
        input_price, output_price, cache_read_price = PRICES[model]
        cost = (
            fresh * input_price
            + cache_write * input_price * CACHE_WRITE_MULTIPLIER
            + cache_read * cache_read_price
            + output * output_price
        ) / 1_000_000
    return fresh + cache_read + cache_write, output, cost


def _to_dict(message):
    """A message or content block as a plain dict, or None if it is neither."""
    if not isinstance(message, dict):
        message = _json_default(message)
    return message if isinstance(message, dict) else None


class _Recorder:
    """Records one Claude request as an "llm" step. Never raises into the agent."""

    def __init__(self, debug_client, method_name, kwargs):
        self.debug_client = debug_client
        self.method_name = method_name
        self.kwargs = kwargs
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.t0 = time.perf_counter()
        self.done = False

    def finish(self, message=None, error=None):
        if self.done:
            return
        self.done = True
        try:
            self._send(_to_dict(message) if message is not None else None, error)
        except Exception as problem:  # the debugger must not break the agent
            warnings.warn(f"agentdebug: could not record a Claude call: {problem}", stacklevel=2)

    def _send(self, message, error):
        message = message or {}
        # The response names the model that answered, which can differ from the
        # one requested (aliases, refusal fallbacks).
        model = message.get("model") or self.kwargs.get("model") or ""
        prompt_tokens, output_tokens, cost = _usage_numbers(model, message.get("usage"))
        run = _current_run.get()
        body = {
            "kind": "llm",
            "name": self.method_name,
            "agent": _agent_label(run),
            "model": str(model),
            "input": {key: value for key, value in self.kwargs.items() if key != "model"},
            "output": (
                {"content": message.get("content"), "stop_reason": message.get("stop_reason")}
                if message
                else None
            ),
            "error": f"{type(error).__name__}: {error}" if error else "",
            "input_tokens": prompt_tokens,
            "output_tokens": output_tokens,
            "cost_usd": round(cost, 6),
            "duration_ms": int((time.perf_counter() - self.t0) * 1000),
            "started_at": self.started_at,
        }
        if run is not None:
            run.client._post(f"runs/{run.id}/steps/", body)
            return
        # No run is open: give this call a run of its own.
        created = self.debug_client._post(
            "runs/", {"name": self.method_name, "input": body["input"], "agent": body["agent"]}
        )
        self.debug_client._post(f"runs/{created['id']}/steps/", body)
        self.debug_client._post(
            f"runs/{created['id']}/finish/",
            {"status": "failed" if error else "success", "output": body["output"], "error": body["error"]},
        )


class _EventStream:
    """Wraps `create(stream=True)`: passes events through and rebuilds the message."""

    def __init__(self, stream, recorder):
        self._stream = stream
        self._recorder = recorder
        self._message = None
        self._partial_json = {}

    def _observe(self, event):
        kind = getattr(event, "type", None)
        if kind == "message_start":
            self._message = _to_dict(event.message)
            self._message["content"] = []
        elif self._message is None:
            return
        elif kind == "content_block_start":
            self._message["content"].append(_to_dict(event.content_block))
        elif kind == "content_block_delta":
            block, delta = self._message["content"][event.index], event.delta
            if delta.type == "text_delta":
                block["text"] = block.get("text", "") + delta.text
            elif delta.type == "thinking_delta":
                block["thinking"] = block.get("thinking", "") + delta.thinking
            elif delta.type == "input_json_delta":
                self._partial_json[event.index] = self._partial_json.get(event.index, "") + delta.partial_json
        elif kind == "content_block_stop":
            text = self._partial_json.pop(event.index, "")
            if text:
                try:
                    self._message["content"][event.index]["input"] = json.loads(text)
                except ValueError:  # cut off mid-way; keep what arrived
                    self._message["content"][event.index]["input"] = text
        elif kind == "message_delta":
            self._message["stop_reason"] = event.delta.stop_reason
            self._message["usage"] = {**(self._message.get("usage") or {}),
                                      **{k: v for k, v in _to_dict(event.usage).items() if v is not None}}

    def __iter__(self):
        try:
            for event in self._stream:
                try:
                    self._observe(event)
                except Exception:
                    pass  # an unexpected event shape must not break the agent's stream
                yield event
        except BaseException as error:
            self._recorder.finish(self._message, error if isinstance(error, Exception) else None)
            raise
        self._recorder.finish(self._message)

    def __enter__(self):
        self._stream.__enter__()
        return self

    def __exit__(self, *exc_info):
        self._recorder.finish(self._message, exc_info[1] if isinstance(exc_info[1], Exception) else None)
        return self._stream.__exit__(*exc_info)

    def close(self):
        self._recorder.finish(self._message)
        self._stream.close()

    def __getattr__(self, name):
        return getattr(self._stream, name)


class _StreamManager:
    """Wraps the `with client.messages.stream(...) as stream:` helper."""

    def __init__(self, manager, recorder):
        self._manager = manager
        self._recorder = recorder
        self._stream = None

    def __enter__(self):
        try:
            self._stream = self._manager.__enter__()
        except Exception as error:
            self._recorder.finish(error=error)
            raise
        return self._stream

    def __exit__(self, exc_type, exc, tb):
        message = None
        try:
            # What has arrived so far; complete if the caller read the whole stream.
            message = self._stream.current_message_snapshot
        except Exception:
            pass
        self._recorder.finish(message, exc if isinstance(exc, Exception) else None)
        return self._manager.__exit__(exc_type, exc, tb)


def _wrap_method(resource, method_name, label, debug_client):
    original = getattr(resource, method_name)

    async def finish_async(awaitable, recorder, streaming):
        try:
            message = await awaitable
        except Exception as error:
            recorder.finish(error=error)
            raise
        if not streaming:  # async event streams are passed through unrecorded
            recorder.finish(message)
        return message

    @functools.wraps(original)
    def call(*args, **kwargs):
        recorder = _Recorder(debug_client, label, kwargs)
        try:
            result = original(*args, **kwargs)
        except Exception as error:
            recorder.finish(error=error)
            raise
        if inspect.isawaitable(result):  # AsyncAnthropic
            return finish_async(result, recorder, bool(kwargs.get("stream")))
        if method_name == "stream":
            # The async client's stream helper has no __enter__; leave it alone.
            return _StreamManager(result, recorder) if hasattr(result, "__enter__") else result
        if kwargs.get("stream"):
            return _EventStream(result, recorder)
        recorder.finish(result)
        return result

    setattr(resource, method_name, call)


def instrument(anthropic_client, debug_client):
    """Record every Claude request made through `anthropic_client`.

    Patches `messages.create`, `messages.parse` and `messages.stream`, and the
    same three under `beta.messages`, on this client object only. Returns the
    same client. Calls made inside `with debug_client.run(...)` become steps of
    that run; a call made outside any run gets a run of its own.

    Works with `anthropic.Anthropic`. With `anthropic.AsyncAnthropic`, `create`
    and `parse` are recorded but streamed responses are not. The beta tool
    runner makes its requests another way and is not recorded.
    """
    if getattr(anthropic_client, "_agentdebug_instrumented", False):
        return anthropic_client
    for prefix, resource in (("messages", anthropic_client.messages),
                             ("beta.messages", anthropic_client.beta.messages)):
        for method_name in ("create", "parse", "stream"):
            if hasattr(resource, method_name):
                _wrap_method(resource, method_name, f"{prefix}.{method_name}", debug_client)
    anthropic_client._agentdebug_instrumented = True
    return anthropic_client
