"""A scripted multi-agent system, to show how the debugger records one.

No model is called: every "llm" step is canned, so this is free to run.

    python3 examples/multi_agent.py --api-key <project key> --scenario all

An orchestrator answers "which laptop should we buy?" with three kinds of help:

  researcher  two sub-agents run in parallel threads, one per laptop. Each has
              its own run, shown under the orchestrator step that started it.
  pricing     a sub-agent "in another service": it is handed a ticket (plain
              JSON) and attaches its run to the orchestrator's with it.
  critic      shares the orchestrator's run; its steps just carry its label.

Scenarios:
  success      everything works.
  stale_price  the pricing agent's cache returns an old price. The run succeeds
               but recommends the wrong laptop; the cause is two runs down.
  failed       one researcher's page fetch times out and the whole run fails.
"""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdk"))
from agentdebug import Client, as_agent, handoff, in_run, tool  # noqa: E402

PACE = 0.0
SPECS = {
    "Aero 14": {"battery_hours": 17, "weight_kg": 1.2},
    "Titan 16": {"battery_hours": 9, "weight_kg": 2.3},
}
PRICES = {"Aero 14": 1499, "Titan 16": 1299}
STALE_PRICES = {"Aero 14": 899, "Titan 16": 1299}  # Aero's price from a sale that ended


def pause():
    time.sleep(PACE)


def llm(run, name, prompt, reply, tokens=(300, 60)):
    """A canned model call."""
    with run.step("llm", name, input={"prompt": prompt}, model="scripted-model") as step:
        pause()
        step.output = reply
        step.usage(input_tokens=tokens[0], output_tokens=tokens[1], cost_usd=sum(tokens) * 0.000004)
    return reply


# ---- researcher sub-agent (same process, runs in a worker thread) ----

@tool
def fetch_page(url, fail=False):
    pause()
    if fail:
        raise TimeoutError(f"no response from {url} after 10s")
    laptop = url.rsplit("/", 1)[-1].replace("-", " ")
    return {"url": url, "specs": SPECS[laptop]}


def research(debug, laptop, scenario):
    with debug.run(f"research {laptop}", agent="researcher", input={"laptop": laptop}) as run:
        llm(run, "plan search", f"Find the specs of {laptop}.", {"action": "fetch the product page"})
        page = fetch_page(f"https://specs.example/{laptop.replace(' ', '-')}",
                          fail=scenario == "failed" and laptop == "Titan 16")
        run.output = llm(run, "summarise", {"page": page}, {"laptop": laptop, **page["specs"]})
        return run.output


# ---- pricing sub-agent (stands in for another service) ----

@tool
def price_cache_lookup(laptop, stale=False):
    pause()
    table = STALE_PRICES if stale else PRICES
    return {"laptop": laptop, "price_usd": table[laptop], "cached_at": "2026-11-02" if stale else "2026-12-09"}


def pricing_service(request_body, api_key, url, scenario):
    """Everything this function knows arrived as JSON, as it would over HTTP."""
    request = json.loads(request_body)
    debug = Client(url, api_key)  # its own client; same project key
    with debug.run("price lookup", agent="pricing", input={"laptops": request["laptops"]},
                   parent=request["debug_ticket"]) as run:
        prices = [price_cache_lookup(laptop, stale=scenario == "stale_price") for laptop in request["laptops"]]
        run.output = {p["laptop"]: p["price_usd"] for p in prices}
        return json.dumps(run.output)


# ---- orchestrator ----

def orchestrate(debug, scenario, api_key, url):
    question = "Which laptop should we buy for the field team: Aero 14 or Titan 16?"
    with debug.run("laptop recommendation", agent="orchestrator", input={"question": question},
                   metadata={"scenario": scenario}) as run:
        llm(run, "plan", question, {"plan": ["research both laptops", "get prices", "recommend"]})

        with run.step("tool", "delegate research", input={"laptops": list(SPECS)}) as step:
            with ThreadPoolExecutor(max_workers=2) as pool:
                # in_run keeps the open run and step in the worker threads.
                futures = [pool.submit(in_run(research), debug, laptop, scenario) for laptop in SPECS]
                step.output = [future.result() for future in futures]
            specs = step.output

        with run.step("tool", "call pricing service", input={"laptops": list(SPECS)}) as step:
            body = json.dumps({"laptops": list(SPECS), "debug_ticket": handoff()})
            step.output = json.loads(pricing_service(body, api_key, url, scenario))
            prices = step.output

        cheapest = min(prices, key=prices.get)
        lightest = min(specs, key=lambda s: s["weight_kg"])["laptop"]
        pick = cheapest if prices[cheapest] < 1000 or cheapest == lightest else "Titan 16"
        draft = llm(run, "recommend", {"specs": specs, "prices": prices},
                    {"recommendation": pick, "reason": f"{pick} at ${prices[pick]}"})

        with as_agent("critic"):
            llm(run, "review draft", draft, {"verdict": "approve", "note": "price and specs are cited"})

        run.output = draft
    return run.id


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--scenario", choices=["success", "stale_price", "failed", "all"], default="all")
    parser.add_argument("--pace", type=float, default=0.0, help="seconds each step takes, to watch a run live")
    args = parser.parse_args()
    PACE = args.pace

    debug = Client(args.url, args.api_key)
    for scenario in ["success", "stale_price", "failed"] if args.scenario == "all" else [args.scenario]:
        try:
            print(scenario, orchestrate(debug, scenario, args.api_key, args.url))
        except TimeoutError as error:
            print(scenario, "failed as intended:", error)
