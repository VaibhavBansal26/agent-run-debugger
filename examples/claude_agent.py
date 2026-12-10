"""A real Claude agent whose calls are recorded automatically.

Unlike sample_agent.py this calls the Claude API, so it needs credentials
(ANTHROPIC_API_KEY, or `ant auth login`) and each run is billed to your account.
Run it from the backend folder, which has the `anthropic` package installed:

    uv run python ../examples/claude_agent.py --api-key <debugger project key>

Nothing below mentions steps: instrument() records every Claude request and
@tool records every tool call into the run that is open.
"""

import argparse
import json
import sys
from pathlib import Path

import anthropic

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdk"))
from agentdebug import Client, instrument, tool  # noqa: E402

MODEL = "claude-opus-5-5"

TOOLS = [
    {
        "name": "lookup_order",
        "description": "Look up an order by its number. Returns its status, carrier and tracking number.",
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "integer"}},
            "required": ["order_id"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "track_parcel",
        "description": "Get a parcel's current location and expected delivery date from its carrier.",
        "input_schema": {
            "type": "object",
            "properties": {"carrier": {"type": "string"}, "tracking": {"type": "string"}},
            "required": ["carrier", "tracking"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


@tool
def lookup_order(order_id):
    # Stand-in data; a real agent would query its order system here.
    return {"order_id": order_id, "status": "shipped", "carrier": "DHL", "tracking": "JD0146000"}


@tool
def track_parcel(carrier, tracking):
    if carrier != "DHL":
        return {"found": False, "reason": f"tracking number not recognised by {carrier}"}
    return {"found": True, "location": "Leipzig hub", "eta": "2026-12-12"}


HANDLERS = {"lookup_order": lookup_order, "track_parcel": track_parcel}


def answer(claude, question):
    messages = [{"role": "user", "content": question}]
    while True:
        response = claude.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system="You answer customer questions about orders. Use the tools to look things up.",
            tools=TOOLS,
            messages=messages,
            # If the model declines on policy grounds, the API retries on a
            # fallback model inside the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            return "Claude declined to answer this question."
        if response.stop_reason == "max_tokens":
            raise RuntimeError("The reply was cut off before it finished.")

        # Keep the whole assistant turn, including thinking and tool_use blocks.
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason == "pause_turn":
            continue

        calls = [block for block in response.content if block.type == "tool_use"]
        if not calls:
            return "".join(block.text for block in response.content if block.type == "text")

        results = []
        for call in calls:
            try:
                content, failed = json.dumps(HANDLERS[call.name](**call.input)), False
            except Exception as error:  # tell Claude, so it can recover or explain
                content, failed = f"{type(error).__name__}: {error}", True
            results.append({"type": "tool_result", "tool_use_id": call.id,
                            "content": content, "is_error": failed})
        # All results for one turn go back in a single user message.
        messages.append({"role": "user", "content": results})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-key", required=True, help="debugger project key, not your Anthropic key")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--question", default="Where is order 1042 and when will it arrive?")
    args = parser.parse_args()

    debug = Client(args.url, args.api_key)
    claude = instrument(anthropic.Anthropic(), debug)

    with debug.run("order status question", input={"question": args.question},
                   metadata={"agent": "claude_agent.py"}) as run:
        reply = answer(claude, args.question)
        run.output = {"answer": reply}
    print(reply)
    print("run:", run.id)
