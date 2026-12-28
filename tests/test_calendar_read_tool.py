import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import device_control_tools
from device_control_tools import agent_get_calendar_events
from app import TOOL_REGISTRY, tools


class TestCalendarReadTool(unittest.TestCase):
    def _call(self, *args, **kwargs):
        with patch.object(device_control_tools, "_send_device_tool",
                          new=AsyncMock(return_value={"success": True})) as send:
            asyncio.run(agent_get_calendar_events(*args, **kwargs))
        return send

    def test_no_arguments_sends_empty_params(self):
        send = self._call(user_id="u1")
        self.assertEqual(send.call_args.args[0], "agent_get_calendar_events")
        self.assertEqual(send.call_args.args[1], {})

    def test_only_given_arguments_are_sent(self):
        send = self._call("2026-12-11", "2026-12-11", "lunch", 5, user_id="u1")
        self.assertEqual(send.call_args.args[1], {
            "start_time": "2026-12-11",
            "end_time": "2026-12-11",
            "query": "lunch",
            "max_results": 5,
        })

    def test_registry_maps_arguments_in_function_order(self):
        entry = TOOL_REGISTRY["agent_get_calendar_events"]
        mapped = entry["args_mapping"](
            {"start_time": "s", "end_time": "e", "query": "q", "max_results": 3},
            "u1", websocket="ws", tool_result_handler="trh", conversation_id="c1",
        )
        self.assertEqual(mapped, ("s", "e", "q", 3, "u1", "ws", "trh", "c1"))
        self.assertTrue(entry["needs_websocket"])

    def test_tool_is_advertised_with_no_required_arguments(self):
        schema = next(t for t in tools if t.get("name") == "agent_get_calendar_events")
        self.assertEqual(schema["input_schema"]["required"], [])


if __name__ == "__main__":
    unittest.main()
