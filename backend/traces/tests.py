import json
from rest_framework.test import APITestCase

from django.contrib.auth import get_user_model
from django.core.cache import cache

from .models import Project, ProjectMembership


class SignedInTestCase(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("tester", password="pw-for-tests")
        self.client.force_authenticate(self.user)

    def join(self, project, role="owner", user=None):
        ProjectMembership.objects.create(project=project, user=user or self.user, role=role)


class IngestAndReadTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.project = Project.objects.create(name="test")
        self.join(self.project)
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.project.api_key}"}

    def make_run(self, outputs):
        run_id = self.client.post("/api/ingest/runs/", {"name": "r"}, format="json", **self.auth).data["id"]
        steps = [{"kind": "tool", "name": "t", "output": out} for out in outputs]
        response = self.client.post(f"/api/ingest/runs/{run_id}/steps/", steps, format="json", **self.auth)
        self.assertEqual(response.status_code, 201)
        return run_id

    def test_agent_can_choose_the_run_id_once(self):
        chosen = "11111111-2222-4333-8444-555555555555"
        post = lambda: self.client.post("/api/ingest/runs/", {"name": "r", "id": chosen}, format="json", **self.auth)
        self.assertEqual(post().data["id"], chosen)
        self.assertEqual(post().status_code, 409)
        self.assertEqual(self.client.get(f"/api/runs/{chosen}/").status_code, 200)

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
        self.join(project)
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
        self.assertEqual((explanation, model), ({"summary": "ok", "culprit_run_id": None}, "claude-opus-5-5"))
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
        self.assertEqual(self.client.get("/api/projects/").status_code, 200)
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
        self.join(self.project)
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


class SignupTests(APITestCase):
    def setUp(self):
        cache.clear()

    def signup(self, username="newbie", password="a-long-unusual-phrase"):
        return self.client.post("/api/auth/signup/", {"username": username, "password": password}, format="json")

    def test_signup_returns_a_working_token_and_no_projects(self):
        Project.objects.create(name="someone elses")
        response = self.signup()
        self.assertEqual(response.status_code, 201)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {response.data['token']}")
        self.assertEqual(self.client.get("/api/auth/me/").data, {"username": "newbie"})
        self.assertEqual(self.client.get("/api/projects/").data, [])
        self.assertEqual(self.client.get("/api/runs/").data["count"], 0)

    def test_weak_password_and_taken_username_are_rejected(self):
        self.assertEqual(self.signup(password="12345").status_code, 400)
        self.assertEqual(self.signup().status_code, 201)
        taken = self.signup()
        self.assertEqual((taken.status_code, taken.data["detail"]), (400, "That username is taken."))

    def test_signup_can_be_turned_off(self):
        with self.settings(ALLOW_SIGNUP=False):
            self.assertEqual(self.signup().status_code, 403)
        self.assertFalse(get_user_model().objects.exists())

    def test_signup_is_rate_limited(self):
        codes = [self.signup(username=f"u{i}").status_code for i in range(6)]
        self.assertEqual(codes[-1], 429)


class PermissionTests(SignedInTestCase):
    """`tester` owns project mine; `other` owns project theirs."""

    def setUp(self):
        super().setUp()
        self.other = get_user_model().objects.create_user("other", password="pw-for-tests")
        self.mine = Project.objects.create(name="mine")
        self.theirs = Project.objects.create(name="theirs")
        self.join(self.mine)
        self.join(self.theirs, user=self.other)
        self.my_run = self.mine.runs.create(name="mine", status="failed")
        self.their_run = self.theirs.runs.create(name="theirs", status="failed")

    def test_run_list_shows_only_my_projects(self):
        names = [run["name"] for run in self.client.get("/api/runs/").data["results"]]
        self.assertEqual(names, ["mine"])

    def test_other_projects_runs_are_not_found_on_every_endpoint(self):
        theirs, mine = self.their_run.id, self.my_run.id
        for method, path in [
            ("get", f"/api/runs/{theirs}/"),
            ("get", f"/api/runs/{theirs}/events/"),
            ("post", f"/api/runs/{theirs}/explain/"),
            ("get", f"/api/runs/{theirs}/diff/{mine}/"),
            ("get", f"/api/runs/{mine}/diff/{theirs}/"),
        ]:
            self.assertEqual(getattr(self.client, method)(path).status_code, 404, path)
        self.assertEqual(self.client.get(f"/api/runs/{mine}/").status_code, 200)

    def test_project_list_hides_other_projects_and_shows_key_to_owner_only(self):
        self.join(self.theirs, role="member")
        projects = {p["name"]: p for p in self.client.get("/api/projects/").data}
        self.assertEqual(set(projects), {"mine", "theirs"})
        self.assertEqual(projects["mine"]["api_key"], self.mine.api_key)
        self.assertIsNone(projects["theirs"]["api_key"])
        self.assertEqual(projects["theirs"]["role"], "member")

    def test_creating_a_project_makes_me_its_owner(self):
        response = self.client.post("/api/projects/", {"name": "fresh"}, format="json")
        self.assertEqual((response.status_code, response.data["role"]), (201, "owner"))
        self.assertTrue(response.data["api_key"].startswith("adb_"))
        duplicate = self.client.post("/api/projects/", {"name": "fresh"}, format="json")
        self.assertEqual(duplicate.status_code, 400)

    def test_owner_adds_member_who_then_sees_runs(self):
        added = self.client.post(f"/api/projects/{self.mine.id}/members/", {"username": "other"}, format="json")
        self.assertEqual(added.status_code, 200)
        self.assertEqual([m["username"] for m in added.data["members"]], ["tester", "other"])
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(f"/api/runs/{self.my_run.id}/").status_code, 200)

    def test_member_cannot_add_or_remove_others_but_can_leave(self):
        self.join(self.theirs, role="member")
        base = f"/api/projects/{self.theirs.id}/members/"
        self.assertEqual(self.client.post(base, {"username": "tester", "role": "owner"}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(f"{base}{self.other.id}/").status_code, 403)
        self.assertEqual(self.client.delete(f"{base}{self.user.id}/").status_code, 204)
        self.assertEqual(self.client.get(f"/api/runs/{self.their_run.id}/").status_code, 404)

    def test_outsider_cannot_touch_members_and_learns_nothing(self):
        base = f"/api/projects/{self.theirs.id}/members/"
        self.assertEqual(self.client.post(base, {"username": "tester"}, format="json").status_code, 404)
        self.assertEqual(self.client.delete(f"{base}{self.other.id}/").status_code, 404)

    def test_last_owner_cannot_be_removed(self):
        response = self.client.delete(f"/api/projects/{self.mine.id}/members/{self.user.id}/")
        self.assertEqual(response.status_code, 400)
        self.assertTrue(ProjectMembership.objects.filter(project=self.mine, user=self.user).exists())

    def test_unknown_username_and_bad_role_are_rejected(self):
        base = f"/api/projects/{self.mine.id}/members/"
        self.assertEqual(self.client.post(base, {"username": "ghost"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(base, {"username": "other", "role": "admin"}, format="json").status_code, 400)


class MultiAgentTests(SignedInTestCase):
    """orchestrator -> researcher (from step span s1) -> fetcher; plus a loose writer."""

    def setUp(self):
        super().setUp()
        self.project = Project.objects.create(name="agents")
        self.join(self.project)
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.project.api_key}"}
        self.top = self.new_run("orchestrate", agent="orchestrator")
        self.add_step(self.top, name="delegate", span_id="s1", agent="orchestrator")
        self.researcher = self.new_run("research", agent="researcher", parent_run_id=self.top, parent_span="s1")
        self.add_step(self.researcher, name="search", span_id="s2", error="TimeoutError: no answer", cost_usd="0.5")
        self.fetcher = self.new_run("fetch", agent="fetcher", parent_run_id=self.researcher, parent_span="s2")
        self.writer = self.new_run("write", agent="writer", parent_run_id=self.top)

    def new_run(self, name, **extra):
        response = self.client.post("/api/ingest/runs/", {"name": name, **extra}, format="json", **self.auth)
        self.assertEqual(response.status_code, 201, response.data)
        return response.data["id"]

    def add_step(self, run_id, **step):
        body = {"kind": "tool", **step}
        self.assertEqual(
            self.client.post(f"/api/ingest/runs/{run_id}/steps/", body, format="json", **self.auth).status_code, 201
        )

    def test_list_shows_top_level_runs_with_child_count(self):
        results = self.client.get("/api/runs/").data["results"]
        self.assertEqual([(r["name"], r["child_count"], r["agent"]) for r in results], [("orchestrate", 2, "orchestrator")])
        self.assertEqual(self.client.get("/api/runs/?all=1").data["count"], 4)
        self.assertEqual(self.client.get("/api/runs/?all=1&agent=writer").data["count"], 1)

    def test_detail_returns_the_whole_tree_with_links(self):
        data = self.client.get(f"/api/runs/{self.top}/").data
        self.assertIsNone(data["parent_run"])
        self.assertEqual(data["steps"][0]["span_id"], "s1")
        tree = {run["name"]: run for run in data["descendants"]}
        self.assertEqual(set(tree), {"research", "fetch", "write"})
        self.assertEqual((str(tree["research"]["parent"]), tree["research"]["parent_span"]), (self.top, "s1"))
        self.assertEqual(str(tree["fetch"]["parent"]), self.researcher)
        self.assertEqual(tree["write"]["parent_span"], "")
        self.assertEqual(tree["research"]["steps"][0]["error"], "TimeoutError: no answer")
        self.assertEqual(tree["research"]["total_cost_usd"], "0.500000")

    def test_child_detail_names_its_parent(self):
        data = self.client.get(f"/api/runs/{self.researcher}/").data
        self.assertEqual(data["parent_run"], {"id": self.top, "name": "orchestrate", "agent": "orchestrator"})
        self.assertEqual([run["name"] for run in data["descendants"]], ["fetch"])

    def test_parent_must_be_in_the_same_project(self):
        other = Project.objects.create(name="other")
        response = self.client.post(
            "/api/ingest/runs/", {"name": "x", "parent_run_id": self.top}, format="json",
            HTTP_AUTHORIZATION=f"Bearer {other.api_key}",
        )
        self.assertEqual(response.status_code, 400)

    def test_trace_nests_sub_agents_under_the_step_that_started_them(self):
        import json

        from .explain import build_trace
        from .models import Run
        from .views import descendants_of

        top = Run.objects.get(pk=self.top)
        trace = json.loads(build_trace(top, descendants_of(top)))
        research = trace["steps"][0]["sub_agent_runs"][0]
        self.assertEqual((research["run_id"], research["agent"]), (self.researcher, "researcher"))
        self.assertEqual(research["steps"][0]["sub_agent_runs"][0]["name"], "fetch")
        self.assertEqual(trace["sub_agent_runs_not_tied_to_a_step"][0]["name"], "write")

    def test_explain_can_blame_a_sub_agent_step_and_rejects_unknown_runs(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from .explain import explain_run
        from .models import Run
        from .views import descendants_of

        top = Run.objects.get(pk=self.top)

        def ask(run_id):
            client = MagicMock()
            client.beta.messages.create.return_value = SimpleNamespace(
                stop_reason="end_turn", model="m",
                content=[SimpleNamespace(type="text", text=json.dumps({"culprit_run_id": run_id, "culprit_step": 0}))],
            )
            explanation, _ = explain_run(top, client=client, descendants=descendants_of(top))
            sent = client.beta.messages.create.call_args.kwargs["messages"][0]["content"]
            self.assertIn("TimeoutError: no answer", sent)
            return explanation["culprit_run_id"]

        self.assertEqual(ask(self.researcher), self.researcher)
        self.assertEqual(ask("not-a-run-in-this-tree"), self.top)

    def test_activity_in_a_sub_agent_notifies_every_run_above_it(self):
        # Notifications are delivered on commit, which a test transaction never
        # reaches, so check the ones that were queued.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from .stream import channel_for
        from .models import Run

        with CaptureQueriesContext(connection) as queries:
            self.add_step(self.fetcher, name="deep step")  # two levels below the top run
        sent = [q["sql"] for q in queries if "pg_notify" in q["sql"]]
        channel = {name: channel_for(Run.objects.get(pk=pk).pk) for name, pk in
                   [("fetcher", self.fetcher), ("researcher", self.researcher), ("top", self.top)]}
        self.assertEqual(len(sent), 3)
        self.assertTrue(channel["fetcher"] in sent[0] and "'tree'" not in sent[0])
        self.assertTrue(channel["researcher"] in sent[1] and "'tree'" in sent[1])
        self.assertTrue(channel["top"] in sent[2] and "'tree'" in sent[2])


class RedactionTests(SignedInTestCase):
    SECRET = {"email": "dana@example.com", "note": "call (415) 555-0132", "order_id": 7}
    MASKED = {"email": "[redacted]", "note": "call [phone]", "order_id": 7}

    def setUp(self):
        super().setUp()
        self.project = Project.objects.create(name="shop")
        self.join(self.project)
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.project.api_key}"}

    def send_run(self):
        post = lambda path, body: self.client.post(f"/api/ingest/{path}", body, format="json", **self.auth)
        run_id = post("runs/", {"name": "for dana@example.com", "input": self.SECRET,
                                "metadata": {"customer_email": "dana@example.com"}}).data["id"]
        post(f"runs/{run_id}/steps/", [{"kind": "tool", "name": "t", "input": self.SECRET, "output": self.SECRET,
                                        "error": "no account for dana@example.com"}])
        post(f"runs/{run_id}/finish/", {"status": "failed", "output": self.SECRET, "error": "dana@example.com"})
        return self.client.get(f"/api/runs/{run_id}/").data

    def test_new_projects_redact_everything_they_store(self):
        self.assertTrue(self.project.redact_on_ingest)
        run = self.send_run()
        self.assertEqual((run["input"], run["output"], run["error"]), (self.MASKED, self.MASKED, "[email]"))
        self.assertEqual(run["metadata"], {"customer_email": "[redacted]"})
        step = run["steps"][0]
        self.assertEqual((step["input"], step["output"]), (self.MASKED, self.MASKED))
        self.assertEqual(step["error"], "no account for [email]")
        self.assertEqual(run["name"], "for dana@example.com")  # names are left alone

    def test_server_and_package_rules_agree(self):
        from agentdebug import Redactor as PackageRedactor

        from .redact import Redactor

        sample = {
            "customer": {"firstName": "Dana", "email": "dana@example.com", "shippingAddress": {"zip": "90210"}},
            "message": "I'm dana.k+shop@mail.co.uk, call +44 20 7946 0958 or (415) 555-0132. "
                       "Card 4242 4242 4242 4242, SSN 078-05-1120, key sk-ant-abcdefghijklmnopqrstuv.",
            "order": {"order_id": 1042, "placed": "2026-12-09 23:52:11", "big_id": "1234567890123456"},
            "llm": {"max_tokens": 16000, "api_key": "x", "headers": "Authorization: Bearer abcdefghijklmnop1234"},
        }
        self.assertEqual(Redactor()(sample), PackageRedactor()(sample))
        self.assertNotEqual(Redactor()(sample), sample)

    def test_owner_can_turn_it_off_and_member_cannot(self):
        url = f"/api/projects/{self.project.id}/"
        self.assertEqual(self.client.patch(url, {"redact_on_ingest": "no"}, format="json").status_code, 400)
        response = self.client.patch(url, {"redact_on_ingest": False}, format="json")
        self.assertEqual((response.status_code, response.data["redact_on_ingest"]), (200, False))
        self.assertEqual(self.send_run()["input"], self.SECRET)

        ProjectMembership.objects.filter(project=self.project).update(role="member")
        self.assertEqual(self.client.patch(url, {"redact_on_ingest": True}, format="json").status_code, 403)
        outsider = Project.objects.create(name="not mine")
        self.assertEqual(
            self.client.patch(f"/api/projects/{outsider.id}/", {"redact_on_ingest": False}, format="json").status_code,
            404,
        )

    def test_redact_existing_reports_then_overwrites(self):
        from io import StringIO

        from django.core.management import call_command

        from .models import Run

        self.project.redact_on_ingest = False
        self.project.save()
        run_id = self.send_run()["id"]
        Run.objects.filter(pk=run_id).update(explanation={"summary": "dana@example.com did it"})

        out = StringIO()
        call_command("redact_existing", "shop", stdout=out)
        self.assertIn("Would redact 1 steps and 1 runs", out.getvalue())
        self.assertEqual(self.client.get(f"/api/runs/{run_id}/").data["input"], self.SECRET)

        call_command("redact_existing", "shop", "--apply", stdout=out)
        run = self.client.get(f"/api/runs/{run_id}/").data
        self.assertEqual((run["input"], run["steps"][0]["output"]), (self.MASKED, self.MASKED))
        self.assertIsNone(run["explanation"])

        out = StringIO()
        call_command("redact_existing", "shop", stdout=out)
        self.assertIn("Would redact 0 steps and 0 runs", out.getvalue())


class ProxyTests(SignedInTestCase):
    """The Claude API is a canned transport; nothing leaves the test."""

    def setUp(self):
        super().setUp()
        import httpx2

        from . import proxy

        self.project = Project.objects.create(name="proxied")
        self.join(self.project)
        self.base = f"/proxy/{self.project.api_key}"
        self.upstream_requests = []
        self.replies = []

        def handle(request):
            self.upstream_requests.append(request)
            return self.replies.pop(0)

        proxy._http = httpx2.Client(transport=httpx2.MockTransport(handle))
        self.addCleanup(setattr, proxy, "_http", None)
        self.httpx = httpx2

    @staticmethod
    def message(content, stop="end_turn"):
        return {"id": "msg", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content,
                "stop_reason": stop, "usage": {"input_tokens": 1000, "output_tokens": 500}}

    def reply(self, content, stop="end_turn", status=200, headers=None):
        body = content if status != 200 else self.message(content, stop)
        self.replies.append(self.httpx.Response(status, json=body, headers={"request-id": "req_1", **(headers or {})}))

    def ask(self, messages, base=None, **extra):
        body = {"model": "claude-opus-5-5", "max_tokens": 100, "messages": messages, **extra}
        return self.client.post(
            f"{base or self.base}/v1/messages", body, format="json",
            HTTP_X_API_KEY="sk-ant-secret-anthropic-key-000000", HTTP_ANTHROPIC_VERSION="2023-06-01",
        )

    def runs(self):
        return self.client.get("/api/runs/?all=1").data["results"]

    def detail(self, index=0):
        return self.client.get(f"/api/runs/{self.runs()[index]['id']}/").data

    def loop(self):
        """A two-tool agent loop, as any SDK in any language would send it."""
        use = lambda i, name, **args: {"type": "tool_use", "id": i, "name": name, "input": args}
        result = lambda i, content: {"type": "tool_result", "tool_use_id": i, "content": content}
        self.reply([{"type": "text", "text": "Looking."}, use("t1", "lookup_order", order_id=1042)], "tool_use")
        self.reply([use("t2", "track_parcel", carrier="DHL")], "tool_use")
        self.reply([{"type": "text", "text": "It arrives on the 12th."}])
        messages = [{"role": "user", "content": "Where is order 1042?"}]
        first = self.ask(messages).json()
        messages += [{"role": "assistant", "content": first["content"]},
                     {"role": "user", "content": [result("t1", "carrier DHL")]}]
        second = self.ask(messages).json()
        messages += [{"role": "assistant", "content": second["content"]},
                     {"role": "user", "content": [result("t2", "eta 12th")]}]
        return self.ask(messages)

    def test_request_and_response_pass_through_unchanged(self):
        self.reply([{"type": "text", "text": "hi"}], headers={"anthropic-ratelimit-requests-remaining": "9"})
        response = self.ask([{"role": "user", "content": "hello"}])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["content"][0]["text"], "hi")
        self.assertEqual(response["request-id"], "req_1")
        self.assertEqual(response["anthropic-ratelimit-requests-remaining"], "9")
        sent = self.upstream_requests[0]
        self.assertEqual(str(sent.url), "https://api.anthropic.com/v1/messages")
        self.assertEqual(sent.headers["x-api-key"], "sk-ant-secret-anthropic-key-000000")
        self.assertEqual(sent.headers["anthropic-version"], "2023-06-01")
        self.assertEqual(json.loads(sent.content)["messages"], [{"role": "user", "content": "hello"}])

    def test_an_agent_loop_becomes_one_run_with_tool_steps(self):
        self.assertEqual(self.loop().status_code, 200)
        (run,) = self.runs()
        self.assertEqual((run["name"], run["status"], run["metadata"]),
                         ("Where is order 1042?", "success", {"recorded": "by proxy"}))
        run = self.detail()
        self.assertEqual([(s["kind"], s["name"]) for s in run["steps"]], [
            ("llm", "messages"), ("tool", "lookup_order"), ("llm", "messages"),
            ("tool", "track_parcel"), ("llm", "messages")])
        self.assertEqual(run["steps"][1]["input"], {"order_id": 1042})
        self.assertEqual(run["steps"][1]["output"], "carrier DHL")
        self.assertEqual(run["output"], {"text": "It arrives on the 12th.", "stop_reason": "end_turn"})
        self.assertEqual(run["total_tokens"], 4500)
        self.assertEqual(run["steps"][0]["cost_usd"], "0.014000")

    def test_the_anthropic_key_is_never_stored(self):
        self.loop()
        from .models import Run, Step

        stored = json.dumps([list(Run.objects.values()), list(Step.objects.values())], default=str)
        self.assertNotIn("sk-ant-secret", stored)
        self.assertNotIn("x-api-key", stored.lower())

    def test_a_new_conversation_is_a_new_run_and_identical_openings_stay_apart(self):
        use = {"type": "tool_use", "id": "a1", "name": "f", "input": {}}
        opening = [{"role": "user", "content": "Where is my order?"}]
        self.reply([use], "tool_use")
        self.reply([{**use, "id": "b1"}], "tool_use")
        a = self.ask(opening).json()
        b = self.ask(opening).json()
        self.assertEqual(len(self.runs()), 2)
        self.reply([{"type": "text", "text": "for b"}])
        self.reply([{"type": "text", "text": "for a"}])
        answer = lambda reply, i: opening + [{"role": "assistant", "content": reply["content"]},
                                             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": i, "content": "ok"}]}]
        self.ask(answer(b, "b1"))
        self.ask(answer(a, "a1"))
        outputs = sorted((run["started_at"], self.client.get(f"/api/runs/{run['id']}/").data["output"]["text"])
                         for run in self.runs())
        self.assertEqual([text for _, text in outputs], ["for a", "for b"])

    def test_a_retryable_error_keeps_the_run_open_for_the_retry(self):
        overloaded = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
        self.reply(overloaded, status=529)
        self.reply([{"type": "text", "text": "second time lucky"}])
        question = [{"role": "user", "content": "hello"}]
        failed = self.ask(question)
        self.assertEqual((failed.status_code, failed.json()), (529, overloaded))   # passed on as it came
        self.assertEqual(self.ask(question).status_code, 200)
        (run,) = self.runs()
        steps = self.detail()["steps"]
        self.assertEqual(run["status"], "success")
        self.assertEqual([bool(s["error"]) for s in steps], [True, False])
        self.assertIn("529 overloaded_error", steps[0]["error"])

    def test_a_permanent_error_fails_the_run(self):
        self.reply({"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}, status=400)
        self.assertEqual(self.ask([{"role": "user", "content": "hello"}]).status_code, 400)
        self.assertEqual((self.runs()[0]["status"], self.runs()[0]["error"]), ("failed", "400 invalid_request_error: bad"))

    def test_streamed_replies_are_relayed_and_rebuilt(self):
        events = [
            {"type": "message_start", "message": {**self.message([], None), "usage": {"input_tokens": 1000, "output_tokens": 1}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Let me "}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "check."}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1,
             "content_block": {"type": "tool_use", "id": "t1", "name": "lookup_order", "input": {}}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"order_'}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": 'id": 1042}'}},
            {"type": "content_block_stop", "index": 1},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 40}},
            {"type": "message_stop"},
        ]
        wire = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        self.replies.append(self.httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"}))
        response = self.ask([{"role": "user", "content": "Where is order 1042?"}], stream=True)
        self.assertEqual(response["Content-Type"], "text/event-stream")
        self.assertEqual(b"".join(response.streaming_content).decode(), wire)       # byte for byte
        run = self.detail()
        self.assertEqual(run["status"], "running")                                  # waiting for the tool result
        output = run["steps"][0]["output"]
        self.assertEqual(output["stop_reason"], "tool_use")
        self.assertEqual(output["content"][0]["text"], "Let me check.")
        self.assertEqual(output["content"][1]["input"], {"order_id": 1042})
        self.assertEqual((run["steps"][0]["input_tokens"], run["steps"][0]["output_tokens"]), (1000, 40))

    def test_redaction_applies_to_proxied_runs(self):
        self.reply([{"type": "text", "text": "Sent to dana@example.com"}])
        self.ask([{"role": "user", "content": "I am dana@example.com, card 4242 4242 4242 4242"}])
        run = self.detail()
        stored = json.dumps([run["name"], run["input"], run["output"], run["steps"]])
        self.assertNotIn("dana@example.com", stored)
        self.assertNotIn("4242", stored)
        self.assertIn("[email]", run["name"])
        # ...but Claude still received the real message.
        self.assertIn("dana@example.com", self.upstream_requests[0].content.decode())

    def test_other_endpoints_are_forwarded_without_recording(self):
        self.replies.append(self.httpx.Response(200, json={"input_tokens": 12}))
        self.replies.append(self.httpx.Response(200, json={"data": []}))
        counted = self.client.post(f"{self.base}/v1/messages/count_tokens?beta=true", {"messages": []}, format="json")
        listed = self.client.get(f"{self.base}/v1/models")
        self.assertEqual((counted.json(), listed.json()), ({"input_tokens": 12}, {"data": []}))
        self.assertEqual(str(self.upstream_requests[0].url), "https://api.anthropic.com/v1/messages/count_tokens?beta=true")
        self.assertEqual(self.upstream_requests[1].method, "GET")
        self.assertEqual(self.runs(), [])

    def test_key_can_come_from_a_header_and_a_bad_key_is_refused(self):
        self.reply([{"type": "text", "text": "hi"}])
        ok = self.client.post("/proxy/v1/messages", {"model": "m", "max_tokens": 1, "messages": []}, format="json",
                              HTTP_X_AGENTDEBUG_KEY=self.project.api_key, HTTP_X_AGENTDEBUG_AGENT="billing")
        self.assertEqual(ok.status_code, 200)
        self.assertNotIn("x-agentdebug-key", self.upstream_requests[0].headers)
        self.assertEqual(self.runs()[0]["agent"], "billing")
        refused = self.ask([{"role": "user", "content": "hello"}], base="/proxy/adb_wrong")
        self.assertEqual((refused.status_code, refused.json()["error"]["type"]), (401, "authentication_error"))
        self.assertEqual(len(self.upstream_requests), 1)

    def test_unreachable_upstream_is_a_502_in_the_api_error_shape(self):
        def refuse(request):
            raise self.httpx.ConnectError("no route")

        from . import proxy

        proxy._http = self.httpx.Client(transport=self.httpx.MockTransport(refuse))
        response = self.ask([{"role": "user", "content": "hello"}])
        self.assertEqual((response.status_code, response.json()["type"]), (502, "error"))
        self.assertEqual(self.runs()[0]["status"], "running")    # retryable: the SDK will try again


class OtelTests(SignedInTestCase):
    TRACE = "0af7651916cd43dd8448eb211c80319c"
    T0 = 1_780_000_000_000_000_000   # nanoseconds

    def setUp(self):
        super().setUp()
        self.project = Project.objects.create(name="traced")
        self.join(self.project)
        self.key = {"HTTP_X_AGENTDEBUG_KEY": self.project.api_key}

    def span(self, span_id, name, parent="", start=0, seconds=1, error="", trace=None, **attrs):
        def value(v):
            if isinstance(v, bool):
                return {"boolValue": v}
            if isinstance(v, int):
                return {"intValue": str(v)}
            return {"stringValue": v if isinstance(v, str) else json.dumps(v)}

        start_ns = self.T0 + start * 1_000_000_000
        return {
            "traceId": trace or self.TRACE, "spanId": f"{span_id:016x}",
            "parentSpanId": f"{parent:016x}" if parent else "", "name": name,
            "startTimeUnixNano": str(start_ns), "endTimeUnixNano": str(start_ns + seconds * 1_000_000_000),
            "attributes": [{"key": k.replace("__", "."), "value": value(v)} for k, v in attrs.items()],
            "status": {"code": 2, "message": error} if error else {},
        }

    def send(self, *spans, **extra):
        body = {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}
        return self.client.post("/otel/v1/traces", body, format="json", **{**self.key, **extra})

    def runs(self):
        return self.client.get("/api/runs/?all=1").data["results"]

    def run_named(self, name):
        run = next(r for r in self.runs() if r["name"] == name)
        return self.client.get(f"/api/runs/{run['id']}/").data

    def agent_trace(self):
        """request -> agent -> (model call, tool, model call), in GenAI convention attributes."""
        return [
            self.span(1, "POST /support", seconds=10),
            self.span(2, "invoke_agent support", parent=1, seconds=9,
                      gen_ai__operation__name="invoke_agent", gen_ai__agent__name="support"),
            self.span(3, "chat claude-opus-5-5", parent=2, start=0, seconds=2,
                      gen_ai__operation__name="chat", gen_ai__request__model="claude-opus-5-5",
                      gen_ai__usage__input_tokens=1000, gen_ai__usage__output_tokens=500,
                      gen_ai__input__messages=[{"role": "user", "content": "Where is order 1042?"}],
                      gen_ai__output__messages=[{"role": "assistant", "content": "checking"}]),
            self.span(4, "execute_tool lookup_order", parent=2, start=2, seconds=1,
                      gen_ai__operation__name="execute_tool", gen_ai__tool__name="lookup_order",
                      gen_ai__tool__call__arguments={"order_id": 1042}, gen_ai__tool__call__result="shipped"),
            self.span(5, "chat claude-opus-5-5", parent=2, start=3, seconds=2,
                      gen_ai__operation__name="chat", gen_ai__request__model="claude-opus-5-5",
                      gen_ai__usage__input_tokens=1200, gen_ai__usage__output_tokens=100),
        ]

    def test_a_trace_becomes_one_run_with_steps(self):
        self.assertEqual(self.send(*self.agent_trace()).status_code, 200)
        (run,) = self.runs()
        self.assertEqual((run["name"], run["agent"], run["status"]), ("invoke_agent support", "support", "success"))
        self.assertEqual(run["metadata"], {"recorded": "by opentelemetry", "trace_id": self.TRACE})
        run = self.run_named("invoke_agent support")
        self.assertEqual([(s["kind"], s["name"], s["duration_ms"]) for s in run["steps"]], [
            ("llm", "chat claude-opus-5-5", 2000), ("tool", "lookup_order", 1000), ("llm", "chat claude-opus-5-5", 2000)])
        first, tool = run["steps"][0], run["steps"][1]
        self.assertEqual((first["model"], first["input_tokens"], first["output_tokens"], first["cost_usd"]),
                         ("claude-opus-5-5", 1000, 500, "0.014000"))
        self.assertEqual(first["input"], [{"role": "user", "content": "Where is order 1042?"}])
        self.assertEqual((tool["input"], tool["output"]), ({"order_id": 1042}, "shipped"))

    def test_protobuf_and_gzip_are_accepted(self):
        import gzip

        from google.protobuf.json_format import ParseDict
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

        def binary(span):
            ids = {k: bytes.fromhex(span[k]) for k in ("traceId", "spanId", "parentSpanId") if span[k]}
            import base64
            return {**{k: v for k, v in span.items() if k != "parentSpanId" or v},
                    **{k: base64.b64encode(v).decode() for k, v in ids.items()}}

        message = ParseDict({"resourceSpans": [{"scopeSpans": [{"spans": [binary(s) for s in self.agent_trace()]}]}]},
                            ExportTraceServiceRequest())
        response = self.client.post("/otel/v1/traces", gzip.compress(message.SerializeToString()),
                                    content_type="application/x-protobuf", HTTP_CONTENT_ENCODING="gzip", **self.key)
        self.assertEqual((response.status_code, response.content, response["Content-Type"]),
                         (200, b"", "application/x-protobuf"))
        self.assertEqual(len(self.run_named("invoke_agent support")["steps"]), 3)

    def test_spans_arriving_children_first_fill_in_the_run(self):
        request, agent, first, tool, second = self.agent_trace()
        self.send(first, tool)
        (run,) = self.runs()
        self.assertEqual((run["status"], run["name"]), ("running", f"trace {self.TRACE[:8]}"))
        self.send(second, agent)
        self.send(request)
        self.send(request)          # an exporter retry changes nothing
        (run,) = self.runs()
        self.assertEqual((run["status"], run["name"], run["step_count"]), ("success", "invoke_agent support", 3))

    def test_nested_agents_become_sub_agent_runs(self):
        spans = self.agent_trace() + [
            self.span(6, "invoke_agent refunds", parent=4, start=2, seconds=1,
                      gen_ai__operation__name="invoke_agent", gen_ai__agent__name="refunds"),
            self.span(7, "chat claude-opus-5-5", parent=6, start=2, seconds=1, gen_ai__operation__name="chat"),
        ]
        self.send(*spans)
        self.assertEqual(len(self.runs()), 2)
        top = self.client.get("/api/runs/").data["results"]
        self.assertEqual([r["name"] for r in top], ["invoke_agent support"])
        child = self.run_named("invoke_agent refunds")
        parent = self.run_named("invoke_agent support")
        self.assertEqual(str(child["parent"]), str(parent["id"]))
        self.assertEqual(child["parent_span"], parent["steps"][1]["span_id"])      # under the tool that called it
        self.assertEqual((child["agent"], len(child["steps"]), len(parent["steps"])), ("refunds", 1, 3))
        self.assertEqual([d["name"] for d in parent["descendants"]], ["invoke_agent refunds"])

    def test_a_failed_span_fails_its_step_and_run(self):
        self.send(
            self.span(1, "invoke_agent a", error="tool blew up", gen_ai__operation__name="invoke_agent"),
            self.span(2, "execute_tool charge", parent=1, error="CardDeclined", gen_ai__operation__name="execute_tool"),
        )
        run = self.run_named("invoke_agent a")
        self.assertEqual((run["status"], run["error"], run["steps"][0]["error"]), ("failed", "tool blew up", "CardDeclined"))

    def test_openinference_and_openllmetry_attributes_are_understood(self):
        self.send(
            self.span(1, "agent", openinference__span__kind="AGENT"),
            self.span(2, "ChatAnthropic", parent=1, start=0, openinference__span__kind="LLM", llm__model_name="claude-opus-5-5",
                      llm__token_count__prompt=10, llm__token_count__completion=5, input__value={"q": "hi"},
                      output__value="hello"),
            self.span(3, "search", parent=1, start=1, openinference__span__kind="TOOL", tool__name="search"),
            self.span(4, "anthropic.chat", parent=1, start=2, llm__request__type="chat",
                      gen_ai__request__model="claude-opus-5-5", gen_ai__usage__prompt_tokens=7,
                      gen_ai__prompt__0__content="hi there", gen_ai__completion__0__content="hello back"),
        )
        steps = self.run_named("agent")["steps"]
        self.assertEqual([(s["kind"], s["name"]) for s in steps],
                         [("llm", "ChatAnthropic"), ("tool", "search"), ("llm", "anthropic.chat")])
        self.assertEqual((steps[0]["input"], steps[0]["output"], steps[0]["input_tokens"]), ({"q": "hi"}, "hello", 10))
        self.assertEqual((steps[3 - 1]["input"], steps[2]["output"], steps[2]["input_tokens"]),
                         ({"0.content": "hi there"}, {"0.content": "hello back"}, 7))

    def test_a_trace_without_agent_spans_is_still_a_run(self):
        self.send(self.span(1, "POST /chat"), self.span(2, "chat m", parent=1, gen_ai__operation__name="chat"))
        run = self.run_named("POST /chat")
        self.assertEqual((run["status"], len(run["steps"])), ("success", 1))

    def test_redaction_applies(self):
        self.send(self.span(1, "chat m", gen_ai__operation__name="chat",
                            gen_ai__input__messages=[{"role": "user", "content": "I am dana@example.com"}]))
        from .models import OtelSpan

        self.assertNotIn("dana@example.com", json.dumps(self.run_named("chat m")["steps"]))
        self.assertNotIn("dana@example.com", json.dumps(list(OtelSpan.objects.values_list("data", flat=True))))
        self.project.redact_on_ingest = False
        self.project.save()
        self.send(self.span(1, "chat m", trace="1" * 32, gen_ai__operation__name="chat",
                            gen_ai__input__messages="mail dana@example.com"))
        self.assertIn("dana@example.com", json.dumps([self.client.get(f"/api/runs/{r['id']}/").data["steps"] for r in self.runs()]))

    def test_keys_other_signals_and_bad_bodies(self):
        span = self.span(1, "chat m", gen_ai__operation__name="chat")
        body = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
        self.assertEqual(self.client.post("/otel/v1/traces", body, format="json").status_code, 401)
        self.assertEqual(self.client.post("/otel/v1/traces", body, format="json", HTTP_X_AGENTDEBUG_KEY="adb_no").status_code, 401)
        self.assertEqual(self.runs(), [])
        bearer = self.client.post("/otel/v1/traces", body, format="json", HTTP_AUTHORIZATION=f"Bearer {self.project.api_key}")
        in_path = self.client.post(f"/otel/{self.project.api_key}/v1/traces", body, format="json")
        self.assertEqual((bearer.status_code, in_path.status_code, len(self.runs())), (200, 200, 1))
        self.assertEqual(self.client.post("/otel/v1/metrics", {"resourceMetrics": []}, format="json", **self.key).status_code, 200)
        garbage = self.client.post("/otel/v1/traces", b"\xff\xff not protobuf", content_type="application/x-protobuf", **self.key)
        self.assertEqual(garbage.status_code, 400)

    def test_members_only(self):
        self.send(*self.agent_trace())
        other = get_user_model().objects.create_user("outsider", password="pw-for-tests")
        self.client.force_authenticate(other)
        self.assertEqual(self.runs(), [])

    def test_a_bare_twin_of_a_model_call_is_not_counted_twice(self):
        call = dict(parent=1, start=0, seconds=2, gen_ai__request__model="claude-opus-5-5",
                    gen_ai__usage__input_tokens=900, gen_ai__usage__output_tokens=40)
        self.send(
            self.span(1, "invoke_agent a", seconds=9, gen_ai__operation__name="invoke_agent"),
            self.span(2, "anthropic.chat", gen_ai__input__messages=[{"role": "user", "content": "hi"}], **call),
            self.span(3, "anthropic.messages.create", **call),
            # Same numbers but later and not overlapping: a real second call.
            self.span(4, "anthropic.messages.create", **{**call, "start": 5}),
        )
        run = self.run_named("invoke_agent a")
        self.assertEqual([s["name"] for s in run["steps"]], ["anthropic.chat", "anthropic.messages.create"])
        self.assertEqual(run["total_tokens"], 1880)
