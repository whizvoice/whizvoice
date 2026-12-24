"""Logs how long each database call takes and whether it ran on the event loop.

A call made on the event loop thread freezes every phone on this worker for its duration, so
`on_loop=True` lines are the ones that cost. Summarise a day of logs with scripts/db_timing_summary.py.
"""
import asyncio
import logging
import time

logger = logging.getLogger("db_timing")

SLOW_MS = 250
_STARTED = "whiz_db_call_started"
_REST_PREFIX = "/rest/v1/"


def _target(path: str) -> str:
    """The table or rpc name. Never the query string: it can hold message text."""
    return path.split(_REST_PREFIX, 1)[-1].strip("/")


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _request_started(request) -> None:
    request.extensions[_STARTED] = time.monotonic()


def _response_received(response) -> None:
    request = response.request
    started = request.extensions.get(_STARTED)
    if started is None:
        return
    ms = int((time.monotonic() - started) * 1000)
    logger.log(
        logging.WARNING if ms >= SLOW_MS else logging.INFO,
        f"db_call method={request.method} target={_target(request.url.path)} ms={ms} on_loop={_on_event_loop()}",
    )


def install(client) -> None:
    """Time every PostgREST request made through this Supabase client."""
    hooks = client.postgrest.session.event_hooks
    hooks["request"] = hooks["request"] + [_request_started]
    hooks["response"] = hooks["response"] + [_response_received]
    client.postgrest.session.event_hooks = hooks
