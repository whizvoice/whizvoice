"""agent_scroll is the generic "scroll any app" screen tool. The phone does the work; the server
declares the tool to the model and forwards the call. These tests pin that server side: the schema
the model sees, what goes over the WebSocket, and that app.py registers and advertises it.

app.py is read as text on purpose: importing it starts Stripe and Redis clients.
"""
import asyncio
import pathlib

import screen_agent_tools as sat


def _tool():
    return next(t for t in sat.screen_agent_tools if t["name"] == "agent_scroll")


def test_schema_requires_only_direction_and_lists_four_directions():
    schema = _tool()["input_schema"]
    assert schema["required"] == ["direction"]
    assert schema["properties"]["direction"]["enum"] == ["down", "up", "left", "right"]
    assert schema["properties"]["element_id"]["type"] == "integer"
    assert schema["properties"]["until_text"]["type"] == "string"


def test_description_tells_the_model_the_result_replaces_get_ui():
    d = _tool()["description"]
    assert "ANY app" in d and "agent_get_ui" in d and "moved" in d


def test_description_says_moved_is_absent_when_nothing_was_scrolled():
    # until_text already on screen -> scrolls=0 and no "moved", so the model does not read it as end of page.
    assert "moved is omitted" in _tool()["description"]


def test_wrapper_sends_only_given_params_with_a_25s_budget(monkeypatch):
    seen = {}

    async def fake(tool_name, params, *a, timeout=5.0, **k):
        seen.update(tool=tool_name, params=params, timeout=timeout)
        return {"success": True}

    monkeypatch.setattr(sat, "_send_tool_and_wait", fake)
    asyncio.run(sat.agent_scroll("down"))
    assert seen == {"tool": "agent_scroll", "params": {"direction": "down"}, "timeout": 25.0}
    asyncio.run(sat.agent_scroll("up", element_id=4, until_text="Terms"))
    assert seen["params"] == {"direction": "up", "element_id": 4, "until_text": "Terms"}


def test_app_registers_and_prompts_for_agent_scroll():
    src = pathlib.Path(sat.__file__).with_name("app.py").read_text()
    assert '"agent_scroll": {' in src
    assert "agent_get_ui / agent_click / agent_insert_text / agent_scroll" in src
