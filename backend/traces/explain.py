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
        "culprit_step": {
            "anyOf": [{"type": "integer"}, {"type": "null"}],
            "description": "Index of the earliest step that caused the problem, or null if none or unknown.",
        },
        "root_cause": {"type": "string", "description": "Why it happened."},
        "evidence": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Short points citing step indexes and the recorded values that support the cause.",
        },
        "suggested_fix": {"type": "string", "description": "What the developer should change."},
    },
    "required": ["summary", "culprit_step", "root_cause", "evidence", "suggested_fix"],
    "additionalProperties": False,
}


class ExplainError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def build_trace(run) -> str:
    """The whole run as JSON. Payloads are sent in full, never truncated."""
    return json.dumps(
        {
            "name": run.name,
            "status": run.status,
            "input": run.input,
            "output": run.output,
            "error": run.error,
            "metadata": run.metadata,
            "steps": [
                {
                    "index": step.index,
                    "kind": step.kind,
                    "name": step.name,
                    "model": step.model,
                    "input": step.input,
                    "output": step.output,
                    "error": step.error,
                    "duration_ms": step.duration_ms,
                }
                for step in run.steps.all()
            ],
        },
        indent=1,
        default=str,
    )


def explain_run(run, client: anthropic.Anthropic | None = None) -> tuple[dict, str]:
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
            messages=[{"role": "user", "content": f"<run>\n{build_trace(run)}\n</run>"}],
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
    return json.loads(text), response.model
