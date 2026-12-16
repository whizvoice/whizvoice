"""Every screen agent tool_execution message tells the phone how long the server will wait
(`budget_ms`), so the device can bound its own waits instead of guessing. The value must be
the same timeout the server then passes to wait_for_tool_result.

Modules are read as text for the structural check (importing app.py starts clients).
"""
import json
import pathlib
import re
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

MODULES = ["screen_agent_tools.py", "maps_tools.py", "music_tools.py", "messaging_tools.py"]


@pytest.mark.parametrize("module", MODULES)
def test_every_tool_execution_message_carries_budget_ms(module):
    src = (ROOT / module).read_text()
    starts = [m.start() for m in re.finditer(r'"type": "tool_execution"', src)]
    assert starts, module
    for s in starts:
        # every message dict ends with the shared **tool_payload_chat_ids(...) line
        block = src[s : src.index("**tool_payload_chat_ids", s)]
        assert '"budget_ms"' in block, f"{module} message at offset {s} lacks budget_ms"


@pytest.mark.asyncio
async def test_send_tool_and_wait_budget_matches_timeout():
    from screen_agent_tools import _send_tool_and_wait

    ws = MagicMock()
    ws.send_text = AsyncMock()
    handler = MagicMock()
    handler.wait_for_tool_result = AsyncMock(return_value={"success": True})

    await _send_tool_and_wait("agent_press_back", {}, "u", ws, handler, None, timeout=8.0)

    sent = json.loads(ws.send_text.call_args.args[0])
    assert sent["budget_ms"] == 8000
    assert handler.wait_for_tool_result.call_args.kwargs["timeout"] == 8.0
