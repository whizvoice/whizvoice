"""What happens around a command the phone never acknowledged (bug 2024)."""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from starlette.websockets import WebSocketState

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from redis_managers import LocalObjectManager
from screen_agent_queue import ScreenAgentQueueManager
from tool_payload_ids import current_client_chat_id, current_turn_request_id
from tool_result_handler import ToolResultHandler, _current_session_id, _current_tool_use_id


class TestMarkUnconfirmed(unittest.IsolatedAsyncioTestCase):
    async def test_wait_returns_at_once_with_the_given_error(self):
        handler = ToolResultHandler()
        handler.register_pending_tool("tool_1")
        handler.mark_unconfirmed("tool_1", "never confirmed", 8.0)
        result = await asyncio.wait_for(handler.wait_for_tool_result("tool_1", timeout=25.0), 1.0)
        self.assertEqual(result, {"status": "timeout", "error": "never confirmed",
                                  "timeout_seconds": 8.0, "request_id": "tool_1"})
        self.assertEqual(handler._unconfirmed, {})

    async def test_late_result_can_still_be_claimed(self):
        handler = ToolResultHandler()
        handler.register_pending_tool("tool_2")
        handler.mark_unconfirmed("tool_2", "x", 8.0)
        await handler.wait_for_tool_result("tool_2", timeout=25.0)
        self.assertFalse(handler.handle_tool_result("tool_2", {"success": True}))
        self.assertIsNotNone(handler.take_timed_out("tool_2"))

    async def test_result_that_beat_the_mark_wins(self):
        handler = ToolResultHandler()
        handler.register_pending_tool("tool_3")
        handler.handle_tool_result("tool_3", {"success": True})
        handler.mark_unconfirmed("tool_3", "x", 8.0)
        self.assertEqual(await handler.wait_for_tool_result("tool_3", timeout=25.0), {"success": True})
        self.assertEqual(handler._unconfirmed, {})

    async def test_mark_nobody_waits_for_is_cleaned_up(self):
        handler = ToolResultHandler()
        handler.register_pending_tool("tool_4")
        handler.mark_unconfirmed("tool_4", "x", 8.0)
        handler.pending_executions["tool_4"].add_done_callback(lambda f: f.exception())
        handler.cleanup_old_executions(max_age_seconds=-1)
        self.assertEqual(handler._unconfirmed, {})


def _ws(device_id, state):
    return SimpleNamespace(state=SimpleNamespace(device_id=device_id), client_state=state)


class TestQueueKeepsTheDevice(unittest.IsolatedAsyncioTestCase):
    """A screen tool whose connection died must move to the same device's new one, never to
    another device that has the chat open."""

    async def _refresh(self, *live):
        local = LocalObjectManager()
        for i, ws in enumerate(live):
            await local.register_conversation_websocket(f"s{i}", "chat-A", ws)
        queue = ScreenAgentQueueManager()
        queue.set_redis_managers({"local_objects": local})
        stale = _ws("phone", WebSocketState.DISCONNECTED)
        context = {"websocket": stale, "conversation_id": 7, "device_id": "phone"}
        with patch("database.client_chat_id_for", return_value="chat-A"):
            await queue._refresh_websocket_if_stale(context)
        return context["websocket"], stale

    async def test_picks_the_same_device(self):
        tablet, phone = _ws("tablet", WebSocketState.CONNECTED), _ws("phone", WebSocketState.CONNECTED)
        chosen, _ = await self._refresh(tablet, phone)
        self.assertIs(chosen, phone)

    async def test_never_picks_another_device(self):
        chosen, stale = await self._refresh(_ws("tablet", WebSocketState.CONNECTED))
        self.assertIs(chosen, stale)


class TestQueuedToolKeepsItsOwnChat(unittest.IsolatedAsyncioTestCase):
    """A tool queued behind another chat's tool is run by that other turn's task. It must still go
    out, and report back, as part of the turn that asked for it."""

    async def test_queued_tool_runs_with_the_ids_of_the_turn_that_asked(self):
        first_may_finish = asyncio.Event()
        seen = {}

        async def execute(tool_name, tool_args, **context):
            if tool_name == "agent_first":
                await first_may_finish.wait()
            seen[tool_name] = (current_client_chat_id.get(), current_turn_request_id.get(),
                               _current_tool_use_id.get(), _current_session_id.get())
            return {"success": True}

        queue = ScreenAgentQueueManager()
        queue.set_execute_tool_func(execute)

        async def turn(tool_name, *ids):
            for var, value in zip((current_client_chat_id, current_turn_request_id,
                                   _current_tool_use_id, _current_session_id), ids):
                var.set(value)
            return await queue.enqueue("phone", tool_name, {}, {})

        first = asyncio.create_task(turn("agent_first", "chat-A", "turn-A", "use-A", "session-A"))
        await asyncio.sleep(0)
        self.assertEqual(
            await asyncio.create_task(turn("agent_second", "chat-B", "turn-B", "use-B", "session-B")),
            "Result pending...")
        first_may_finish.set()
        await first

        self.assertEqual(seen["agent_first"], ("chat-A", "turn-A", "use-A", "session-A"))
        self.assertEqual(seen["agent_second"], ("chat-B", "turn-B", "use-B", "session-B"))


if __name__ == "__main__":
    unittest.main()
