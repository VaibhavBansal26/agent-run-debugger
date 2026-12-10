from rest_framework.test import APITestCase

from django.contrib.auth import get_user_model
from django.core.cache import cache

from .models import Project


class SignedInTestCase(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("tester", password="pw-for-tests")
        self.client.force_authenticate(self.user)


class IngestAndReadTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.project = Project.objects.create(name="test")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.project.api_key}"}

    def make_run(self, outputs):
        run_id = self.client.post("/api/ingest/runs/", {"name": "r"}, format="json", **self.auth).data["id"]
        steps = [{"kind": "tool", "name": "t", "output": out} for out in outputs]
        response = self.client.post(f"/api/ingest/runs/{run_id}/steps/", steps, format="json", **self.auth)
        self.assertEqual(response.status_code, 201)
        return run_id

    def test_ingest_requires_api_key_even_when_signed_in(self):
        response = self.client.post("/api/ingest/runs/", {"name": "r"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_ingest_works_with_key_and_no_user(self):
        self.client.force_authenticate(None)
        self.make_run([1])

    def test_steps_are_indexed_in_order_across_batches(self):
        run_id = self.make_run([1, 2])
        self.client.post(
            f"/api/ingest/runs/{run_id}/steps/", {"kind": "llm", "name": "x"}, format="json", **self.auth
        )
        run = self.client.get(f"/api/runs/{run_id}/").data
        self.assertEqual([step["index"] for step in run["steps"]], [0, 1, 2])
        self.assertEqual(run["step_count"], 3)

    def test_finish_sets_status_and_error(self):
        run_id = self.make_run([1])
        self.client.post(
            f"/api/ingest/runs/{run_id}/finish/", {"status": "failed", "error": "boom"},
            format="json", **self.auth,
        )
        run = self.client.get(f"/api/runs/{run_id}/").data
        self.assertEqual((run["status"], run["error"]), ("failed", "boom"))
        self.assertIsNotNone(run["ended_at"])

    def test_diff_finds_first_divergence_and_missing_steps(self):
        a = self.make_run([1, 2, 3])
        b = self.make_run([1, 9])
        diff = self.client.get(f"/api/runs/{a}/diff/{b}/").data
        self.assertEqual(diff["first_divergence"], 1)
        self.assertEqual([row["changed"] for row in diff["rows"]], [[], ["output"], ["missing"]])

    def test_another_projects_key_cannot_write_to_a_run(self):
        run_id = self.make_run([1])
        other = Project.objects.create(name="other")
        response = self.client.post(
            f"/api/ingest/runs/{run_id}/steps/", {"kind": "note", "name": "x"},
            format="json", HTTP_AUTHORIZATION=f"Bearer {other.api_key}",
        )
        self.assertEqual(response.status_code, 404)


class ExplainTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        from .models import Run

        project = Project.objects.create(name="test")
        self.run = Run.objects.create(project=project, name="r", status="failed", error="boom")

    def explain(self, **body):
        return self.client.post(f"/api/runs/{self.run.id}/explain/", body, format="json")

    def test_explanation_is_stored_and_reused(self):
        from unittest.mock import patch

        answer = ({"summary": "s", "culprit_step": None, "root_cause": "c", "evidence": [], "suggested_fix": "f"}, "m")
        with patch("traces.views.explain_run", return_value=answer) as mocked:
            first = self.explain()
            self.explain()
            self.explain(regenerate=True)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["explanation"]["root_cause"], "c")
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(self.client.get(f"/api/runs/{self.run.id}/").data["explanation_model"], "m")

    def test_running_run_is_refused(self):
        self.run.status = "running"
        self.run.save()
        self.assertEqual(self.explain().status_code, 409)

    def test_request_sends_full_trace_and_parses_reply(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from .explain import explain_run
        from .models import Step
        from django.utils import timezone

        Step.objects.create(run=self.run, index=0, kind="tool", name="lookup",
                            output={"big": "x" * 5000}, started_at=timezone.now())
        client = MagicMock()
        client.beta.messages.create.return_value = SimpleNamespace(
            stop_reason="end_turn", model="claude-opus-5-5",
            content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text='{"summary": "ok"}')],
        )
        explanation, model = explain_run(self.run, client=client)
        sent = client.beta.messages.create.call_args.kwargs
        self.assertEqual((explanation, model), ({"summary": "ok"}, "claude-opus-5-5"))
        self.assertIn("x" * 5000, sent["messages"][0]["content"])
        self.assertEqual(sent["model"], "claude-opus-5-5")

    def test_refusal_becomes_an_error_response(self):
        from unittest.mock import patch

        from .explain import ExplainError

        with patch("traces.views.explain_run", side_effect=ExplainError("declined")):
            response = self.explain()
        self.assertEqual((response.status_code, response.data["detail"]), (502, "declined"))


class AuthTests(APITestCase):
    def setUp(self):
        cache.clear()  # reset the login throttle between tests
        get_user_model().objects.create_user("ana", password="correct-horse")

    def login(self, password="correct-horse"):
        return self.client.post("/api/auth/login/", {"username": "ana", "password": password}, format="json")

    def test_read_api_rejects_anonymous_requests(self):
        project = Project.objects.create(name="p")
        run = project.runs.create(name="r", status="failed")
        for method, path in [
            ("get", "/api/runs/"),
            ("get", f"/api/runs/{run.id}/"),
            ("get", f"/api/runs/{run.id}/diff/{run.id}/"),
            ("post", f"/api/runs/{run.id}/explain/"),
            ("get", "/api/auth/me/"),
        ]:
            self.assertEqual(getattr(self.client, method)(path).status_code, 401, path)

    def test_login_token_grants_access_until_logout(self):
        token = self.login().data["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual(self.client.get("/api/auth/me/").data, {"username": "ana"})
        self.assertEqual(self.client.get("/api/runs/").status_code, 200)
        self.assertEqual(self.client.post("/api/auth/logout/").status_code, 204)
        self.assertEqual(self.client.get("/api/runs/").status_code, 401)

    def test_wrong_password_is_rejected(self):
        self.assertEqual(self.login("nope").status_code, 400)

    def test_login_attempts_are_rate_limited(self):
        codes = [self.login("nope").status_code for _ in range(11)]
        self.assertEqual(codes[-1], 429)


class EventStreamTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.project = Project.objects.create(name="p")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.project.api_key}"}

    def events(self, run_id, after=-1):
        response = self.client.get(f"/api/runs/{run_id}/events/?after={after}")
        self.assertEqual(response["Content-Type"], "text/event-stream")
        body = b"".join(response.streaming_content).decode()
        return [block.split("\n")[0].removeprefix("event: ") for block in body.strip().split("\n\n")]

    def finished_run(self, steps):
        run_id = self.client.post("/api/ingest/runs/", {"name": "r"}, format="json", **self.auth).data["id"]
        body = [{"kind": "tool", "name": "t"} for _ in range(steps)]
        self.client.post(f"/api/ingest/runs/{run_id}/steps/", body, format="json", **self.auth)
        self.client.post(f"/api/ingest/runs/{run_id}/finish/", {"status": "success"}, format="json", **self.auth)
        return run_id

    def test_finished_run_replays_steps_then_done(self):
        self.assertEqual(self.events(self.finished_run(2)), ["step", "step", "done"])

    def test_after_skips_steps_already_seen(self):
        self.assertEqual(self.events(self.finished_run(3), after=1), ["step", "done"])

    def test_stream_needs_sign_in(self):
        run_id = self.finished_run(1)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f"/api/runs/{run_id}/events/").status_code, 401)
