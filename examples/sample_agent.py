"""A simulated support agent that sends runs to the debugger.

No model API key is needed: the "model" and tools here are scripted, so the
runs are repeatable and useful for trying the timeline and the run diff.

    python examples/sample_agent.py --api-key <key> --scenario all
    python examples/sample_agent.py --api-key <key> --scenario success --pace 3
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdk"))
from agentdebug import Client  # noqa: E402

MODEL = "claude-fable-5-2"
QUESTION = "Where is order 1042 and when will it arrive?"


class ToolError(Exception):
    pass


def lookup_order(order_id, scenario):
    time.sleep(0.12 + PACE)
    if scenario == "failed":
        raise ToolError(f"orders-db timeout after 5000 ms (order_id={order_id})")
    carrier = "DHL" if scenario != "wrong_carrier" else "UPS"
    return {"order_id": order_id, "status": "shipped", "carrier": carrier, "tracking": "JD0146000"}


def track_parcel(carrier, tracking):
    time.sleep(0.2 + PACE)
    if carrier != "DHL":
        return {"found": False, "reason": f"tracking number not recognised by {carrier}"}
    return {"found": True, "location": "Leipzig hub", "eta": "2026-12-12"}


PACE = 0.0  # extra seconds before each step, set with --pace to watch a run live


def run_agent(client, scenario):
    with client.run("order status question", input={"question": QUESTION},
                    metadata={"scenario": scenario, "agent_version": "0.1"}) as run:
        messages = [{"role": "user", "content": QUESTION}]

        with run.step("llm", "plan", input=messages, model=MODEL) as step:
            time.sleep(0.3 + PACE)
            step.output = {"tool_call": {"name": "lookup_order", "args": {"order_id": 1042}}}
            step.usage(412, 38, 0.0019)

        with run.step("tool", "lookup_order", input={"order_id": 1042}) as step:
            order = lookup_order(1042, scenario)
            step.output = order

        with run.step("llm", "decide next tool", input=messages + [{"role": "tool", "content": order}],
                      model=MODEL) as step:
            time.sleep(0.25 + PACE)
            step.output = {"tool_call": {"name": "track_parcel",
                                         "args": {"carrier": order["carrier"], "tracking": order["tracking"]}}}
            step.usage(530, 44, 0.0024)

        with run.step("tool", "track_parcel",
                      input={"carrier": order["carrier"], "tracking": order["tracking"]}) as step:
            parcel = track_parcel(order["carrier"], order["tracking"])
            step.output = parcel

        with run.step("llm", "final answer", input=messages + [{"role": "tool", "content": parcel}],
                      model=MODEL) as step:
            time.sleep(0.35 + PACE)
            if parcel["found"]:
                answer = f"Order 1042 is at the {parcel['location']} and should arrive on {parcel['eta']}."
            else:
                answer = "I could not find tracking details for order 1042."
            step.output = {"text": answer}
            step.usage(655, 61, 0.0031)

        run.output = {"answer": answer}
        return run.id


SCENARIOS = ["success", "wrong_carrier", "failed"]

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--scenario", default="all", choices=SCENARIOS + ["all"])
    parser.add_argument("--pace", type=float, default=0.0,
                        help="extra seconds per step, to watch the run arrive live")
    args = parser.parse_args()
    PACE = args.pace

    client = Client(args.url, args.api_key)
    for scenario in SCENARIOS if args.scenario == "all" else [args.scenario]:
        try:
            print(scenario, run_agent(client, scenario))
        except ToolError as error:
            print(scenario, "failed as scripted:", error)
