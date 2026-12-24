import asyncio
import logging
import os
import re
import sys
from types import SimpleNamespace

import httpx

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import db_timing
from db_timing_summary import summarize


def _client():
    """Something shaped like the Supabase client: its PostgREST session is an httpx.Client."""
    session = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[])),
        base_url="http://db.test/rest/v1",
        headers={"apikey": "topsecret"},
    )
    client = SimpleNamespace(postgrest=SimpleNamespace(session=session))
    db_timing.install(client)
    return session


def test_logs_method_target_and_duration(caplog):
    caplog.set_level(logging.INFO, logger="db_timing")
    _client().get("/messages", params={"select": "id"})
    assert re.search(r"db_call method=GET target=messages ms=\d+ on_loop=False", caplog.text)


def test_query_string_and_headers_are_not_logged(caplog):
    caplog.set_level(logging.INFO, logger="db_timing")
    _client().get("/messages", params={"content": "eq.secret"})
    assert "db_call" in caplog.text
    assert "secret" not in caplog.text and "topsecret" not in caplog.text


def test_rpc_target_keeps_the_function_name(caplog):
    caplog.set_level(logging.INFO, logger="db_timing")
    _client().post("/rpc/get_decrypted_key", json={})
    assert "method=POST target=rpc/get_decrypted_key" in caplog.text


def test_call_on_the_event_loop_is_marked(caplog):
    caplog.set_level(logging.INFO, logger="db_timing")
    session = _client()

    async def call_from_a_coroutine():
        session.get("/messages")

    asyncio.run(call_from_a_coroutine())
    assert "on_loop=True" in caplog.text


def test_slow_call_is_a_warning(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="db_timing")
    monkeypatch.setattr(db_timing, "SLOW_MS", 0)
    _client().get("/messages")
    assert caplog.records[-1].levelname == "WARNING"


def test_summary_script_reports_count_p50_p95_max_and_loop_time():
    prefix = "Dec 24 17:46:56 host whizvoice[3369626]: INFO:db_timing:"
    lines = [
        prefix + "db_call method=GET target=messages ms=10 on_loop=True",
        prefix + "db_call method=GET target=messages ms=20 on_loop=True",
        "Dec 24 17:46:57 host whizvoice[3369626]: INFO:app:something else",
        prefix + "db_call method=GET target=messages ms=30 on_loop=True",
        "Dec 24 17:46:58 host whizvoice[3369626]: WARNING:db_timing:db_call method=GET target=messages ms=400 on_loop=False",
    ]
    rows = summarize(lines)
    assert rows["GET messages"] == {"count": 4, "p50": 25, "p95": 400, "max": 400, "loop_ms": 60}
