"""Tiny client for sending agent runs to the debugger. Standard library only.

    client = Client("http://127.0.0.1:8000", api_key)
    with client.run("answer question", input={"question": "..."}) as run:
        with run.step("llm", "plan", input=messages, model="claude-fable-5-2") as step:
            step.output = {...}
            step.usage(input_tokens=120, output_tokens=40, cost_usd=0.0012)
"""

import json
import time
import urllib.request
from datetime import datetime, timezone


class Client:
    def __init__(self, base_url: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def _post(self, path: str, body):
        request = urllib.request.Request(
            f"{self.base_url}/api/ingest/{path}",
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def run(self, name: str, input=None, metadata=None) -> "Run":
        created = self._post("runs/", {"name": name, "input": input, "metadata": metadata or {}})
        return Run(self, created["id"])


class Run:
    def __init__(self, client: Client, run_id: str):
        self.client = client
        self.id = run_id
        self.output = None

    def step(self, kind: str, name: str, input=None, model: str = "") -> "Step":
        return Step(self, kind, name, input, model)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        body = {"status": "failed" if exc else "success", "output": self.output}
        if exc:
            body["error"] = f"{exc_type.__name__}: {exc}"
        self.client._post(f"runs/{self.id}/finish/", body)
        return False


class Step:
    def __init__(self, run: Run, kind: str, name: str, input, model: str):
        self.run = run
        self.body = {"kind": kind, "name": name, "input": input, "model": model}
        self.output = None

    def usage(self, input_tokens: int = 0, output_tokens: int = 0, cost_usd: float = 0.0):
        self.body.update(
            input_tokens=input_tokens, output_tokens=output_tokens, cost_usd=round(cost_usd, 6)
        )

    def __enter__(self):
        self.body["started_at"] = datetime.now(timezone.utc).isoformat()
        self._t0 = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.body["duration_ms"] = int((time.perf_counter() - self._t0) * 1000)
        self.body["output"] = self.output
        if exc:
            self.body["error"] = f"{exc_type.__name__}: {exc}"
        self.run.client._post(f"runs/{self.run.id}/steps/", self.body)
        return False
