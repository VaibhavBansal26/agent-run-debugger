"""Tests for instrument() and @tool against the real Anthropic SDK.

The network is replaced by a canned transport, so nothing is sent to Claude.
Run from the backend folder, which has the `anthropic` package installed:

    uv run python -m unittest discover -s ../sdk -p "test_*.py"
"""

import asyncio
import json
import sys
import unittest
import warnings
from pathlib import Path

import anthropic
import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentdebug import Client, Redactor, as_agent, handoff, in_run, instrument, tool  # noqa: E402

MESSAGE = {
    "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
    "content": [{"type": "text", "text": "Hello there"}],
    "stop_reason": "end_turn", "stop_sequence": None,
    "usage": {"input_tokens": 1000, "output_tokens": 500,
              "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 0},
}


def sse(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


STREAM = sse(
    {"type": "message_start", "message": {**MESSAGE, "content": [], "stop_reason": None,
                                          "usage": {"input_tokens": 1000, "output_tokens": 1}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Let me "}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "check."}},
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1,
     "content_block": {"type": "tool_use", "id": "toolu_1", "name": "lookup_order", "input": {}}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"order_'}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": 'id": 1042}'}},
    {"type": "content_block_stop", "index": 1},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
     "usage": {"output_tokens": 40}},
    {"type": "message_stop"},
)


class FakeDebug(Client):
    """Captures what would be posted to the debugger."""

    def __init__(self, fail=False, redact=False):
        super().__init__("http://debugger.invalid", "key", redact=redact)
        self.posts, self.fail, self.created = [], fail, 0

    def _send(self, path, data):
        if self.fail:
            raise ConnectionError("debugger is down")
        self.posts.append((path, json.loads(data)))  # exactly what would go over the wire
        self.created += path == "runs/"
        return {"id": f"run-{self.created}"}

    def runs(self):
        return [body for path, body in self.posts if path == "runs/"]

    def steps(self):
        return [body for path, body in self.posts if path.endswith("/steps/")]


def handler(status=200):
    def handle(request):
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "api_error", "message": "boom"}})
        if json.loads(request.content).get("stream"):
            return httpx2.Response(200, content=STREAM, headers={"content-type": "text/event-stream"})
        return httpx2.Response(200, json=MESSAGE)
    return handle


def claude(debug, status=200):
    http = httpx2.Client(transport=httpx2.MockTransport(handler(status)))
    return instrument(anthropic.Anthropic(api_key="test", http_client=http, max_retries=0), debug)


ASK = dict(model="claude-opus-5-5", max_tokens=100, messages=[{"role": "user", "content": "hi"}])


class InstrumentTests(unittest.TestCase):
    def test_call_inside_a_run_becomes_a_step(self):
        debug = FakeDebug()
        with debug.run("task"):
            reply = claude(debug).messages.create(system="be brief", **ASK)
        self.assertEqual(reply.content[0].text, "Hello there")
        (step,) = debug.steps()
        self.assertEqual((step["kind"], step["name"], step["model"]), ("llm", "messages.create", "claude-opus-5-5"))
        self.assertEqual(step["input"]["messages"], ASK["messages"])
        self.assertEqual(step["input"]["system"], "be brief")
        self.assertEqual(step["output"]["content"][0]["text"], "Hello there")
        self.assertEqual(step["output"]["stop_reason"], "end_turn")
        self.assertEqual((step["input_tokens"], step["output_tokens"]), (3000, 500))
        # 1000 fresh at $4/M + 2000 cache reads at $0.20/M + 500 out at $20/M
        self.assertAlmostEqual(step["cost_usd"], 0.004 + 0.0004 + 0.010)
        self.assertEqual([path for path, _ in debug.posts], ["runs/", "runs/run-1/steps/", "runs/run-1/finish/"])

    def test_call_outside_a_run_gets_its_own_run(self):
        debug = FakeDebug()
        claude(debug).messages.create(**ASK)
        self.assertEqual([path for path, _ in debug.posts], ["runs/", "runs/run-1/steps/", "runs/run-1/finish/"])
        self.assertEqual(debug.posts[2][1]["status"], "success")

    def test_api_error_is_recorded_and_still_raised(self):
        debug = FakeDebug()
        with self.assertRaises(anthropic.InternalServerError):
            with debug.run("task"):
                claude(debug, status=500).messages.create(**ASK)
        (step,) = debug.steps()
        self.assertIn("InternalServerError", step["error"])
        self.assertIsNone(step["output"])
        self.assertEqual(debug.posts[-1][1]["status"], "failed")

    def test_stream_helper_records_the_finished_message(self):
        debug = FakeDebug()
        with debug.run("task"):
            with claude(debug).messages.stream(**ASK) as stream:
                text = "".join(stream.text_stream)
                final = stream.get_final_message()
        self.assertEqual(text, "Let me check.")
        self.assertEqual(final.stop_reason, "tool_use")
        (step,) = debug.steps()
        self.assertEqual(step["name"], "messages.stream")
        self.assertEqual(step["output"]["content"][0]["text"], "Let me check.")
        self.assertEqual(step["output"]["content"][1]["input"], {"order_id": 1042})
        self.assertEqual((step["input_tokens"], step["output_tokens"]), (1000, 40))

    def test_raw_event_stream_is_passed_through_and_rebuilt(self):
        debug = FakeDebug()
        with debug.run("task"):
            events = [event.type for event in claude(debug).messages.create(stream=True, **ASK)]
        self.assertEqual(events[0], "message_start")
        self.assertEqual(events[-1], "message_stop")
        (step,) = debug.steps()
        self.assertEqual(step["output"]["stop_reason"], "tool_use")
        self.assertEqual(step["output"]["content"][0]["text"], "Let me check.")
        self.assertEqual(step["output"]["content"][1]["name"], "lookup_order")
        self.assertEqual(step["output"]["content"][1]["input"], {"order_id": 1042})
        self.assertEqual((step["input_tokens"], step["output_tokens"]), (1000, 40))

    def test_stream_abandoned_early_is_still_recorded_once(self):
        debug = FakeDebug()
        with debug.run("task"):
            for event in claude(debug).messages.create(stream=True, **ASK):
                if event.type == "content_block_stop":
                    break
        self.assertEqual(len(debug.steps()), 1)
        self.assertEqual(debug.steps()[0]["output"]["content"][0]["text"], "Let me check.")

    def test_beta_messages_are_recorded(self):
        debug = FakeDebug()
        with debug.run("task"):
            claude(debug).beta.messages.create(**ASK)
        self.assertEqual(debug.steps()[0]["name"], "beta.messages.create")

    def test_response_blocks_reused_as_input_are_serialised(self):
        debug = FakeDebug()
        client = claude(debug)
        with debug.run("task"):
            first = client.messages.create(**ASK)
            client.messages.create(**{**ASK, "messages": ASK["messages"] + [
                {"role": "assistant", "content": first.content}, {"role": "user", "content": "more"}]})
        self.assertEqual(debug.steps()[1]["input"]["messages"][1]["content"][0]["text"], "Hello there")

    def test_parse_with_a_pydantic_format_is_recorded(self):
        from pydantic import BaseModel

        class Greeting(BaseModel):
            text: str

        debug = FakeDebug()
        global MESSAGE
        original = MESSAGE
        MESSAGE = {**MESSAGE, "content": [{"type": "text", "text": '{"text": "hi"}'}]}
        try:
            with debug.run("task"):
                reply = claude(debug).messages.parse(output_format=Greeting, **ASK)
        finally:
            MESSAGE = original
        self.assertEqual(reply.parsed_output.text, "hi")
        (step,) = debug.steps()
        self.assertEqual(step["name"], "messages.parse")
        self.assertEqual(step["input"]["output_format"], "Greeting")

    def test_unknown_model_has_zero_cost(self):
        debug = FakeDebug()
        global MESSAGE
        original, MESSAGE = MESSAGE, {**MESSAGE, "model": "some-future-model"}
        try:
            claude(debug).messages.create(**ASK)
        finally:
            MESSAGE = original
        self.assertEqual(debug.steps()[0]["cost_usd"], 0)
        self.assertEqual(debug.steps()[0]["input_tokens"], 3000)

    def test_debugger_outage_does_not_break_the_agent(self):
        debug = FakeDebug(fail=True)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            reply = claude(debug).messages.create(**ASK)
        self.assertEqual(reply.content[0].text, "Hello there")
        self.assertTrue(any("could not record" in str(w.message) for w in caught))

    def test_instrumenting_twice_records_once(self):
        debug = FakeDebug()
        client = instrument(claude(debug), debug)
        with debug.run("task"):
            client.messages.create(**ASK)
        self.assertEqual(len(debug.steps()), 1)

    def test_async_client_create_is_recorded(self):
        debug = FakeDebug()
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler()))
        client = instrument(anthropic.AsyncAnthropic(api_key="test", http_client=http, max_retries=0), debug)

        async def main():
            with debug.run("task"):
                return await client.messages.create(**ASK)

        self.assertEqual(asyncio.run(main()).content[0].text, "Hello there")
        self.assertEqual(debug.steps()[0]["name"], "messages.create")


class ToolTests(unittest.TestCase):
    def test_tool_call_is_recorded_with_named_arguments(self):
        debug = FakeDebug()

        @tool
        def lookup_order(order_id, verbose=False):
            return {"status": "shipped"}

        with debug.run("task"):
            self.assertEqual(lookup_order(1042), {"status": "shipped"})
        (step,) = debug.steps()
        self.assertEqual((step["kind"], step["name"]), ("tool", "lookup_order"))
        self.assertEqual(step["input"], {"order_id": 1042})
        self.assertEqual(step["output"], {"status": "shipped"})

    def test_tool_error_is_recorded_and_raised(self):
        debug = FakeDebug()

        @tool(name="orders-db")
        def lookup_order(order_id):
            raise TimeoutError("no answer")

        with self.assertRaises(TimeoutError):
            with debug.run("task"):
                lookup_order(1)
        self.assertEqual(debug.steps()[0]["name"], "orders-db")
        self.assertIn("TimeoutError: no answer", debug.steps()[0]["error"])

    def test_tool_outside_a_run_records_nothing(self):
        debug = FakeDebug()

        @tool
        def add(a, b):
            return a + b

        self.assertEqual(add(1, 2), 3)
        self.assertEqual(debug.posts, [])


class MultiAgentTests(unittest.TestCase):
    def test_nested_run_links_to_the_open_step(self):
        debug = FakeDebug()
        with debug.run("orchestrate", agent="orchestrator") as top:
            with top.step("tool", "delegate") as step:
                with debug.run("research", agent="researcher") as child:
                    with child.step("tool", "search"):
                        pass
        orchestrate, research = debug.runs()
        self.assertNotIn("parent_run_id", orchestrate)
        self.assertEqual((research["parent_run_id"], research["parent_span"]), ("run-1", step.span_id))
        search, delegate = debug.steps()
        self.assertEqual((search["agent"], delegate["agent"]), ("researcher", "orchestrator"))
        self.assertEqual(delegate["span_id"], step.span_id)
        paths = [path for path, _ in debug.posts]
        self.assertIn("runs/run-2/steps/", paths)   # the sub-agent's step went to its own run
        self.assertIn("runs/run-1/steps/", paths)

    def test_sub_agent_step_is_not_tied_to_a_step_of_its_parent(self):
        debug = FakeDebug()
        with debug.run("top") as top:
            with top.step("tool", "delegate"):
                with debug.run("child"):
                    with debug.run("grandchild"):
                        pass
        self.assertEqual(debug.runs()[2]["parent_run_id"], "run-2")
        self.assertEqual(debug.runs()[2]["parent_span"], "")

    def test_parent_false_and_other_projects_stay_separate(self):
        debug, other = FakeDebug(), FakeDebug()
        other.api_key = "another-project"
        with debug.run("top"):
            with debug.run("detached", parent=False):
                pass
            with other.run("elsewhere"):
                pass
        self.assertNotIn("parent_run_id", debug.runs()[1])
        self.assertNotIn("parent_run_id", other.runs()[0])

    def test_handoff_ticket_attaches_a_remote_run(self):
        debug, remote = FakeDebug(), FakeDebug()
        self.assertIsNone(handoff())
        with debug.run("top") as top:
            with top.step("tool", "call service") as step:
                ticket = json.loads(json.dumps(handoff()))  # survives being sent as JSON
        with remote.run("remote work", agent="pricing", parent=ticket):
            pass
        self.assertEqual(remote.runs()[0]["parent_run_id"], "run-1")
        self.assertEqual(remote.runs()[0]["parent_span"], step.span_id)

    def test_threads_lose_the_run_unless_wrapped(self):
        from concurrent.futures import ThreadPoolExecutor

        debug = FakeDebug()

        @tool
        def work(n):
            return n * 2

        with ThreadPoolExecutor(max_workers=2) as pool, debug.run("top"):
            pool.submit(work, 1).result()
            self.assertEqual(debug.steps(), [])
            self.assertEqual(pool.submit(in_run(work), 2).result(), 4)
            with as_agent("worker"):
                pool.submit(in_run(work), 3).result()
        self.assertEqual([(s["input"], s["agent"]) for s in debug.steps()], [({"n": 2}, ""), ({"n": 3}, "worker")])

    def test_as_agent_labels_steps_in_a_shared_run(self):
        debug = FakeDebug()
        client = claude(debug)

        @tool
        def lookup(x):
            return x

        with debug.run("shared", agent="orchestrator"):
            client.messages.create(**ASK)
            with as_agent("researcher"):
                client.messages.create(**ASK)
                lookup(1)
                with debug.run("sub"):       # the label carries to a run started here
                    lookup(2)                # but not onto the sub-agent's own label
            lookup(3)
        self.assertEqual([s["agent"] for s in debug.steps()],
                         ["orchestrator", "researcher", "researcher", "researcher", "orchestrator"])
        self.assertEqual(debug.runs()[1]["agent"], "researcher")


class RedactionTests(unittest.TestCase):
    SAMPLE = {
        "customer": {"firstName": "Dana", "email": "dana@example.com", "id": 4417,
                     "shippingAddress": {"street": "12 Elm Rd", "zip": "90210"}},
        "message": "I'm dana.k+shop@mail.co.uk, call +44 20 7946 0958 or (415) 555-0132. "
                   "Card 4242 4242 4242 4242, SSN 078-05-1120.",
        "order": {"order_id": 1042, "tracking": "JD0146000355", "placed": "2026-12-09 23:52:11",
                  "run": "5bb6f4e6-0d9c-4362-b0fe-29882d18ad7c", "big_id": "1234567890123456"},
        "llm": {"max_tokens": 16000, "api_key": "sk-ant-abcdefghijklmnopqrstuv",
                "headers": "Authorization: Bearer abcdefghijklmnop1234"},
        "flags": {"password": "", "token": None, "has_card": True, "discard": "keep", "name": "Aero 14"},
    }

    def test_builtin_rules(self):
        out = Redactor()(self.SAMPLE)
        self.assertEqual(out["customer"], {"firstName": "[redacted]", "email": "[redacted]", "id": 4417,
                                           "shippingAddress": "[redacted]"})
        self.assertEqual(out["message"], "I'm [email], call [phone] or [phone]. Card [card], SSN [ssn].")
        self.assertEqual(out["order"], self.SAMPLE["order"])        # ids, dates and tracking numbers survive
        self.assertEqual(out["llm"], {"max_tokens": 16000, "api_key": "[redacted]",
                                      "headers": "Authorization: Bearer [secret]"})
        self.assertEqual(out["flags"], self.SAMPLE["flags"])        # empty values and look-alike keys survive
        self.assertEqual(self.SAMPLE["customer"]["email"], "dana@example.com")  # the original is untouched

    def test_custom_rules(self):
        custom = Redactor(keys=["tracking"], allow=["email"], patterns=[(r"JD\d+", "[parcel]")])
        self.assertEqual(custom({"tracking": "x", "email": "a@b.co", "note": "parcel JD0146"}),
                         {"tracking": "[redacted]", "email": "[email]", "note": "parcel [parcel]"})
        only_mine = Redactor(keys=["notes"], builtin=False)
        self.assertEqual(only_mine({"notes": "x", "email": "a@b.co"}), {"notes": "[redacted]", "email": "a@b.co"})

    def test_sdk_and_backend_copies_agree(self):
        from traces.redact import Redactor as BackendRedactor
        self.assertEqual(Redactor()(self.SAMPLE), BackendRedactor()(self.SAMPLE))

    def test_client_redacts_runs_steps_and_claude_calls_before_sending(self):
        debug = FakeDebug(redact=True)
        client = claude(debug)

        @tool
        def lookup_customer(email):
            return {"email": email, "phone": "+1 415 555 0132", "tier": "gold"}

        with debug.run("support for dana@example.com", input={"message": "I am dana@example.com"},
                       metadata={"customer_email": "dana@example.com", "ticket": 77}) as run:
            lookup_customer("dana@example.com")
            client.messages.create(**{**ASK, "messages": [{"role": "user", "content": "mail dana@example.com"}]})
            run.output = {"reply": "Sent to dana@example.com"}
        sent = json.dumps(debug.posts)
        created = debug.runs()[0]
        self.assertEqual(created["name"], "support for dana@example.com")   # names are never redacted
        self.assertEqual(created["input"], {"message": "I am [email]"})
        self.assertEqual(created["metadata"], {"customer_email": "[redacted]", "ticket": 77})
        tool_step, llm_step = debug.steps()
        self.assertEqual(tool_step["input"], {"email": "[redacted]"})
        self.assertEqual(tool_step["output"], {"email": "[redacted]", "phone": "[redacted]", "tier": "gold"})
        self.assertEqual(llm_step["input"]["messages"][0]["content"], "mail [email]")
        self.assertEqual(llm_step["output"]["content"][0]["text"], "Hello there")
        self.assertEqual(sent.count("dana@example.com"), 1)   # only in the run's name

    def test_errors_are_redacted_and_off_by_default(self):
        debug = FakeDebug(redact=True)
        with self.assertRaises(ValueError):
            with debug.run("r") as run:
                with run.step("tool", "t"):
                    raise ValueError("no account for dana@example.com")
        self.assertEqual(debug.steps()[0]["error"], "ValueError: no account for [email]")
        self.assertEqual(debug.posts[-1][1]["error"], "ValueError: no account for [email]")
        plain = FakeDebug()
        with plain.run("r", input="dana@example.com"):
            pass
        self.assertEqual(plain.runs()[0]["input"], "dana@example.com")

    def test_a_function_can_be_the_redactor(self):
        debug = FakeDebug(redact=lambda value: "hidden")
        with debug.run("r", input={"a": 1}):
            pass
        self.assertEqual(debug.runs()[0]["input"], "hidden")


if __name__ == "__main__":
    unittest.main()
