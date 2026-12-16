"""A phone that reconnects to a chat replaces its own older connection there (bug 2024).

The old connection of a phone that changed networks can stay open on the server for many
seconds, and anything written to it is silently lost.
"""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app
from redis_managers import LocalObjectManager, device_of


def _ws(device_id):
    return SimpleNamespace(state=SimpleNamespace(device_id=device_id), close=AsyncMock())


class TestDeviceConnections(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.local = LocalObjectManager()

    async def test_same_chat_same_device_replaces_old(self):
        old, new = _ws("phone"), _ws("phone")
        await self.local.register_conversation_websocket("s1", "chat-A", old)
        self.assertEqual(await self.local.register_conversation_websocket("s2", "chat-A", new), [old])
        self.assertIs(await self.local.newest_device_websocket("chat-A", "phone"), new)
        self.assertEqual([ws for _, ws in await self.local.get_conversation_websockets("chat-A")], [new])
        self.assertIsNone(await self.local.get_session_websocket("s1"))
        self.assertFalse(await self.local.session_is_registered("s1", "chat-A"))

    async def test_other_device_on_same_chat_is_kept(self):
        a, b = _ws("phone"), _ws("tablet")
        await self.local.register_conversation_websocket("s1", "chat-A", a)
        self.assertEqual(await self.local.register_conversation_websocket("s2", "chat-A", b), [])
        self.assertIs(await self.local.newest_device_websocket("chat-A", "phone"), a)

    async def test_same_device_on_other_chat_is_kept(self):
        a, b = _ws("phone"), _ws("phone")
        await self.local.register_conversation_websocket("s1", "chat-A", a)
        self.assertEqual(await self.local.register_conversation_websocket("s2", "chat-B", b), [])
        self.assertIs(await self.local.newest_device_websocket("chat-A", "phone"), a)

    async def test_unknown_device_never_replaces(self):
        a, b = _ws(None), _ws(None)
        await self.local.register_conversation_websocket("s1", "chat-A", a)
        self.assertEqual(await self.local.register_conversation_websocket("s2", "chat-A", b), [])

    async def test_registering_the_same_socket_again_replaces_nothing(self):
        ws = _ws("phone")
        await self.local.register_conversation_websocket("s1", "chat-A", ws)
        self.assertEqual(await self.local.register_conversation_websocket("s1", "chat-A", ws), [])
        self.assertIs(await self.local.newest_device_websocket("chat-A", "phone"), ws)

    async def test_no_connection_for_device(self):
        self.assertIsNone(await self.local.newest_device_websocket("chat-A", "phone"))

    async def test_device_of_object_without_state(self):
        self.assertIsNone(device_of(object()))
        self.assertEqual(device_of(_ws("phone")), "phone")

    async def test_replaced_socket_is_closed_with_4001(self):
        old, new = _ws("phone"), _ws("phone")
        with patch("app.redis_managers", {"local_objects": self.local}):
            await app.register_websocket_for_conversation("s1", "chat-A", old)
            await app.register_websocket_for_conversation("s2", "chat-A", new)
            await asyncio.sleep(0.01)
        old.close.assert_awaited_once_with(code=4001, reason="Replaced by a newer connection")
        new.close.assert_not_awaited()

    async def test_new_connection_does_not_wait_for_a_dead_one_to_close(self):
        old, new = _ws("phone"), _ws("phone")
        never = asyncio.Event()

        async def hang(**_):
            await never.wait()
        old.close = AsyncMock(side_effect=hang)
        with patch("app.redis_managers", {"local_objects": self.local}):
            await app.register_websocket_for_conversation("s1", "chat-A", old)
            await asyncio.wait_for(app.register_websocket_for_conversation("s2", "chat-A", new), timeout=0.5)
        never.set()


if __name__ == "__main__":
    unittest.main()
