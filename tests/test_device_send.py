import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import device_send


class _Sock:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send_text(self, s):
        if self.fail:
            raise RuntimeError("Unexpected ASGI message 'websocket.send', after sending 'websocket.close'")
        self.sent.append(s)


class _Registry:
    def __init__(self, entries):
        self.entries = entries

    async def get_conversation_websockets(self, chat_id):
        return list(self.entries.get(chat_id, []))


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


if __name__ == "__main__":
    unittest.main()
