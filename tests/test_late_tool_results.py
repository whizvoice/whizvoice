"""A device timeout is not a failure: the phone may still finish the action.

2026-12-13, conversation 27486: agent_send_message timed out on the server after 8 s,
the model retried, and the phone's success for the FIRST request arrived 3 s later and
was dropped as an "unknown request". The message was sent twice.

Three behaviours close that:
  1. the handler remembers a timed-out request so its late result can still be applied;
  2. a timed-out guarded (non-idempotent) tool is recorded as "outcome unknown", so the
     duplicate guard stops a blind retry, and the model is told not to retry;
  3. the late result replaces the stored timeout and settles the guard entry.
"""
import asyncio
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tool_dedupe
from tool_result_handler import ToolResultHandler
from tests.test_tool_dedupe import FakeRedis

SEND_ARGS = {"app": "whatsapp", "message": "Adding the wet lube fixed the noise."}


class TestHandlerRemembersTimedOutRequests(unittest.TestCase):
    def timed_out_handler(self):
        handler = ToolResultHandler()
        result = asyncio.run(handler.wait_for_tool_result("req_1", timeout=0.05))
        return handler, result

    def test_timeout_result_names_the_device_request(self):
        _, result = self.timed_out_handler()
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["request_id"], "req_1")

    def test_late_result_is_claimable_once(self):
        handler, _ = self.timed_out_handler()
        handler.attach_late_context("req_1", {"tool_name": "agent_send_message"})

        # The waiter is gone, so normal delivery still reports "not delivered"...
        self.assertFalse(handler.handle_tool_result("req_1", {"status": "success"}))
        # ...but the request is remembered, with whatever context was attached.
        late = handler.take_timed_out("req_1")
        self.assertEqual(late["tool_name"], "agent_send_message")
        self.assertIsNone(handler.take_timed_out("req_1"))

    def test_request_that_never_timed_out_is_not_claimable(self):
        handler = ToolResultHandler()
        self.assertIsNone(handler.take_timed_out("never_seen"))

    def test_completed_request_is_not_remembered(self):
        handler = ToolResultHandler()

        async def scenario():
            handler.register_pending_tool("req_2")
            handler.handle_tool_result("req_2", {"status": "success"})
            return await handler.wait_for_tool_result("req_2", timeout=1.0)

        asyncio.run(scenario())
        self.assertIsNone(handler.take_timed_out("req_2"))

    def test_old_timed_out_requests_are_forgotten(self):
        handler, _ = self.timed_out_handler()
        handler._timed_out["req_1"]["at"] -= handler.LATE_RESULT_WINDOW_SECONDS + 1
        self.assertIsNone(handler.take_timed_out("req_1"))


class TestUnconfirmedGuardEntries(unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        tool_dedupe.init_redis_client(self.redis)

    def record_unconfirmed(self, device_request_id="tool_aaa"):
        asyncio.run(tool_dedupe.record_unconfirmed(
            "agent_send_message", dict(SEND_ARGS), "u1", "r1", device_request_id))

    def find(self):
        return asyncio.run(tool_dedupe.find_recent_similar("agent_send_message", dict(SEND_ARGS), "u1"))

    def resolve(self, result, device_request_id="tool_aaa"):
        asyncio.run(tool_dedupe.resolve_unconfirmed(
            "agent_send_message", "u1", device_request_id, result))

    def test_timed_out_call_blocks_a_similar_retry(self):
        self.record_unconfirmed()
        hit = self.find()
        self.assertIsNotNone(hit)
        self.assertEqual(hit["outcome"], "unknown")

    def test_warning_for_unknown_outcome_does_not_claim_success(self):
        self.record_unconfirmed()
        warning = tool_dedupe.build_duplicate_warning("agent_send_message", self.find(), 0)
        self.assertTrue(warning["duplicate_warning"])
        self.assertFalse(warning["executed"])
        self.assertNotIn("successfully", warning["message"])
        self.assertIn("may", warning["message"])
        self.assertIn("confirm_duplicate=true", warning["how_to_proceed"])

    def test_late_success_keeps_blocking_as_a_confirmed_call(self):
        self.record_unconfirmed()
        self.resolve({"status": "success", "success": True})
        hit = self.find()
        self.assertIsNotNone(hit)
        self.assertNotEqual(hit.get("outcome"), "unknown")

    def test_late_failure_frees_the_retry(self):
        self.record_unconfirmed()
        self.resolve({"status": "error", "error": "Send button not found"})
        self.assertIsNone(self.find())

    def test_resolving_another_request_leaves_the_entry_alone(self):
        self.record_unconfirmed("tool_aaa")
        self.resolve({"status": "error"}, device_request_id="tool_other")
        self.assertIsNotNone(self.find())

    def test_unguarded_tool_is_not_recorded(self):
        asyncio.run(tool_dedupe.record_unconfirmed(
            "agent_open_app", {"app_name": "Signal"}, "u1", "r1", "tool_bbb"))
        self.assertEqual(self.redis.zsets, {})

    def test_unknown_outcome_result_tells_the_model_not_to_retry(self):
        result = tool_dedupe.build_unknown_outcome("agent_send_message", 15.0)
        self.assertTrue(result["outcome_unknown"])
        self.assertEqual(result["status"], "timeout")
        self.assertIn("Do not call agent_send_message again", result["how_to_proceed"])


TIMEOUT = {"status": "timeout", "error": "Device did not respond within timeout period",
           "timeout_seconds": 15.0, "request_id": "tool_aaa"}


class TestTimeoutThroughExecuteToolWithQueue(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        for target, kwargs in (
            ("app.screen_agent_queue.is_screen_agent_tool", {"return_value": False}),
            ("app.get_chat_messages_for_claude", {"new_callable": AsyncMock, "return_value": []}),
            ("app.tool_dedupe.find_recent_similar", {"new_callable": AsyncMock, "return_value": None}),
        ):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        self.handler = ToolResultHandler()
        asyncio.run(self.handler.wait_for_tool_result("tool_aaa", timeout=0.01))
        p = patch("app.tool_result_handler", self.handler)
        p.start()
        self.addCleanup(p.stop)

    def run_tool(self, tool, args):
        return asyncio.run(self.app.execute_tool_with_queue(
            tool, dict(args), "user_1", request_id="req_1", session_id="sess_1",
            tracking_conversation_id=27486))

    @patch("app.tool_dedupe.record_unconfirmed", new_callable=AsyncMock)
    @patch("app.execute_tool", new_callable=AsyncMock)
    def test_guarded_timeout_is_recorded_and_reworded(self, mock_exec, mock_unconfirmed):
        mock_exec.return_value = dict(TIMEOUT)

        result = self.run_tool("agent_send_message", SEND_ARGS)

        self.assertTrue(result["outcome_unknown"])
        mock_unconfirmed.assert_awaited_once()
        self.assertEqual(mock_unconfirmed.await_args.args[4], "tool_aaa")
        late = self.handler.take_timed_out("tool_aaa")
        self.assertEqual(late["tool_name"], "agent_send_message")
        self.assertEqual(late["conversation_id"], 27486)
        self.assertEqual(late["user_id"], "user_1")

    @patch("app.tool_dedupe.record_unconfirmed", new_callable=AsyncMock)
    @patch("app.execute_tool", new_callable=AsyncMock)
    def test_unguarded_timeout_keeps_its_result_but_is_still_claimable(self, mock_exec, mock_unconfirmed):
        mock_exec.return_value = dict(TIMEOUT)

        result = self.run_tool("agent_open_app", {"app_name": "Signal"})

        self.assertEqual(result["status"], "timeout")
        self.assertNotIn("outcome_unknown", result)
        self.assertNotIn("request_id", result)
        mock_unconfirmed.assert_not_awaited()
        self.assertEqual(self.handler.take_timed_out("tool_aaa")["tool_name"], "agent_open_app")


class TestApplyLateToolResult(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        self.handler = ToolResultHandler()
        asyncio.run(self.handler.wait_for_tool_result("tool_aaa", timeout=0.01))
        self.handler._timed_out["tool_aaa"].update({
            "tool_use_id": "toolu_1", "session_id": "sess_1", "tool_name": "agent_send_message",
            "user_id": "user_1", "conversation_id": 27486,
        })
        p = patch("app.tool_result_handler", self.handler)
        p.start()
        self.addCleanup(p.stop)

    @patch("app.tool_dedupe.resolve_unconfirmed", new_callable=AsyncMock)
    @patch("app.update_tool_results", new_callable=AsyncMock)
    @patch("app.update_tool_result_in_db", new_callable=MagicMock)
    def test_late_success_replaces_the_stored_timeout(self, mock_db, mock_redis, mock_resolve):
        applied = asyncio.run(self.app.apply_late_tool_result(
            "tool_aaa", {"status": "success", "success": True, "action": "send_message"}))

        self.assertTrue(applied)
        stored = mock_db.call_args.kwargs["result_content"]
        self.assertEqual(stored["status"], "success")
        self.assertTrue(stored["arrived_after_timeout"])
        self.assertEqual(mock_db.call_args.kwargs["tool_use_id"], "toolu_1")
        self.assertEqual(mock_db.call_args.kwargs["conversation_id"], 27486)
        session_id, updates = mock_redis.await_args.args
        self.assertEqual(session_id, "sess_1")
        self.assertEqual(json.loads(updates["toolu_1"])["status"], "success")
        mock_resolve.assert_awaited_once()
        self.assertEqual(mock_resolve.await_args.args[:3], ("agent_send_message", "user_1", "tool_aaa"))

    @patch("app.tool_dedupe.resolve_unconfirmed", new_callable=AsyncMock)
    @patch("app.update_tool_results", new_callable=AsyncMock)
    @patch("app.update_tool_result_in_db", new_callable=MagicMock)
    def test_turn_stores_the_late_result_instead_of_its_timeout(self, mock_db, mock_redis, mock_resolve):
        # The turn can still be waiting for a slower parallel tool when the late result lands.
        # It must not write its timeout over the real outcome afterwards.
        asyncio.run(self.app.apply_late_tool_result("tool_aaa", {"status": "success", "success": True}))

        unknown = self.app.tool_dedupe.build_unknown_outcome("agent_send_message", 8.0)
        stored = self.app.prefer_late_result("toolu_1", unknown)
        self.assertEqual(stored["status"], "success")
        self.assertTrue(stored["arrived_after_timeout"])

    @patch("app.tool_dedupe.resolve_unconfirmed", new_callable=AsyncMock)
    @patch("app.update_tool_results", new_callable=AsyncMock)
    @patch("app.update_tool_result_in_db", new_callable=MagicMock)
    def test_late_result_does_not_replace_a_real_one(self, mock_db, mock_redis, mock_resolve):
        # One tool can send two commands; the second one's real result stands.
        asyncio.run(self.app.apply_late_tool_result("tool_aaa", {"status": "error", "error": "x"}))
        real = {"status": "success", "success": True}
        self.assertIs(self.app.prefer_late_result("toolu_1", real), real)

    def test_timeout_stands_when_nothing_arrived(self):
        self.assertIs(self.app.prefer_late_result("toolu_1", TIMEOUT), TIMEOUT)

    @patch("app.tool_dedupe.record_call", new_callable=AsyncMock)
    @patch("app.tool_dedupe.record_unconfirmed", new_callable=AsyncMock)
    @patch("app.update_tool_results", new_callable=AsyncMock)
    def test_result_that_landed_before_the_timeout_was_handled(self, mock_redis, mock_unconfirmed, mock_record):
        # The screen queue runs the next tool before it hands back this one's timeout, so the real
        # result can land first. Recording "unknown" then would block a retry for nothing.
        from tool_result_handler import _current_tool_use_id

        async def scenario():
            _current_tool_use_id.set("toolu_1")
            await self.app.apply_late_tool_result("tool_aaa", {"status": "success", "success": True})
            return await self.app._handle_device_timeout(
                "agent_send_message", dict(SEND_ARGS), "user_1", "req_1", dict(TIMEOUT), {})

        self.handler._timed_out["tool_aaa"] = {
            "tool_use_id": "toolu_1", "session_id": "sess_1", "at": self.handler._timed_out["tool_aaa"]["at"]}
        result = asyncio.run(scenario())

        self.assertEqual(result["status"], "success")
        mock_unconfirmed.assert_not_awaited()
        mock_record.assert_awaited_once()

    @patch("app.tool_dedupe.resolve_unconfirmed", new_callable=AsyncMock)
    @patch("app.update_tool_results", new_callable=AsyncMock)
    @patch("app.update_tool_result_in_db", new_callable=MagicMock)
    def test_result_for_a_request_that_never_timed_out_is_ignored(self, mock_db, mock_redis, mock_resolve):
        applied = asyncio.run(self.app.apply_late_tool_result("tool_zzz", {"status": "success"}))

        self.assertFalse(applied)
        mock_db.assert_not_called()
        mock_redis.assert_not_awaited()
        mock_resolve.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
