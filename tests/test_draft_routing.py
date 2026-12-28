import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app


class TestDraftRouting(unittest.IsolatedAsyncioTestCase):
    """agent_draft_message: 'whatsapp' and 'sms' keep their own flows; any other app name is
    forwarded to the phone, which opens that app and drafts in the chat it shows."""

    def setUp(self):
        self.send = AsyncMock(return_value={"success": True})
        self.whatsapp = AsyncMock(return_value={"success": True})
        self.sms = AsyncMock(return_value={"success": True})
        patches = [
            patch.object(app, "_send_tool_and_wait", new=self.send),
            patch.object(app, "agent_whatsapp_draft_message", new=self.whatsapp),
            patch.object(app, "agent_sms_draft_message", new=self.sms),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    async def test_other_app_name_is_forwarded_to_the_phone(self):
        await app._route_agent_draft_message({"app": "Signal", "message": "hi"}, "u", {})
        self.assertEqual(self.send.call_args.args[:2],
                         ("agent_draft_message", {"message": "hi", "app": "Signal"}))
        self.whatsapp.assert_not_called()
        self.sms.assert_not_called()

    async def test_app_name_is_stripped_before_forwarding(self):
        await app._route_agent_draft_message({"app": "  Telegram ", "message": "hi"}, "u", {})
        self.assertEqual(self.send.call_args.args[1], {"message": "hi", "app": "Telegram"})

    async def test_no_app_sends_no_app_key(self):
        await app._route_agent_draft_message({"message": "hi", "previous_text": "hey"}, "u", {})
        self.assertEqual(self.send.call_args.args[1], {"message": "hi", "previous_text": "hey"})

    async def test_blank_app_sends_no_app_key(self):
        await app._route_agent_draft_message({"app": "  ", "message": "hi"}, "u", {})
        self.assertEqual(self.send.call_args.args[1], {"message": "hi"})

    async def test_whatsapp_in_any_case_uses_the_whatsapp_flow(self):
        await app._route_agent_draft_message(
            {"app": "WhatsApp", "message": "hi", "contact_name": "Al"}, "u", {})
        self.whatsapp.assert_awaited_once()
        self.send.assert_not_called()

    async def test_sms_with_spaces_uses_the_sms_flow(self):
        await app._route_agent_draft_message(
            {"app": " SMS ", "message": "hi", "contact_name": "Al"}, "u", {})
        self.sms.assert_awaited_once()
        self.send.assert_not_called()

    async def test_other_names_for_the_sms_app_use_the_sms_flow(self):
        # contact_name is only honoured by the SMS flow; the generic flow would open Messages
        # and draft in whichever conversation it happens to show.
        for name in ("messages", "Google Messages", "text"):
            self.sms.reset_mock()
            await app._route_agent_draft_message(
                {"app": name, "message": "hi", "contact_name": "Mom"}, "u", {})
            self.sms.assert_awaited_once()
        self.send.assert_not_called()

    async def test_whats_app_with_a_space_uses_the_whatsapp_flow(self):
        await app._route_agent_draft_message(
            {"app": "Whats App", "message": "hi", "contact_name": "Al"}, "u", {})
        self.whatsapp.assert_awaited_once()
        self.send.assert_not_called()


class TestSendRouting(unittest.IsolatedAsyncioTestCase):
    """agent_send_message: the phone's draft record decides where a generic send goes, so no app
    is forwarded; 'whatsapp' and 'sms' keep their own flows whatever the case."""

    def setUp(self):
        self.send = AsyncMock(return_value={"success": True})
        self.whatsapp = AsyncMock(return_value={"success": True})
        self.sms = AsyncMock(return_value={"success": True})
        patches = [
            patch.object(app, "_send_tool_and_wait", new=self.send),
            patch.object(app, "agent_whatsapp_send_message", new=self.whatsapp),
            patch.object(app, "agent_sms_send_message", new=self.sms),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    async def test_generic_send_forwards_no_params(self):
        await app._route_agent_send_message({"message": "hi"}, "u", {})
        self.assertEqual(self.send.call_args.args[:2], ("agent_send_message", {}))

    async def test_whatsapp_in_any_case_uses_the_whatsapp_flow(self):
        await app._route_agent_send_message({"app": "WhatsApp", "message": "hi"}, "u", {})
        self.whatsapp.assert_awaited_once()
        self.send.assert_not_called()


class TestDraftToolSchema(unittest.TestCase):
    def _tool(self, name):
        return next(t for t in app.tools if t.get("name") == name)

    def test_draft_app_accepts_any_app_name(self):
        app_param = self._tool("agent_draft_message")["input_schema"]["properties"]["app"]
        self.assertNotIn("enum", app_param)

    def test_draft_description_tells_the_model_to_navigate_first(self):
        description = self._tool("agent_draft_message")["description"]
        self.assertIn("navigate to the right chat yourself", description)
        self.assertIn("drafted_in_app", description)

    def test_send_description_says_it_goes_to_the_drafted_app(self):
        self.assertIn("drafted_in_app", self._tool("agent_send_message")["description"])


if __name__ == "__main__":
    unittest.main()
