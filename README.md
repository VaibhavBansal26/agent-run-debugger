# Agent Run Debugger

Record, inspect and compare AI agent runs. Agents post each step (model call,
tool call, inputs, outputs, timing, cost) to a Django API; a Next.js app shows a
timeline per run and a side-by-side diff of two runs.

- `backend/` Django 6 + Django REST Framework, PostgreSQL 16
- `frontend/` Next.js 16 (App Router, TypeScript, Tailwind CSS)
- `sdk/agentdebug.py` small Python client, standard library only
- `examples/sample_agent.py` scripted agent that produces three sample runs
- `examples/claude_agent.py` real Claude agent, recorded automatically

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

For a named account with your own password, use `uv run python manage.py createsuperuser`.

Create a project, then send sample runs with its key:

```bash
cd backend
KEY=$(uv run python manage.py create_project demo)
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

## API

Ingest (header `Authorization: Bearer <project api key>`):

| Method | Path | Body |
|---|---|---|
| POST | `/api/ingest/runs/` | `{name, input?, metadata?}` → `{id}` |
| POST | `/api/ingest/runs/<id>/steps/` | one step or a list of steps |
| POST | `/api/ingest/runs/<id>/finish/` | `{status: success\|failed, output?, error?}` |

Sign-in: `POST /api/auth/login/` with `{username, password}` returns `{token}`;
`POST /api/auth/logout/` deletes it; `GET /api/auth/me/`.

Read (header `Authorization: Token <token>`):

| Method | Path |
|---|---|
| GET | `/api/runs/?status=&project=&q=` |
| GET | `/api/runs/<id>/` |
| GET | `/api/runs/<a>/diff/<b>/` |
| POST | `/api/runs/<id>/explain/` (body `{regenerate?: true}`) |
| GET | `/api/runs/<id>/events/?after=<index>` (server-sent events: `step`, then `done`) |

## Not built yet

- Sign-up, password reset and per-project permissions (every signed-in user sees every project).
- Date partitioning of the steps table, background jobs, production settings.
