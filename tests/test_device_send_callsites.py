import os
import sys
import unittest
from unittest.mock import patch, AsyncMock

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import maps_tools
import device_control_tools
import messaging_tools
import music_tools
import screen_agent_tools


ERROR_DICT = {"status": "error", "error": "Failed to send command to device: boom", "success": False}


class TestDeviceToolsSendThroughHelper(unittest.IsolatedAsyncioTestCase):
    """Each device tool module must send via device_send.send_tool_to_device (live-socket
    resolution, bug 1525) and keep the error dict the model has always seen."""

    async def test_maps_directions_sends_through_helper_and_keeps_error_text(self):
        with patch("maps_tools.send_tool_to_device", new=AsyncMock(return_value="boom")) as m:
            result = await maps_tools.agent_get_google_maps_directions(
                mode="driving", search="x", user_id="u", websocket=object(),
                tool_result_handler=None, conversation_id=1,
            )
        self.assertEqual(m.await_count, 1)
        self.assertEqual(m.await_args.args[1]["tool"], "agent_get_google_maps_directions")
        self.assertEqual(result, ERROR_DICT)

    async def test_device_control_sends_through_helper(self):
        with patch("device_control_tools.send_tool_to_device", new=AsyncMock(return_value=None)) as m:
            await device_control_tools._send_device_tool(
                "agent_set_volume", {"level": 3}, websocket=object(), conversation_id=1,
            )
        self.assertEqual(m.await_args.args[1]["tool"], "agent_set_volume")

    async def test_device_control_keeps_error_text(self):
        with patch("device_control_tools.send_tool_to_device", new=AsyncMock(return_value="boom")):
            result = await device_control_tools._send_device_tool(
                "agent_set_volume", {"level": 3}, websocket=object(), conversation_id=1,
            )
        self.assertEqual(result, ERROR_DICT)

    async def test_dismiss_draft_sends_through_helper_and_keeps_its_error_text(self):
        with patch("messaging_tools.send_tool_to_device", new=AsyncMock(return_value="boom")) as m:
            result = await messaging_tools.agent_dismiss_draft(
                user_id="u", websocket=object(), tool_result_handler=None, conversation_id=1,
            )
        self.assertEqual(m.await_args.args[1]["tool"], "agent_dismiss_draft")
        # This tool's error dict has always had its own wording and no status field.
        self.assertEqual(result, {"error": "Failed to send dismiss command to device: boom", "success": False})

    async def test_music_pause_sends_through_helper_and_keeps_error_text(self):
        with patch("music_tools.send_tool_to_device", new=AsyncMock(return_value="boom")) as m:
            result = await music_tools.agent_pause_youtube_music(
                user_id="u", websocket=object(), tool_result_handler=None, conversation_id=1,
            )
        self.assertEqual(m.await_args.args[1]["tool"], "agent_pause_youtube_music")
        self.assertEqual(result, ERROR_DICT)

    async def test_screen_agent_shared_helper_sends_through_helper_and_keeps_error_text(self):
        with patch("screen_agent_tools.send_tool_to_device", new=AsyncMock(return_value="boom")) as m:
            result = await screen_agent_tools._send_tool_and_wait(
                "agent_x", {}, "u", websocket=object(), tool_result_handler=None, conversation_id=1,
            )
        self.assertEqual(m.await_args.args[1]["tool"], "agent_x")
        self.assertEqual(result, ERROR_DICT)

    async def test_screen_agent_close_app_sends_through_helper(self):
        with patch("screen_agent_tools.send_tool_to_device", new=AsyncMock(return_value="boom")) as m:
            result = await screen_agent_tools.agent_close_app(
                user_id="u", websocket=object(), tool_result_handler=None, conversation_id=1,
            )
        self.assertEqual(m.await_args.args[1]["tool"], "agent_close_app")
        self.assertEqual(result, ERROR_DICT)


if __name__ == "__main__":
    unittest.main()
