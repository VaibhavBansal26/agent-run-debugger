# Agent Run Debugger

Record, inspect and compare AI agent runs. Agents post each step (model call,
tool call, inputs, outputs, timing, cost) to a Django API; a Next.js app shows a
timeline per run and a side-by-side diff of two runs.

- `backend/` Django 6 + Django REST Framework, PostgreSQL 16
- `frontend/` Next.js 16 (App Router, TypeScript, Tailwind CSS)
- `sdk/agentdebug.py` small Python client, standard library only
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
python3 ../examples/sample_agent.py --api-key "$KEY" --scenario all
```

### Recording a Claude agent automatically

Copy `sdk/agentdebug.py` into your agent's project, then:

```python
import anthropic
from agentdebug import Client, instrument, tool

debug = Client("http://127.0.0.1:8000", project_api_key)
claude = instrument(anthropic.Anthropic(), debug)

@tool
def lookup_order(order_id): ...

with debug.run("order status question", input={"question": question}):
    claude.messages.create(...)   # an "llm" step: prompt, reply, tokens, cost
    lookup_order(1042)            # a "tool" step: arguments, result, errors
```

- `instrument()` records `messages.create`, `messages.parse` and
  `messages.stream`, and the same under `beta.messages`, including streamed
  replies. A call made outside `debug.run(...)` gets a run of its own.
- Cost is an estimate from the price table in `agentdebug.py`; models not in
  the table are recorded with a cost of 0.
- If the debugger is unreachable, the Claude call still succeeds and a warning
  is raised instead.
- Not recorded: streamed replies from `AsyncAnthropic`, and requests made by
  the SDK's beta tool runner.

`examples/claude_agent.py` is a complete agent built this way. It calls the
real API, so it needs Anthropic credentials and is billed to your account.

SDK tests (offline): `cd backend && uv run python -m unittest discover -s ../sdk -p "test_*.py"`

### Several agents

A run started while another run is open becomes that run's **sub-agent run**.
The run page shows the whole tree: each sub-agent run sits, expandable, under
the orchestrator step that started it, and Explain reads the whole tree, so it
can name a step inside a sub-agent as the cause of the orchestrator's failure.

```python
from agentdebug import as_agent, handoff, in_run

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

Try it: `python3 examples/multi_agent.py --api-key "$KEY" --scenario all`
(add `--pace 3` and open the running run to watch the tree fill in).

### Watching a run live

Open a run while its agent is still working and steps appear as they are
recorded. Ingest sends a Postgres `NOTIFY`; each open page holds a stream that
`LISTEN`s for it. To try it, slow the sample agent down and open the new run:

```bash
python3 examples/sample_agent.py --api-key "$KEY" --scenario success --pace 3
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
| POST | `/api/ingest/runs/` | `{name, input?, metadata?, agent?, parent_run_id?, parent_span?}` → `{id}` |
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
| DELETE | `/api/projects/<id>/members/<user id>/` (owners, or yourself to leave) |

Every read path returns only what the signed-in user's projects contain.

## Not built yet

- Password reset, email verification, invitations for people without an account, deleting or renaming a project, rotating an API key.
- Date partitioning of the steps table, background jobs, production settings.
