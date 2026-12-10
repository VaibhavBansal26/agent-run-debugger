"""Live event stream for one run, as server-sent events.

Ingest calls `notify_run` when a run gets new steps or finishes. Each open
stream holds its own Postgres connection that LISTENs on the run's channel, so
it wakes up as soon as there is something new instead of polling.
"""

import json
import time

import psycopg
from django.db import connection

from .models import Run, Step
from .serializers import StepSerializer

KEEPALIVE_SECONDS = 15
MAX_STREAM_SECONDS = 30 * 60


def channel_for(run_id) -> str:
    return f"run_{run_id.hex}"


def notify_run(run_id) -> None:
    """Wake any open streams for this run. Delivered when the transaction commits."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_notify(%s, '')", [channel_for(run_id)])


def sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def run_events(run_id, after: int):
    """Yield `step` events for steps with index > after, then one `done` event."""
    settings = connection.settings_dict
    listener = psycopg.connect(
        dbname=settings["NAME"], user=settings["USER"], password=settings["PASSWORD"],
        host=settings["HOST"], port=settings["PORT"], autocommit=True,
    )
    deadline = time.monotonic() + MAX_STREAM_SECONDS
    try:
        # Listen before the first read so nothing can slip between the two.
        listener.execute(f'LISTEN "{channel_for(run_id)}"')
        while True:
            for step in Step.objects.filter(run_id=run_id, index__gt=after):
                after = step.index
                yield sse("step", StepSerializer(step).data)
            status = Run.objects.values_list("status", flat=True).get(pk=run_id)
            if status != Run.Status.RUNNING:
                yield sse("done", {"status": status})
                return
            if time.monotonic() > deadline:
                return
            woken = any(True for _ in listener.notifies(timeout=KEEPALIVE_SECONDS, stop_after=1))
            if not woken:
                # A comment line keeps proxies from closing an idle stream, and
                # lets the server notice a client that has gone away.
                yield ": keepalive\n\n"
    finally:
        listener.close()
