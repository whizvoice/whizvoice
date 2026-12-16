"""A successful draft result carries a reminder to redraft when the user asks for changes.

The system prompt already says to act rather than ask, but on "make it more polite" the model
still proposed new wording in chat instead of calling the draft tool (SmsDraftMessageTest,
2026-11-27 and 2026-11-28). The draft result is the last thing it reads before that request.
"""
import os
import sys
import unittest

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from messaging_tools import REDRAFT_REMINDER, add_redraft_reminder


class TestAddRedraftReminder(unittest.TestCase):

    def test_successful_draft_gets_the_reminder(self):
        for tool in ("agent_draft_message", "agent_sms_draft_message", "agent_whatsapp_draft_message"):
            result = add_redraft_reminder(tool, {"success": True, "overlay_shown": True})
            self.assertEqual(result["reminder"], REDRAFT_REMINDER)
            self.assertTrue(result["overlay_shown"])

    def test_failed_draft_is_left_alone(self):
        result = add_redraft_reminder("agent_draft_message", {"success": False, "error": "no input"})
        self.assertNotIn("reminder", result)

    def test_other_tools_are_left_alone(self):
        result = add_redraft_reminder("agent_send_message", {"success": True})
        self.assertNotIn("reminder", result)

    def test_non_dict_results_pass_through(self):
        self.assertEqual(add_redraft_reminder("agent_draft_message", "Result pending..."), "Result pending...")
        self.assertIsNone(add_redraft_reminder("agent_draft_message", None))

    def test_reminder_says_to_redraft_and_not_propose_in_chat(self):
        text = REDRAFT_REMINDER.lower()
        self.assertIn("draft tool again", text)
        self.assertIn("do not propose changes in chat", text)


class TestExecutorWiring(unittest.TestCase):
    """app.py is read as text: importing it starts Stripe and Redis clients."""

    def test_observed_executor_adds_the_reminder(self):
        app_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")).read()
        body = app_src.split("async def _execute_tool_observed", 1)[1].split("\nasync def ", 1)[0]
        self.assertIn("add_redraft_reminder(tool_name, result)", body)


if __name__ == "__main__":
    unittest.main()
