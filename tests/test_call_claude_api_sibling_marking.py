import unittest
import sys
import os
from unittest.mock import patch, MagicMock, AsyncMock

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app


def _text_blocks(sent_messages):
    """All user-role text strings in the outgoing list, whether bare strings or text blocks."""
    out = []
    for msg in sent_messages:
        if msg["role"] != "user":
            continue
        content = msg["content"]
        if isinstance(content, str):
            out.append(content)
        else:
            out.extend(b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text")
    return out


def _tool_result_contents(sent_messages):
    out = []
    for msg in sent_messages:
        if msg["role"] != "user" or isinstance(msg["content"], str):
            continue
        out.extend(b["content"] for b in msg["content"]
                   if isinstance(b, dict) and b.get("type") == "tool_result")
    return out


class TestCallClaudeApiSiblingMarking(unittest.IsolatedAsyncioTestCase):
    """Bug 1533: a request continuing after its tool result re-reads the shared per-conversation
    context and finds a sibling request's user message in it. Without a marker the model answers
    the sibling's question itself (and drops its own task), so the user gets the sibling's
    answer twice and no confirmation of the first request.

    Rule: on a continuation call (request_id given), a user message written by a sibling request
    that is still in flight is wrapped so the model knows another response owns it. Finished
    siblings are plain history (their answer is already in the list) and are left alone.
    """

    WEIGHT_TEXT = "You log 142.2 pounds"
    COLOR_TEXT = "What color should I wear today"

    def setUp(self):
        self.user_id = "106733543872425807168"
        self.real_id = 24414
        self.session_id = f"ws_{self.user_id}_conv_{self.real_id}"
        self.raw_context = [
            {"role": "user", "content": self.WEIGHT_TEXT, "_request_id": "A", "_timestamp": "t1"},
            {"role": "assistant", "_request_id": "A", "_timestamp": "t2",
             "content": [{"type": "tool_use", "id": "tu_weight", "name": "agent_log_health_data",
                          "input": {"value": 64.5, "data_type": "weight"}}]},
            {"role": "user", "_request_id": "A", "_timestamp": "t3",
             "content": [{"type": "tool_result", "tool_use_id": "tu_weight",
                          "content": '{"status": "success"}'}]},
            {"role": "user", "content": self.COLOR_TEXT, "_request_id": "B", "_timestamp": "t4"},
            {"role": "assistant", "_request_id": "B", "_timestamp": "t5",
             "content": [{"type": "tool_use", "id": "tu_color", "name": "pick_random_color", "input": {}}]},
            {"role": "user", "_request_id": "B", "_timestamp": "t6",
             "content": [{"type": "tool_result", "tool_use_id": "tu_color", "content": "Result pending..."}]},
        ]

    async def _call(self, mock_client, request_id):
        kwargs = dict(
            stream=False,
            conversation_id=self.real_id,
            with_tools=False,
            user_id=self.user_id,
        )
        if request_id is not None:
            kwargs["request_id"] = request_id
        await app.call_claude_api(mock_client, self.session_id, **kwargs)
        return mock_client.messages.create.call_args.kwargs["messages"]

    @patch("app.get_current_datetime", return_value="2026-08-23 09:15:33")
    @patch("app.get_active_requests", new_callable=AsyncMock)
    @patch("app.get_chat_messages", new_callable=AsyncMock)
    async def test_in_flight_sibling_user_message_is_wrapped(self, mock_raw, mock_active, mock_dt):
        mock_raw.return_value = self.raw_context
        mock_active.return_value = {"A", "B"}

        sent = await self._call(MagicMock(), request_id="A")

        texts = _text_blocks(sent)
        self.assertIn(app.wrap_in_flight_sibling_text(self.COLOR_TEXT), texts)
        self.assertNotIn(self.COLOR_TEXT, texts)
        # Own rows and the sibling's tool rows are untouched.
        self.assertIn(self.WEIGHT_TEXT, texts)
        self.assertIn("Result pending...", _tool_result_contents(sent))
        # Internal metadata never reaches the API.
        for msg in sent:
            self.assertNotIn("_request_id", msg)
            self.assertNotIn("_timestamp", msg)

    @patch("app.get_current_datetime", return_value="2026-08-23 09:15:33")
    @patch("app.get_active_requests", new_callable=AsyncMock)
    @patch("app.get_chat_messages", new_callable=AsyncMock)
    async def test_finished_sibling_is_plain_history(self, mock_raw, mock_active, mock_dt):
        mock_raw.return_value = self.raw_context
        mock_active.return_value = {"A"}  # B has completed

        sent = await self._call(MagicMock(), request_id="A")

        texts = _text_blocks(sent)
        self.assertIn(self.COLOR_TEXT, texts)
        self.assertNotIn(app.wrap_in_flight_sibling_text(self.COLOR_TEXT), texts)

    @patch("app.get_current_datetime", return_value="2026-08-23 09:15:33")
    @patch("app.get_active_requests", new_callable=AsyncMock)
    @patch("app.get_chat_messages", new_callable=AsyncMock)
    @patch("app.get_chat_messages_for_claude", new_callable=AsyncMock)
    async def test_first_call_without_request_id_is_unchanged(
        self, mock_stripped, mock_raw, mock_active, mock_dt,
    ):
        mock_stripped.return_value = [
            {"role": "user", "content": self.WEIGHT_TEXT},
        ]

        sent = await self._call(MagicMock(), request_id=None)

        self.assertEqual(_text_blocks(sent), [self.WEIGHT_TEXT])
        mock_raw.assert_not_awaited()
        mock_active.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
