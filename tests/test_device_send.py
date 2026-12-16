import asyncio
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import device_send
import tool_payload_ids
from tool_result_handler import tool_result_handler


class _Sock:
    def __init__(self, device=None, fail=False):
        self.sent = []
        self.fail = fail
        self.state = SimpleNamespace(device_id=device)

    async def send_text(self, s):
        if self.fail:
            raise RuntimeError("Unexpected ASGI message 'websocket.send', after sending 'websocket.close'")
        self.sent.append(s)


class _Registry:
    def __init__(self, entries):
        self.entries = entries

    async def get_conversation_websockets(self, chat_id):
        return list(self.entries.get(chat_id, []))

    async def newest_device_websocket(self, chat_id, device_id):
        for _, ws in reversed(self.entries.get(chat_id, [])):
            if ws.state.device_id == device_id:
                return ws
        return None


MSG = {"type": "tool_execution", "tool": "agent_x", "request_id": "tool_1", "params": {},
       "client_chat_id": "chat-A"}
PAYLOAD = json.dumps(MSG)


def _registry(entries):
    return patch("redis_helpers.redis_managers", {"local_objects": _Registry(entries)})


class TestSendToolToDevice(unittest.IsolatedAsyncioTestCase):
    """Bug 1525: tools sent on the socket captured at turn start; after the phone reconnected
    mid-turn every later send in that turn failed. Resolve the socket at send time instead."""

    async def test_captured_socket_used_when_still_registered(self):
        captured, newer = _Sock(), _Sock()
        with _registry({"chat-A": [("s1", captured), ("s2", newer)]}):
            result = await device_send.send_tool_to_device(captured, MSG, "agent_x")
        self.assertIsNone(result)
        self.assertEqual(captured.sent, [PAYLOAD])
        self.assertEqual(newer.sent, [])

    async def test_newest_registered_used_when_captured_is_gone(self):
        captured, newer = _Sock(), _Sock()
        with _registry({"chat-A": [("s2", newer)]}):
            result = await device_send.send_tool_to_device(captured, MSG, "agent_x")
        self.assertIsNone(result)
        self.assertEqual(newer.sent, [PAYLOAD])
        self.assertEqual(captured.sent, [])

    async def test_falls_through_to_next_candidate_on_send_error(self):
        captured, newer = _Sock(fail=True), _Sock()
        with _registry({"chat-A": [("s1", captured), ("s2", newer)]}):
            result = await device_send.send_tool_to_device(captured, MSG, "agent_x")
        self.assertIsNone(result)
        self.assertEqual(newer.sent, [PAYLOAD])

    async def test_all_candidates_fail_returns_last_error(self):
        captured, newer = _Sock(fail=True), _Sock(fail=True)
        with _registry({"chat-A": [("s1", captured), ("s2", newer)]}):
            result = await device_send.send_tool_to_device(captured, MSG, "agent_x")
        self.assertIn("websocket.close", result)

    async def test_no_registry_uses_captured_socket(self):
        captured = _Sock()
        with patch("redis_helpers.redis_managers", None):
            result = await device_send.send_tool_to_device(captured, MSG, "agent_x")
        self.assertIsNone(result)
        self.assertEqual(captured.sent, [PAYLOAD])

    async def test_no_client_chat_id_uses_captured_socket(self):
        captured, newer = _Sock(), _Sock()
        msg = {k: v for k, v in MSG.items() if k != "client_chat_id"}
        with _registry({"chat-A": [("s2", newer)]}):
            result = await device_send.send_tool_to_device(captured, msg, "agent_x")
        self.assertIsNone(result)
        self.assertEqual(captured.sent, [json.dumps(msg)])
        self.assertEqual(newer.sent, [])


def ack_soon():
    asyncio.get_running_loop().call_later(0.02, device_send.note_ack, "tool_1")


class TestHeldUntilAcknowledged(unittest.IsolatedAsyncioTestCase):
    """Bug 2024: a command written while the phone was changing networks vanished. Commands to a
    known device are held until the phone acknowledges them, and re-sent when it reconnects."""

    def setUp(self):
        device_send._latest_connection.clear()

    async def asyncTearDown(self):
        tool_result_handler.pending_executions.pop("tool_1", None)
        tool_result_handler.execution_times.pop("tool_1", None)
        self.assertEqual(device_send._held, {})
        self.assertEqual(device_send._acks, {})

    def _start_send(self, websocket=None):
        return asyncio.create_task(
            device_send.send_tool_to_device(websocket or _Sock("phone"), MSG, "agent_x"))

    async def test_goes_to_newest_connection_of_asking_device_only(self):
        captured, newer, tablet = _Sock("phone"), _Sock("phone"), _Sock("tablet")
        with _registry({"chat-A": [("s2", newer), ("s3", tablet)]}):
            ack_soon()
            self.assertIsNone(await device_send.send_tool_to_device(captured, MSG, "agent_x"))
        self.assertEqual((captured.sent, newer.sent, tablet.sent), ([], [PAYLOAD], []))

    async def test_incident_2024_command_sent_between_connections_is_delivered(self):
        reconnected = _Sock("phone")
        with _registry({}):
            send = self._start_send()
            await asyncio.sleep(0.02)
            self.assertEqual(await device_send.resend_pending("chat-A", reconnected), 1)
            device_send.note_ack("tool_1")
            self.assertIsNone(await send)
        self.assertEqual(reconnected.sent, [PAYLOAD])

    async def test_command_swallowed_by_dead_connection_is_delivered_after_reconnect(self):
        dead, reconnected = _Sock("phone"), _Sock("phone")
        with _registry({"chat-A": [("s1", dead)]}):
            send = self._start_send(dead)
            await asyncio.sleep(0.02)
            self.assertEqual(dead.sent, [PAYLOAD])  # the write "succeeded"
            await device_send.resend_pending("chat-A", reconnected)
            device_send.note_ack("tool_1")
            self.assertIsNone(await send)
        self.assertEqual(reconnected.sent, [PAYLOAD])

    async def test_connection_bound_to_another_chat_still_gets_the_command(self):
        # The app reuses one connection for a second new chat; the server keeps it registered
        # under the first chat only.
        phone = _Sock("phone")
        with _registry({"chat-OTHER": [("s1", phone)]}):
            ack_soon()
            await device_send.send_tool_to_device(phone, MSG, "agent_x")
        self.assertEqual(phone.sent, [PAYLOAD])

    async def test_failed_send_waits_for_the_reconnect(self):
        broken = _Sock("phone", fail=True)
        with _registry({"chat-A": [("s1", broken)]}):
            send = self._start_send(broken)
            await asyncio.sleep(0.02)
            self.assertFalse(send.done())
            device_send.note_ack("tool_1")
            self.assertIsNone(await send)

    async def test_resend_skips_another_device_and_another_chat(self):
        with _registry({}):
            send = self._start_send()
            await asyncio.sleep(0.02)
            self.assertEqual(await device_send.resend_pending("chat-A", _Sock("tablet")), 0)
            self.assertEqual(await device_send.resend_pending("chat-B", _Sock("phone")), 0)
            device_send.note_ack("tool_1")
            await send

    async def test_resend_failure_does_not_raise(self):
        with _registry({}):
            send = self._start_send()
            await asyncio.sleep(0.02)
            self.assertEqual(await device_send.resend_pending("chat-A", _Sock("phone", fail=True)), 0)
            device_send.note_ack("tool_1")
            await send

    async def test_acknowledged_command_is_not_resent(self):
        with _registry({"chat-A": [("s1", _Sock("phone"))]}):
            ack_soon()
            await device_send.send_tool_to_device(_Sock("phone"), MSG, "agent_x")
            self.assertEqual(await device_send.resend_pending("chat-A", _Sock("phone")), 0)

    async def test_cancelled_turn_is_not_resent(self):
        with _registry({}):
            send = self._start_send()
            await asyncio.sleep(0.02)
            send.cancel()
            await asyncio.gather(send, return_exceptions=True)
            self.assertEqual(await device_send.resend_pending("chat-A", _Sock("phone")), 0)

    async def test_no_ack_becomes_outcome_unknown(self):
        with _registry({}), patch("device_send.ACK_WINDOW_SECONDS", 0.05):
            self.assertIsNone(await device_send.send_tool_to_device(_Sock("phone"), MSG, "agent_x"))
        result = await asyncio.wait_for(tool_result_handler.wait_for_tool_result("tool_1", timeout=25.0), 1.0)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["error"], device_send.UNCONFIRMED_TEXT)
        self.assertEqual(result["request_id"], "tool_1")
        self.assertIsNotNone(tool_result_handler.take_timed_out("tool_1"))

    async def test_result_that_arrives_before_the_ack_is_returned(self):
        phone = _Sock("phone")
        with _registry({"chat-A": [("s1", phone)]}):
            send = self._start_send(phone)
            await asyncio.sleep(0.02)
            tool_result_handler.handle_tool_result("tool_1", {"success": True})
            device_send.note_ack("tool_1")  # app.py notes an ack for results too
            self.assertIsNone(await send)
        self.assertEqual(await tool_result_handler.wait_for_tool_result("tool_1", timeout=1.0), {"success": True})

    async def test_ack_for_unknown_command_is_ignored(self):
        device_send.note_ack("tool_never_sent")

    async def test_unsendable_command_fails_at_once_after_moving_to_another_chat(self):
        # The old chat's connection is closed and the phone will not come back to it, so holding
        # the command only keeps the new chat's phone tools waiting.
        old, new = _Sock("phone", fail=True), _Sock("phone")
        with _registry({"chat-A": [("s1", old)], "chat-B": [("s2", new)]}):
            await device_send.resend_pending("chat-A", old)
            await device_send.resend_pending("chat-B", new)
            error = await asyncio.wait_for(device_send.send_tool_to_device(old, MSG, "agent_x"), 1.0)
        self.assertEqual(error, device_send.MOVED_TEXT)
        self.assertEqual(new.sent, [])

    async def test_held_unsendable_command_fails_when_the_phone_moves_to_another_chat(self):
        old = _Sock("phone", fail=True)
        with _registry({"chat-A": [("s1", old)]}):
            send = self._start_send(old)
            await asyncio.sleep(0.02)
            await device_send.resend_pending("chat-B", _Sock("phone"))
            self.assertEqual(await asyncio.wait_for(send, 1.0), device_send.MOVED_TEXT)

    async def test_command_that_may_have_arrived_is_still_held_after_moving(self):
        phone = _Sock("phone")
        with _registry({"chat-A": [("s1", phone)]}):
            send = self._start_send(phone)
            await asyncio.sleep(0.02)
            await device_send.resend_pending("chat-B", _Sock("phone"))
            await asyncio.sleep(0.02)
            self.assertFalse(send.done())
            device_send.note_ack("tool_1")
            self.assertIsNone(await send)

    async def test_dropped_connection_shared_by_two_chats_is_still_held(self):
        # One connection, first used for chat-OTHER, carries chat-A too. It dropped, and the phone
        # has not opened a newer one: it has not moved anywhere.
        shared = _Sock("phone", fail=True)
        await device_send.resend_pending("chat-OTHER", shared)
        with _registry({"chat-OTHER": [("s1", shared)]}):
            send = self._start_send(shared)
            await asyncio.sleep(0.02)
            self.assertFalse(send.done())
            device_send.note_ack("tool_1")
            self.assertIsNone(await send)

    async def test_another_device_moving_changes_nothing(self):
        broken = _Sock("phone", fail=True)
        with _registry({"chat-A": [("s1", broken)]}):
            send = self._start_send(broken)
            await asyncio.sleep(0.02)
            await device_send.resend_pending("chat-B", _Sock("tablet"))
            await asyncio.sleep(0.02)
            self.assertFalse(send.done())
            device_send.note_ack("tool_1")
            await send

    async def test_command_names_the_turn_it_belongs_to(self):
        # Lets the phone refuse a re-sent command of a turn the user cancelled while offline.
        phone = _Sock("phone")
        token = tool_payload_ids.current_turn_request_id.set("turn-1")
        try:
            with _registry({"chat-A": [("s1", phone)]}):
                ack_soon()
                await device_send.send_tool_to_device(phone, MSG, "agent_x")
        finally:
            tool_payload_ids.current_turn_request_id.reset(token)
        self.assertEqual(json.loads(phone.sent[0]), {**MSG, "turn_request_id": "turn-1"})


if __name__ == "__main__":
    unittest.main()
