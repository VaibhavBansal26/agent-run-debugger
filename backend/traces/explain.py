"""Ask Claude to explain why an agent run went wrong."""

import json

import anthropic

MODEL = "claude-opus-5-5"

SYSTEM = """\
You are debugging a run of an AI agent. You are given the run's input, final \
output or error, and every recorded step in order: model calls ("llm") and tool \
calls ("tool"), each with its input, output and any error.

Work out what went wrong and where. A run marked "failed" stopped on an error. A \
run marked "success" may still have produced a wrong or unhelpful result, for \
example because a tool returned bad data that a later step trusted. Trace the \
problem back to the earliest step that caused it, which is often earlier than \
the step where the error surfaced.

The run may be the top of a multi-agent tree. A step can carry "sub_agent_runs": runs of other agents that were started from that step, each with its own "run_id", "agent" label and steps, nested to any depth. Runs listed under the top-level "sub_agent_runs_not_tied_to_a_step" were started by this run outside any recorded step. Follow the problem into those runs: the cause of an orchestrator's failure is often a step inside a sub-agent. Report the culprit as the "run_id" of the run that contains it plus the step index within that run.

Base every claim on the recorded data and quote the values that show it. If the \
trace does not contain enough information to identify a cause, say so plainly \
rather than guessing. If nothing went wrong, say that.

The reader is the developer of this agent. Write plainly and briefly."""

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": "One or two sentences: what went wrong, or that nothing did.",
        },
        "culprit_run_id": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "description": "run_id of the run that contains the culprit step: the top run or one of its "
            "sub-agent runs. Null if there is no culprit step.",
        },
        "culprit_step": {
            "anyOf": [{"type": "integer"}, {"type": "null"}],
            "description": "Index, within that run, of the earliest step that caused the problem, "
            "or null if none or unknown.",
        },
        "root_cause": {"type": "string", "description": "Why it happened."},
        "evidence": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Short points citing step indexes and the recorded values that support the cause.",
        },
        "suggested_fix": {"type": "string", "description": "What the developer should change."},
    },
    "required": ["summary", "culprit_run_id", "culprit_step", "root_cause", "evidence", "suggested_fix"],
    "additionalProperties": False,
}


class ExplainError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def build_trace(run, descendants=()) -> str:
    """The run and every sub-agent run below it as JSON. Payloads are sent in
    full, never truncated."""
    children: dict = {}
    for child in descendants:
        children.setdefault(child.parent_id, []).append(child)

    def node(current) -> dict:
        steps = list(current.steps.all())
        spans = {step.span_id for step in steps if step.span_id}
        by_span: dict = {}
        loose = []
        for child in children.get(current.pk, []):
            if child.parent_span in spans:
                by_span.setdefault(child.parent_span, []).append(child)
            else:
                loose.append(child)

        def step_data(step) -> dict:
            data = {
                "index": step.index,
                "kind": step.kind,
                "name": step.name,
                "agent": step.agent,
                "model": step.model,
                "input": step.input,
                "output": step.output,
                "error": step.error,
                "duration_ms": step.duration_ms,
            }
            if step.span_id in by_span:
                data["sub_agent_runs"] = [node(child) for child in by_span[step.span_id]]
            return data

        data = {
            "run_id": str(current.pk),
            "name": current.name,
            "agent": current.agent,
            "status": current.status,
            "input": current.input,
            "output": current.output,
            "error": current.error,
            "metadata": current.metadata,
            "steps": [step_data(step) for step in steps],
        }
        if loose:
            data["sub_agent_runs_not_tied_to_a_step"] = [node(child) for child in loose]
        return data

    return json.dumps(node(run), indent=1, default=str)


def explain_run(run, client: anthropic.Anthropic | None = None, descendants=()) -> tuple[dict, str]:
    """Return (explanation, model that wrote it). Raises ExplainError on failure."""
    try:
        # Credentials come from the environment: ANTHROPIC_API_KEY, or an
        # `ant auth login` profile.
        client = client or anthropic.Anthropic()
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            # If the model declines on policy grounds, the API retries on a
            # fallback model inside the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": f"<run>\n{build_trace(run, descendants)}\n</run>"}],
        )
    except anthropic.AuthenticationError:
        raise ExplainError("Claude rejected the credentials. Check ANTHROPIC_API_KEY.", 503)
    except anthropic.PermissionDeniedError as error:
        raise ExplainError(f"These credentials cannot use {MODEL}: {error.message}", 503)
    except anthropic.RateLimitError:
        raise ExplainError("Claude is rate limiting this account. Try again shortly.", 503)
    except anthropic.BadRequestError as error:
        # Includes a trace too large for the context window.
        raise ExplainError(f"Claude rejected the request: {error.message}")
    except anthropic.APIStatusError as error:
        raise ExplainError(f"Claude API error {error.status_code}: {error.message}")
    except anthropic.APIConnectionError:
        raise ExplainError("Could not reach the Claude API.", 503)
    except TypeError as error:
        # The SDK raises a bare TypeError when it finds no credentials at all.
        if "authentication" not in str(error):
            raise
        raise ExplainError(
            "No Claude credentials found. Set ANTHROPIC_API_KEY (or run `ant auth login`) "
            "and restart the backend.",
            503,
        )

    if response.stop_reason == "refusal":
        raise ExplainError("Claude declined to analyse this run.")
    if response.stop_reason == "max_tokens":
        raise ExplainError("The explanation was cut off before it finished.")
    text = next((block.text for block in response.content if block.type == "text"), None)
    if text is None:
        raise ExplainError("Claude returned no explanation.")
    explanation = json.loads(text)
    # Keep only a run id that is really in this tree, so the UI can link to it.
    known = {str(run.pk), *(str(child.pk) for child in descendants)}
    if explanation.get("culprit_run_id") not in known:
        explanation["culprit_run_id"] = str(run.pk) if explanation.get("culprit_step") is not None else None
    return explanation, response.model
