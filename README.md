# Agent Run Debugger

Record, inspect and compare AI agent runs. Agents post each step (model call,
tool call, inputs, outputs, timing, cost) to a Django API; a Next.js app shows a
timeline per run and a side-by-side diff of two runs.

- `backend/` Django 6 + Django REST Framework, PostgreSQL 16
- `frontend/` Next.js 16 (App Router, TypeScript, Tailwind CSS)
- [agentdebug-python](https://github.com/VaibhavBansal26/agentdebug-python) (separate repository): the Python package agents install
- `examples/sample_agent.py` scripted agent that produces three sample runs
- `examples/claude_agent.py` real Claude agent, recorded automatically
- `examples/multi_agent.py` scripted orchestrator with sub-agents (free to run)

## Run it

```bash
docker compose up -d --wait db            # Postgres on localhost:54329
cd backend
uv run python manage.py migrate
uv run python manage.py runserver 8000    # API on http://127.0.0.1:8000
```

```bash
cd frontend
npm install
npm run dev                               # UI on http://localhost:3000
```

Create a sign-in for the UI. This makes a user named `dev` and writes its
password to `backend/.dev-credentials` (not committed):

```bash
cd backend && uv run python manage.py seed_dev_user
```

Or create your own account on the UI's "Create one" link (`/signup`).

Create a project, then send sample runs with its key. `--owner` makes that
user an owner, so the project's runs show up for them:

```bash
cd backend
KEY=$(uv run python manage.py create_project demo --owner dev)
uv run python ../examples/sample_agent.py --api-key "$KEY" --scenario all
```

### Recording your own agent

Install the package in your agent's project and set two variables (the key
comes from the Projects page):

```bash
pip install agent-run-debugger
export AGENTDEBUG_URL=http://127.0.0.1:8000
export AGENTDEBUG_KEY=adb_...
```

Then add one line where your program starts, or set `AGENTDEBUG_AUTO=1` and
change no code:

```python
import agentdebug
agentdebug.init()
```

Every Claude request made with the `anthropic` package is recorded from then
on. Calls are grouped into runs by the conversation they carry, tool steps are
read from the messages, and everything is sent from a background thread.

The package lives in its own repository,
[agentdebug-python](https://github.com/VaibhavBansal26/agentdebug-python);
its README covers the settings, the optional explicit API (`run`, `@tool`,
`instrument`) and the limits of automatic recording.

`examples/claude_agent.py` is a complete agent using the explicit API. It
calls the real API, so it needs Anthropic credentials and is billed to your
account.

### Agents in other languages: proxy mode

An agent written in TypeScript, Go, Java or anything else needs no library.
Point its Anthropic base URL at the debugger, with the project key in the path:

```bash
export ANTHROPIC_BASE_URL=http://127.0.0.1:8000/proxy/adb_...
```

The official Python and TypeScript SDKs read `ANTHROPIC_BASE_URL`; in other
SDKs set the client's base URL option to the same value. The Projects page
shows the full URL for each project when you reveal its key.

The debugger forwards every request to the Claude API unchanged and returns
the response unchanged, streaming included. Requests to `/v1/messages` are
recorded on the way through, the same way the Python package records them:
grouped into runs by conversation, with tool steps read from the messages.
Redaction applies if the project has it on. Other endpoints (token counting,
models, files, batches) are forwarded without being recorded.

Before you use it:

- **Your Anthropic API key passes through the debugger.** It is forwarded in
  the request headers and never stored or logged, but whoever runs the
  debugger could read it. Only proxy through a debugger you run or trust.
- **The project key is in the URL**, so it can appear in web server access
  logs. Send it in an `x-agentdebug-key` header instead (base URL
  `…/proxy`) if your SDK lets you add default headers.
- It adds a network hop to every model call, and if the debugger is down the
  agent's calls fail. The Python package has neither drawback.
- Sub-agent runs are not linked in proxy mode; each conversation is its own
  run. An optional `x-agentdebug-agent` header labels the run's agent.
- A run whose agent stops mid-conversation is marked failed after 30 minutes.
- Each proxied request holds one server thread for as long as the model takes.

Set `ANTHROPIC_UPSTREAM_URL` on the backend to forward somewhere other than
`https://api.anthropic.com`.

### Agents that already emit OpenTelemetry traces

If the agent is instrumented with OpenTelemetry (OpenLLMetry, OpenInference,
a framework's built-in tracing, or your own spans), point its OTLP exporter
at the debugger. Nothing else changes, and the Claude API is called directly:

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:8000/otel
export OTEL_EXPORTER_OTLP_HEADERS=x-agentdebug-key=adb_...
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
```

The endpoint speaks OTLP over HTTP (protobuf or JSON, gzip accepted), not
gRPC. An `Authorization: Bearer adb_...` header works too, and so does putting
the key in the path (`/otel/adb_...`) for exporters that cannot send headers.

Each trace becomes a run:

- A span for a model call or a tool call becomes a step, with its model,
  token counts, input, output, timing and error.
- A span for an agent names the run. An agent span nested inside another
  agent becomes a sub-agent run, placed under the tool call that started it.
- Every other span (HTTP, database) only tells the debugger what is nested
  inside what. Metrics and logs are accepted and dropped.

Spans are recognised by their attributes: the OpenTelemetry GenAI conventions
(`gen_ai.*`), OpenInference (`openinference.span.kind`, `llm.*`,
`input.value`) and OpenLLMetry (`traceloop.*`). Redaction applies if the
project has it on.

Limits:

- What you see is what your instrumentation records. Many libraries leave
  message content out unless you turn it on, and then steps show only names,
  timing and tokens.
- A span is sent when it ends, so a run fills in as its parts finish rather
  than step by step, and a run page that is open while that happens may need
  a reload.
- A model call that some libraries report as two spans is counted once when
  the two overlap and carry the same numbers.
- Model providers other than Claude are recorded, but cost is only estimated
  for the Claude models in the price table.

### Several agents

A run started while another run is open becomes that run's **sub-agent run**.
The run page shows the whole tree: each sub-agent run sits, expandable, under
the orchestrator step that started it, and Explain reads the whole tree, so it
can name a step inside a sub-agent as the cause of the orchestrator's failure.

```python
from agentdebug import Client, as_agent, handoff, in_run

debug = Client(url, key)
with debug.run("plan trip", agent="orchestrator") as run:
    with run.step("tool", "delegate research"):
        with debug.run("find flights", agent="researcher"):   # sub-agent run
            ...
        pool.submit(in_run(research), topic)     # keep the open run in a thread
        ticket = handoff()                       # plain JSON; send it to another service
    with as_agent("critic"):                     # same run, steps labelled "critic"
        claude.messages.create(...)
```

- **Another process or service:** send it `handoff()` and start its run there
  with `client.run(..., parent=ticket)`. Both sides need the same project key.
- **Threads** do not inherit the open run; wrap the function with `in_run`.
  asyncio tasks inherit it without help.
- `parent=False` forces a separate top-level run.
- The run list shows top-level runs only (`/api/runs/?all=1` lists every run).
- A tree is cut off at 200 sub-agent runs.

Try it: `cd backend && uv run python ../examples/multi_agent.py --api-key "$KEY" --scenario all`
(add `--pace 3` and open the running run to watch the tree fill in).

### Redacting customer data

Runs hold whatever your agent saw: prompts, tool results, errors. Redaction
masks customer data and secrets in a run's and step's input, output, error
and metadata. There are two places to do it, and you can use both.

**In your agent, before anything is sent** (the data never leaves your process):

```python
debug = Client(url, key, redact=True)                              # built-in rules
debug = Client(url, key, redact=Redactor(keys=["notes"], allow=["email"],
                                         patterns=[(r"ORD-\d+", "[order]")]))
```

**On the server, before anything is stored:** each project has a "Redact
customer data" setting on the Projects page, which owners can change. It is on
for new projects and off for projects created before this feature.

What the built-in rules mask:

- by key name: the value under keys such as `email`, `phone`,
  `shippingAddress`, `first_name`, `password`, `api_key`, `card_number`,
  `ssn` becomes `[redacted]`;
- by pattern, inside any text: email addresses, card numbers (checksum
  verified), phone numbers (with `+` or in 3-3-4 form), US social security
  numbers and API keys become `[email]`, `[card]`, `[phone]`, `[ssn]`,
  `[secret]`.

What they do not:

- names, street addresses or anything else written in free text
  ("send it to Dana at 12 Elm Road");
- the names of runs, steps and agents, so keep customer data out of those;
- phone numbers written as a bare run of digits, which look like order numbers;
- runs stored before redaction was on. To mask those, run
  `uv run python manage.py redact_existing <project>` to see what would
  change, then add `--apply`. That overwrites the stored values for good and
  removes stored explanations of the changed runs.

Redaction cannot be undone, and a redacted value is also what Explain sends
to Claude and what a diff compares.

### Watching a run live

Open a run while its agent is still working and steps appear as they are
recorded. Ingest sends a Postgres `NOTIFY`; each open page holds a stream that
`LISTEN`s for it. To try it, slow the sample agent down and open the new run:

```bash
cd backend && uv run python ../examples/sample_agent.py --api-key "$KEY" --scenario success --pace 3
```

Each open stream holds one server thread and one database connection, which is
fine for local use but needs an async server before many people watch at once.

### Failure explanations

The run page has an **Explain with Claude** button. It sends the run's full
trace to Claude (`claude-opus-5-5`) and stores the answer with the run. Each
click that reaches Claude is billed to your Anthropic account. The backend needs
credentials in its environment before it starts:

```bash
export ANTHROPIC_API_KEY=...   # or sign in with: ant auth login
```

Tests: `cd backend && uv run python manage.py test`

### Accounts and project permissions

- Anyone who can reach the app can create an account at `/signup`. Set
  `ALLOW_SIGNUP=0` in `backend/.env` to turn that off.
- A user sees only the runs of projects they belong to. A new account belongs
  to none.
- The **Projects** page lets you create a project (you become its owner).
  Owners can add or remove members by username and see the project's API key.
  Members can view runs and request explanations, and can leave.
- A project always keeps at least one owner. A run in a project you are not in
  answers 404, the same as a run that does not exist.

## API

Ingest (header `Authorization: Bearer <project api key>`):

| Method | Path | Body |
|---|---|---|
| POST | `/api/ingest/runs/` | `{name, id?, input?, metadata?, agent?, parent_run_id?, parent_span?}` → `{id}` |
| POST | `/api/ingest/runs/<id>/steps/` | one step or a list of steps |
| POST | `/api/ingest/runs/<id>/finish/` | `{status: success\|failed, output?, error?}` |

Sign-in: `POST /api/auth/login/` with `{username, password}` returns `{token}`;
`POST /api/auth/signup/` takes the same body and creates the account first;
`POST /api/auth/logout/` deletes the token; `GET /api/auth/me/`.

Read (header `Authorization: Token <token>`):

| Method | Path |
|---|---|
| GET | `/api/runs/?status=&project=&q=&agent=&all=1` (top-level runs unless `all=1`) |
| GET | `/api/runs/<id>/` (includes `descendants`: every sub-agent run below it, with steps) |
| GET | `/api/runs/<a>/diff/<b>/` |
| POST | `/api/runs/<id>/explain/` (body `{regenerate?: true}`) |
| GET | `/api/runs/<id>/events/?after=<index>` (server-sent events: `step`, `tree` when a sub-agent run below changes, then `done`) |
| GET, POST | `/api/projects/` (POST body `{name}`) |
| POST | `/api/projects/<id>/members/` (owners; body `{username, role?: owner\|member}`) |
| PATCH | `/api/projects/<id>/` (owners; body `{redact_on_ingest: true\|false}`) |
| DELETE | `/api/projects/<id>/members/<user id>/` (owners, or yourself to leave) |

Every read path returns only what the signed-in user's projects contain.

## Not built yet

- Password reset, email verification, invitations for people without an account, deleting or renaming a project, rotating an API key.
- Date partitioning of the steps table, background jobs, production settings.
