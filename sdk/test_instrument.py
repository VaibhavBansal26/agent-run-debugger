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
from agentdebug import Client, instrument, tool  # noqa: E402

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

    def __init__(self, fail=False):
        super().__init__("http://debugger.invalid", "key")
        self.posts, self.fail = [], fail

    def _post(self, path, body):
        if self.fail:
            raise ConnectionError("debugger is down")
        # Round-trip through JSON exactly as the real client would send it.
        from agentdebug import _json_default
        self.posts.append((path, json.loads(json.dumps(body, default=_json_default))))
        return {"id": "run-1"}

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


if __name__ == "__main__":
    unittest.main()
