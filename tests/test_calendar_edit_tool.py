import asyncio
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app
import device_control_tools
from app import TOOL_REGISTRY, tools

V = lambda args: app._validate_agent_calendar_event(args)

EDIT = {"action": "edit", "event_id": 1, "occurrence_start": "2026-12-14T09:00"}


class TestCalendarEditSender(unittest.TestCase):
    def _call(self, *args, **kwargs):
        with patch.object(device_control_tools, "_send_device_tool",
                          new=AsyncMock(return_value={"success": True})) as send:
            asyncio.run(device_control_tools.agent_edit_calendar_event(*args, **kwargs))
        return send

    def test_edit_sends_only_given_fields(self):
        send = self._call(42, "2026-12-14T09:00", "occurrence",
                          begin_time="2026-12-14T10:00:00", user_id="u1")
        self.assertEqual(send.call_args.args[0], "agent_edit_calendar_event")
        self.assertEqual(send.call_args.args[1], {
            "event_id": 42,
            "occurrence_start": "2026-12-14T09:00",
            "scope": "occurrence",
            "begin_time": "2026-12-14T10:00:00",
        })

    def test_attendees_are_sent_as_add_attendees(self):
        send = self._call(42, "2026-12-14T09:00", attendees="a@example.com",
                          remove_attendees="b@example.com", user_id="u1")
        params = send.call_args.args[1]
        self.assertEqual(params["add_attendees"], "a@example.com")
        self.assertEqual(params["remove_attendees"], "b@example.com")
        self.assertNotIn("attendees", params)

    def test_text_fields_are_forwarded(self):
        send = self._call(42, "2026-12-14T09:00", title="T", end_time="e",
                          description="d", location="l", user_id="u1")
        self.assertEqual(send.call_args.args[1], {
            "event_id": 42, "occurrence_start": "2026-12-14T09:00",
            "title": "T", "end_time": "e", "description": "d", "location": "l",
        })


class TestCalendarEditRouting(unittest.TestCase):
    def test_route_dispatches_edit(self):
        with patch.object(app, "agent_edit_calendar_event",
                          new=AsyncMock(return_value={"success": True})) as edit, \
             patch.object(app, "agent_save_calendar_event", new=AsyncMock()) as save:
            asyncio.run(app._route_agent_calendar_event(
                {"action": "edit", "event_id": 42, "occurrence_start": "s", "scope": "series",
                 "title": "X", "attendees": "a@example.com", "remove_attendees": "b@example.com"},
                "u1", {"websocket": "ws", "tool_result_handler": "trh", "conversation_id": "c1"},
            ))
        save.assert_not_awaited()
        edit.assert_awaited_once()
        self.assertEqual(edit.call_args.args, (
            42, "s", "series", "X", None, None, None, None,
            "a@example.com", "b@example.com", "u1", "ws", "trh", "c1",
        ))

    def test_route_still_dispatches_save(self):
        with patch.object(app, "agent_edit_calendar_event", new=AsyncMock()) as edit, \
             patch.object(app, "agent_save_calendar_event",
                          new=AsyncMock(return_value={"success": True})) as save:
            asyncio.run(app._route_agent_calendar_event(
                {"action": "save", "title": "T", "begin_time": "t"}, "u1", {}))
        edit.assert_not_awaited()
        save.assert_awaited_once()

    def test_registry_uses_the_validator(self):
        self.assertIs(TOOL_REGISTRY["agent_calendar_event"]["validation"],
                      app._validate_agent_calendar_event)


class TestCalendarEventValidation(unittest.TestCase):
    def test_action_is_required(self):
        self.assertEqual(V({"title": "T", "begin_time": "t"}), {"error": "action is required."})

    def test_draft_and_save_validation_unchanged(self):
        self.assertEqual(V({"action": "save", "begin_time": "t"}), {"error": "title is required."})
        self.assertEqual(V({"action": "draft", "title": "T"}), {"error": "begin_time is required."})
        self.assertIsNone(V({"action": "draft", "title": "T", "begin_time": "t"}))
        self.assertIsNone(V({"action": "save", "title": "T", "begin_time": "t"}))

    def test_edit_requires_event_id_and_occurrence_start(self):
        self.assertEqual(
            V({"action": "edit", "occurrence_start": "s", "title": "X"}),
            {"error": "event_id is required for edit. Call agent_get_calendar_events first."})
        self.assertEqual(
            V({"action": "edit", "event_id": 1, "title": "X"}),
            {"error": "occurrence_start is required for edit."})

    def test_edit_requires_a_change(self):
        self.assertEqual(V(dict(EDIT)), {"error": "edit needs at least one field to change."})
        self.assertEqual(V({**EDIT, "scope": "series"}),
                         {"error": "edit needs at least one field to change."})

    def test_edit_rejects_an_empty_title(self):
        # A defaulted empty title must not blank the event's name.
        self.assertEqual(V({**EDIT, "title": "", "location": "Room 4"}),
                         {"error": "title cannot be empty."})
        self.assertEqual(V({**EDIT, "title": "   ", "location": "Room 4"}),
                         {"error": "title cannot be empty."})

    def test_edit_accepts_each_changeable_field(self):
        for field in ("title", "begin_time", "end_time", "description", "location",
                      "attendees", "remove_attendees"):
            self.assertIsNone(V({**EDIT, field: "x"}), field)

    def test_edit_rejects_bad_scope(self):
        self.assertEqual(V({**EDIT, "title": "X", "scope": "all"}),
                         {"error": "scope must be 'occurrence' or 'series'."})
        self.assertIsNone(V({**EDIT, "title": "X", "scope": "occurrence"}))
        self.assertIsNone(V({**EDIT, "title": "X", "scope": "series"}))

    def test_edit_rejects_create_only_fields(self):
        self.assertEqual(V({**EDIT, "title": "X", "timezone": "UTC"}),
                         {"error": "timezone cannot be changed by edit."})
        self.assertEqual(V({**EDIT, "title": "X", "all_day": True}),
                         {"error": "all_day cannot be changed by edit."})
        self.assertEqual(V({**EDIT, "title": "X", "recurrence": "FREQ=DAILY"}),
                         {"error": "recurrence cannot be changed by edit."})
        # A defaulted false or empty value is not an attempt to change anything.
        self.assertIsNone(V({**EDIT, "title": "X", "all_day": False, "timezone": ""}))


class TestCalendarEventSchema(unittest.TestCase):
    def setUp(self):
        self.schema = next(t for t in tools if t.get("name") == "agent_calendar_event")

    def test_schema_offers_edit_and_stays_small(self):
        props = self.schema["input_schema"]["properties"]
        self.assertEqual(props["action"]["enum"], ["draft", "save", "edit"])
        self.assertEqual(self.schema["input_schema"]["required"], ["action"])
        for p in ("event_id", "occurrence_start", "scope", "remove_attendees"):
            self.assertIn(p, props)
        self.assertEqual(props["scope"]["enum"], ["occurrence", "series"])
        # Every tool definition is sent on every request; edit must stay cheap.
        # As sent by app.py this definition was 2854 characters before edit existed.
        self.assertLessEqual(len(json.dumps(self.schema)), 3950)

    def test_no_new_model_facing_tool(self):
        self.assertFalse(any(t.get("name") == "agent_edit_calendar_event" for t in tools))


if __name__ == "__main__":
    unittest.main()
