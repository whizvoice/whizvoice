"""A screen tool queued behind another one still runs, and its outcome must not be lost.

The asking turn is handed "Result pending..." at once. Before this, the real result that
arrived later went only to the phone, which ignores it: the chat kept the placeholder for
good, and the duplicate guard had already recorded the call as done when it was queued.

Now the real result replaces the placeholder in the stored chat, and the guard records the
call only once it has actually run.
"""
import asyncio
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app  # at import time: app needs an event loop, and the async test cases below close theirs
import tool_dedupe
from screen_agent_queue import PENDING_RESULT, ScreenAgentQueueManager
from tool_result_handler import ToolResultHandler
from tests.test_tool_dedupe import FakeRedis

DRAFT_ARGS = {"app": "sms", "contact_name": "Sam", "message": "Running late"}
SUCCESS = {"status": "success", "success": True}
TIMEOUT = {"status": "timeout", "timeout_seconds": 15.0, "request_id": "tool_aaa",
           "error": "Device did not respond in time"}


class TestQueueReportsDeferredResults(unittest.IsolatedAsyncioTestCase):
    async def queue_behind_a_running_tool(self, execute):
        """Start one tool, queue a second behind it. Returns (queue, release, first_task, reported)."""
        release = asyncio.Event()
        reported = []

        async def run(tool_name, tool_args, **context):
            if tool_name == "agent_first":
                await release.wait()
                return dict(SUCCESS)
            return await execute()

        async def on_result(result):
            reported.append(result)

        queue = ScreenAgentQueueManager()
        queue.set_execute_tool_func(run)
        first = asyncio.create_task(queue.enqueue("phone", "agent_first", {}, {}))
        await asyncio.sleep(0)
        handed_back = await queue.enqueue("phone", "agent_second", {}, {}, on_result=on_result)
        self.assertEqual(handed_back, PENDING_RESULT)
        self.assertEqual(reported, [])
        return queue, release, first, reported

    async def test_queued_tool_reports_its_real_result_when_it_runs(self):
        async def execute():
            return {"status": "success", "success": True, "action": "draft"}

        _, release, first, reported = await self.queue_behind_a_running_tool(execute)
        release.set()
        await first

        self.assertEqual(reported, [{"status": "success", "success": True, "action": "draft"}])

    async def test_queued_tool_that_raises_reports_a_failure(self):
        async def execute():
            raise RuntimeError("socket closed")

        _, release, first, reported = await self.queue_behind_a_running_tool(execute)
        release.set()
        await first

        self.assertEqual(len(reported), 1)
        self.assertFalse(reported[0]["success"])
        self.assertIn("socket closed", reported[0]["error"])

    async def test_cancelled_queued_tool_reports_that_it_never_ran(self):
        async def execute():
            self.fail("a cancelled tool must not run")

        queue, release, first, reported = await self.queue_behind_a_running_tool(execute)
        await queue.cancel_pending("phone")

        self.assertEqual(len(reported), 1)
        self.assertEqual(reported[0]["status"], "cancelled")
        self.assertFalse(tool_dedupe._succeeded(reported[0]))
        release.set()
        await first

    async def test_tool_that_runs_at_once_does_not_report_twice(self):
        reported = []

        async def run(tool_name, tool_args, **context):
            return dict(SUCCESS)

        async def on_result(result):
            reported.append(result)

        queue = ScreenAgentQueueManager()
        queue.set_execute_tool_func(run)
        result = await queue.enqueue("phone", "agent_first", {}, {}, on_result=on_result)

        self.assertEqual(result, SUCCESS)
        self.assertEqual(reported, [])


class AppQueueTestCase(unittest.TestCase):
    def setUp(self):
        self.app = app
        self.redis = FakeRedis()
        tool_dedupe.init_redis_client(self.redis)
        self.addCleanup(tool_dedupe.init_redis_client, None)
        self.handler = ToolResultHandler()
        for target, kwargs in (
            ("app.tool_result_handler", {"new": self.handler}),
            ("app.get_chat_messages_for_claude", {"new_callable": AsyncMock, "return_value": []}),
            ("app.update_tool_results", {"new_callable": AsyncMock}),
            ("app.update_tool_result_in_db", {"new_callable": MagicMock}),
        ):
            p = patch(target, **kwargs)
            mock = p.start()
            self.addCleanup(p.stop)
            setattr(self, "mock_" + target.rsplit(".", 1)[1], mock)

    def similar(self, tool="agent_draft_message", args=DRAFT_ARGS):
        return asyncio.run(tool_dedupe.find_recent_similar(tool, dict(args), "user_1"))

    def apply(self, result, tool="agent_draft_message", args=DRAFT_ARGS, confirmed=False):
        return asyncio.run(self.app.apply_queued_tool_result(
            tool, dict(args), "user_1", "req_1", confirmed,
            {"session_id": "sess_1", "tracking_conversation_id": 27486}, "toolu_1", result))


class TestQueuedCallIsNotRecordedUntilItRuns(AppQueueTestCase):
    def test_queueing_a_guarded_tool_does_not_mark_it_done(self):
        with patch("app.screen_agent_queue.enqueue", new_callable=AsyncMock,
                   return_value=PENDING_RESULT) as mock_enqueue:
            result = asyncio.run(self.app.execute_tool_with_queue(
                "agent_draft_message", dict(DRAFT_ARGS), "user_1", request_id="req_1",
                session_id="sess_1", device_id="phone", tracking_conversation_id=27486))

        self.assertEqual(result, PENDING_RESULT)
        self.assertIsNone(self.similar())
        self.assertTrue(callable(mock_enqueue.await_args.kwargs["on_result"]))

    def test_the_queue_callback_stores_the_result_for_the_asking_tool_call(self):
        from tool_result_handler import _current_tool_use_id

        async def scenario():
            _current_tool_use_id.set("toolu_9")
            with patch("app.screen_agent_queue.enqueue", new_callable=AsyncMock,
                       return_value=PENDING_RESULT) as mock_enqueue:
                await self.app.execute_tool_with_queue(
                    "agent_draft_message", {**DRAFT_ARGS, "confirm_duplicate": True}, "user_1",
                    request_id="req_1", session_id="sess_1", device_id="phone",
                    tracking_conversation_id=27486)
            _current_tool_use_id.set("another_turn")
            await mock_enqueue.await_args.kwargs["on_result"](dict(SUCCESS))

        asyncio.run(scenario())

        self.assertEqual(self.mock_update_tool_result_in_db.call_args.kwargs["tool_use_id"], "toolu_9")
        recorded = self.similar()
        self.assertTrue(recorded["confirmed"])
        self.assertNotIn("confirm_duplicate", recorded["args"])


class TestApplyQueuedToolResult(AppQueueTestCase):
    def test_success_replaces_the_placeholder_in_the_stored_chat(self):
        self.apply({"status": "success", "success": True, "action": "draft"})

        db = self.mock_update_tool_result_in_db.call_args.kwargs
        self.assertEqual(db["conversation_id"], 27486)
        self.assertEqual(db["tool_use_id"], "toolu_1")
        self.assertEqual(db["result_content"]["action"], "draft")
        session_id, updates = self.mock_update_tool_results.await_args.args
        self.assertEqual(session_id, "sess_1")
        self.assertEqual(json.loads(updates["toolu_1"])["action"], "draft")

    def test_success_is_recorded_in_the_guard_once_it_has_run(self):
        self.apply(dict(SUCCESS))
        self.assertEqual(self.similar()["request_id"], "req_1")

    def test_failure_is_stored_but_leaves_a_retry_free(self):
        self.apply({"status": "error", "success": False, "error": "Contact not found"})

        stored = self.mock_update_tool_result_in_db.call_args.kwargs["result_content"]
        self.assertEqual(stored["error"], "Contact not found")
        self.assertIsNone(self.similar())

    def test_cancelled_tool_is_stored_and_leaves_a_retry_free(self):
        self.apply({"status": "cancelled", "success": False, "error": "Cancelled before it ran."})

        stored = self.mock_update_tool_result_in_db.call_args.kwargs["result_content"]
        self.assertEqual(stored["status"], "cancelled")
        self.assertIsNone(self.similar())

    def test_timeout_of_a_guarded_tool_is_stored_as_outcome_unknown(self):
        asyncio.run(self.handler.wait_for_tool_result("tool_aaa", timeout=0.01))

        self.apply(dict(TIMEOUT), tool="agent_send_message",
                   args={"app": "whatsapp", "message": "Running late"})

        stored = self.mock_update_tool_result_in_db.call_args.kwargs["result_content"]
        self.assertTrue(stored["outcome_unknown"])
        held = self.similar("agent_send_message", {"app": "whatsapp", "message": "Running late"})
        self.assertEqual(held["outcome"], "unknown")
        self.assertEqual(self.handler.take_timed_out("tool_aaa")["tool_name"], "agent_send_message")

    def test_storage_failure_still_records_the_call(self):
        self.mock_update_tool_result_in_db.side_effect = RuntimeError("database down")

        self.apply(dict(SUCCESS))

        self.assertIsNotNone(self.similar())

    def test_turn_stores_the_real_result_instead_of_its_placeholder(self):
        # Two tools in one turn: the queue runs the second before the first one's result is
        # handed back, so the turn is still holding the placeholder when the real result lands.
        self.apply({"status": "success", "success": True, "action": "draft"})

        stored = self.app.prefer_late_result("toolu_1", PENDING_RESULT)
        self.assertEqual(stored["action"], "draft")

    def test_placeholder_stands_while_the_tool_has_not_run(self):
        self.assertEqual(self.app.prefer_late_result("toolu_1", PENDING_RESULT), PENDING_RESULT)

    def test_real_result_is_not_replaced(self):
        self.apply(dict(SUCCESS))
        real = {"status": "error", "error": "x"}
        self.assertIs(self.app.prefer_late_result("toolu_1", real), real)


if __name__ == "__main__":
    unittest.main()
