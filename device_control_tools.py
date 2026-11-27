"""
Device Control Tools - Direct Android intents and system APIs for common device actions.

These tools use direct Android intents/APIs (alarms, calendar, flashlight, phone, volume)
rather than UI automation via the accessibility service. They are faster and more reliable.
"""

import logging
import json
import uuid
from typing import Optional

from tool_payload_ids import tool_payload_chat_ids
from device_send import send_tool_to_device

logger = logging.getLogger(__name__)


async def _send_device_tool(tool_name: str, params: dict, user_id: str = None,
                            websocket=None, tool_result_handler=None,
                            conversation_id: str = None, timeout: float = 5.0) -> dict:
    """
    Generic helper: send a tool_execution message to the Android device via WebSocket
    and wait for the result.
    """
    tool_request_id = f"tool_{uuid.uuid4().hex[:8]}"

    logger.info(f"Device control tool '{tool_name}' (user: {user_id}, request: {tool_request_id})")

    if not websocket:
        logger.error(f"No WebSocket connection available for {tool_name}")
        return {"error": "No connection to device available", "success": False}

    tool_execution_message = {
        "type": "tool_execution",
        "tool": tool_name,
        "request_id": tool_request_id,
        "params": params,
        "conversation_id": conversation_id,
        **tool_payload_chat_ids(conversation_id),
    }

    send_error = await send_tool_to_device(websocket, tool_execution_message, tool_name)
    if send_error:
        logger.error(f"Failed to send WebSocket message for {tool_name}: {send_error}")
        return {"status": "error", "error": f"Failed to send command to device: {send_error}", "success": False}
    logger.info(f"Successfully sent {tool_name} command")

    if tool_result_handler:
        try:
            result = await tool_result_handler.wait_for_tool_result(
                request_id=tool_request_id, timeout=timeout
            )
            logger.info(f"Device control result for {tool_request_id}: {result}")
            return result
        except Exception as e:
            logger.error(f"Error waiting for {tool_name} result: {e}")
            return {"status": "error", "error": f"Error waiting for device response: {e}", "success": False}
    else:
        return {"status": "sent", "message": f"Command sent to device", "request_id": tool_request_id}


# ========== Alarm / Timer tools ==========

async def agent_set_alarm(hour: int, minute: int, label: str = None,
                          user_id: str = None, websocket=None,
                          tool_result_handler=None, conversation_id: str = None) -> dict:
    """Set an alarm on the user's device."""
    params = {"hour": hour, "minute": minute}
    if label:
        params["label"] = label
    return await _send_device_tool(
        "agent_set_alarm", params, user_id, websocket, tool_result_handler, conversation_id
    )


async def agent_set_timer(seconds: int, label: str = None,
                          user_id: str = None, websocket=None,
                          tool_result_handler=None, conversation_id: str = None) -> dict:
    """Set a countdown timer on the user's device."""
    params = {"seconds": seconds}
    if label:
        params["label"] = label
    return await _send_device_tool(
        "agent_set_timer", params, user_id, websocket, tool_result_handler, conversation_id
    )


async def agent_dismiss_alarm(user_id: str = None, websocket=None,
                              tool_result_handler=None, conversation_id: str = None) -> dict:
    """Dismiss the currently ringing alarm."""
    return await _send_device_tool(
        "agent_dismiss_alarm", {}, user_id, websocket, tool_result_handler, conversation_id
    )


async def agent_dismiss_timer(user_id: str = None, websocket=None,
                              tool_result_handler=None, conversation_id: str = None) -> dict:
    """Dismiss the currently ringing timer."""
    return await _send_device_tool(
        "agent_dismiss_timer", {}, user_id, websocket, tool_result_handler, conversation_id
    )


async def agent_dismiss_amdroid_alarm(user_id: str = None, websocket=None,
                                       tool_result_handler=None, conversation_id: str = None) -> dict:
    """Dismiss a currently ringing AMdroid alarm."""
    return await _send_device_tool(
        "agent_dismiss_amdroid_alarm", {}, user_id, websocket, tool_result_handler, conversation_id,
        timeout=15.0
    )


async def agent_stop_ringing(user_id: str = None, websocket=None,
                              tool_result_handler=None, conversation_id: str = None) -> dict:
    """Stop any currently ringing alarm or timer by trying all dismiss methods."""
    return await _send_device_tool(
        "agent_stop_ringing", {}, user_id, websocket, tool_result_handler, conversation_id,
        timeout=20.0
    )


RAGE_SHAKE_MODES = ("snooze", "off", "on")


async def agent_snooze_rage_shake(mode: str = "snooze", user_id: str = None, websocket=None,
                                  tool_result_handler=None, conversation_id: str = None) -> dict:
    """Snooze (10 min), permanently disable, or re-enable the shake-to-report-a-bug feature."""
    return await _send_device_tool(
        "agent_snooze_rage_shake", {"mode": mode or "snooze"}, user_id, websocket,
        tool_result_handler, conversation_id, timeout=10.0
    )


async def agent_submit_bug_report(message: str, user_id: str = None, websocket=None,
                                  tool_result_handler=None, conversation_id: str = None) -> dict:
    """Submit a bug report on behalf of the user with a description of the problem."""
    return await _send_device_tool(
        "agent_submit_bug_report", {"message": message},
        user_id, websocket, tool_result_handler, conversation_id,
        timeout=30.0
    )


async def agent_get_next_alarm(user_id: str = None, websocket=None,
                               tool_result_handler=None, conversation_id: str = None) -> dict:
    """Get the time of the next scheduled alarm."""
    return await _send_device_tool(
        "agent_get_next_alarm", {}, user_id, websocket, tool_result_handler, conversation_id
    )


async def agent_delete_alarm(hour: int, minute: int, label: str = None,
                             user_id: str = None, websocket=None,
                             tool_result_handler=None, conversation_id: str = None) -> dict:
    """Delete a scheduled alarm by finding it in the Clock app's alarm list."""
    params = {"hour": hour, "minute": minute}
    if label:
        params["label"] = label
    return await _send_device_tool(
        "agent_delete_alarm", params, user_id, websocket, tool_result_handler, conversation_id,
        timeout=30.0
    )


# ========== Flashlight ==========

async def agent_toggle_flashlight(turn_on: bool, user_id: str = None, websocket=None,
                                  tool_result_handler=None, conversation_id: str = None) -> dict:
    """Toggle the device flashlight on or off."""
    return await _send_device_tool(
        "agent_toggle_flashlight", {"turn_on": turn_on},
        user_id, websocket, tool_result_handler, conversation_id
    )


# ========== Calendar ==========

async def agent_draft_calendar_event(title: str, begin_time: str, end_time: str = None,
                                     description: str = None, location: str = None,
                                     all_day: bool = False, attendees: str = None,
                                     recurrence: str = None, availability: str = None,
                                     access_level: str = None, timezone: str = None,
                                     user_id: str = None, websocket=None,
                                     tool_result_handler=None, conversation_id: str = None) -> dict:
    """Draft a calendar event (opens calendar app pre-filled)."""
    params = {"title": title, "begin_time": begin_time, "all_day": all_day}
    if end_time:
        params["end_time"] = end_time
    if description:
        params["description"] = description
    if location:
        params["location"] = location
    if attendees:
        params["attendees"] = attendees
    if recurrence:
        params["recurrence"] = recurrence
    if availability:
        params["availability"] = availability
    if access_level:
        params["access_level"] = access_level
    if timezone:
        params["timezone"] = timezone
    return await _send_device_tool(
        "agent_draft_calendar_event", params, user_id, websocket, tool_result_handler, conversation_id
    )


async def agent_save_calendar_event(title: str, begin_time: str, end_time: str = None,
                                     description: str = None, location: str = None,
                                     all_day: bool = False, attendees: str = None,
                                     recurrence: str = None, availability: str = None,
                                     access_level: str = None, timezone: str = None,
                                     user_id: str = None, websocket=None,
                                     tool_result_handler=None, conversation_id: str = None) -> dict:
    """Save a calendar event via ContentProvider insert and dismiss the draft UI."""
    params = {"title": title, "begin_time": begin_time, "all_day": all_day}
    if end_time:
        params["end_time"] = end_time
    if description:
        params["description"] = description
    if location:
        params["location"] = location
    if attendees:
        params["attendees"] = attendees
    if recurrence:
        params["recurrence"] = recurrence
    if availability:
        params["availability"] = availability
    if access_level:
        params["access_level"] = access_level
    if timezone:
        params["timezone"] = timezone
    return await _send_device_tool(
        "agent_save_calendar_event", params, user_id, websocket, tool_result_handler, conversation_id,
        timeout=30.0
    )


# ========== Phone ==========

async def agent_dial_phone_number(phone_number: str, user_id: str = None, websocket=None,
                                  tool_result_handler=None, conversation_id: str = None) -> dict:
    """Open the phone dialer with a number pre-filled (user must tap call)."""
    return await _send_device_tool(
        "agent_dial_phone_number", {"phone_number": phone_number},
        user_id, websocket, tool_result_handler, conversation_id
    )


async def agent_press_call_button(expected_number: str = None, user_id: str = None,
                                  websocket=None, tool_result_handler=None,
                                  conversation_id: str = None) -> dict:
    """Press the call button in the dialer via accessibility service."""
    params = {}
    if expected_number:
        params["expected_number"] = expected_number
    return await _send_device_tool(
        "agent_press_call_button", params,
        user_id, websocket, tool_result_handler, conversation_id
    )


# ========== Volume ==========

async def agent_set_volume(volume_level: int, stream: str = "music",
                           user_id: str = None, websocket=None,
                           tool_result_handler=None, conversation_id: str = None) -> dict:
    """Set the device volume for a given stream."""
    return await _send_device_tool(
        "agent_set_volume", {"volume_level": volume_level, "stream": stream},
        user_id, websocket, tool_result_handler, conversation_id
    )


# ========== Contacts Lookup ==========

async def agent_lookup_phone_contacts(name: str, user_id: str = None, websocket=None,
                                       tool_result_handler=None, conversation_id: str = None) -> dict:
    """Search the device's native phone contacts by name."""
    return await _send_device_tool(
        "agent_lookup_phone_contacts", {"name": name},
        user_id, websocket, tool_result_handler, conversation_id
    )


async def agent_request_google_contacts_consent(user_id: str = None, websocket=None,
                                                 tool_result_handler=None, conversation_id: str = None) -> dict:
    """Ask the device to run the Google Contacts consent flow.

    The device shows Google's incremental consent UI and returns a one-time server
    auth code. Returns {server_auth_code: ...} on grant, {declined: true} on cancel,
    or {timed_out: true} if the user never responded. The longer initial timeout
    covers the round-trip until the device sends 'waiting_for_google_contacts_consent'
    (which then extends the server-side deadline while the user consents).
    """
    return await _send_device_tool(
        "agent_request_google_contacts_consent", {},
        user_id, websocket, tool_result_handler, conversation_id,
        timeout=15.0
    )


# ========== Tool definitions for Claude ==========

device_control_tools = [
    {
        "type": "custom",
        "name": "agent_set_alarm",
        "description": "Set an alarm on the user's Android device. Use this when the user asks to set an alarm, wake-up alarm, etc. Use the current date and time (already provided in your context, or via get_current_datetime) to calculate the time the alarm needs to be set for. AM/PM DISAMBIGUATION: if the user gives a time without AM or PM (e.g. '5 30', 'five thirty'), choose whichever interpretation comes soonest in the future relative to the current time (at 3 PM, '5 30' means 5:30 PM; at 11 PM, '6 30' means 6:30 AM). Exceptions: a leading zero or 24-hour phrasing ('05:30', 'oh five thirty', 'seventeen thirty') is already 24-hour time, so use it literally; and wake-up context ('wake me up at 5 30') means the morning. State the resolved AM/PM after setting the alarm so the user can correct it. If the user asks you to set an alarm for a relative time less than three minutes from now, use agent_set_timer instead so that it's more accurate.",
        "input_schema": {
            "type": "object",
            "properties": {
                "hour": {
                    "type": "integer",
                    "description": "The hour of the alarm in 24-hour format (0-23). For example, 7 for 7:00 AM, 14 for 2:00 PM."
                },
                "minute": {
                    "type": "integer",
                    "description": "The minute of the alarm (0-59)."
                },
                "label": {
                    "type": "string",
                    "description": "Optional label/name for the alarm (e.g., 'Wake up', 'Meeting')."
                }
            },
            "required": ["hour", "minute"]
        }
    },
    {
        "type": "custom",
        "name": "agent_set_timer",
        "description": "Set a countdown timer on the user's Android device. The timer starts immediately without opening the Clock app. Use this when the user asks to set a timer, countdown, etc.",
        "input_schema": {
            "type": "object",
            "properties": {
                "seconds": {
                    "type": "integer",
                    "description": "The total duration of the timer in seconds. For example, 300 for 5 minutes, 3600 for 1 hour."
                },
                "label": {
                    "type": "string",
                    "description": "Optional label/name for the timer (e.g., 'Cooking', 'Break')."
                }
            },
            "required": ["seconds"]
        }
    },
    {
        "type": "custom",
        "name": "agent_stop_ringing",
        "description": "Stop any currently ringing alarm or timer. Automatically tries all dismiss methods (standard alarm, timer, and AMdroid). Use this whenever the user asks to stop, dismiss, turn off, or cancel a ringing alarm or timer, regardless of the source.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "type": "custom",
        "name": "agent_snooze_rage_shake",
        "description": "Control the shake-to-report-a-bug feature (shaking the phone opens a bug report dialog). mode 'snooze' pauses it for 10 minutes; use for vague requests like 'stop the shake thing' or 'not now'. mode 'off' turns it off until the user turns it back on; use only when the user says forever, permanently, for good, or never again. mode 'on' turns it back on (also cancels a snooze); use when the user wants shake-to-report enabled again.",
        "input_schema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["snooze", "off", "on"],
                    "description": "snooze = pause for 10 minutes (default); off = disable until re-enabled; on = re-enable."
                }
            },
            "required": []
        }
    },
    {
        "type": "custom",
        "name": "agent_submit_bug_report",
        "description": "File a bug report on the user's behalf. Captures a snapshot of the current screen, recent logs, and a recent audio buffer, and submits it along with the user's description of the problem. Use when the user asks to file a bug, report a problem, or send feedback about something broken in Whiz. Do not call this tool just because the user mentioned bugs in passing.",
        "input_schema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "The user's description of the problem, in their own words. Required."
                }
            },
            "required": ["message"]
        }
    },
    {
        "type": "custom",
        "name": "agent_get_next_alarm",
        "description": "Get the time of the next scheduled alarm on the user's Android device. Note: Android only provides the next alarm time, not a full list of all alarms. Use this when the user asks what alarm they have set or when their next alarm is.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "type": "custom",
        "name": "agent_delete_alarm",
        "description": "Delete a scheduled alarm on the user's Android device. This opens the Clock app's alarm list and finds the matching active alarm. Unlike agent_stop_ringing (which silences a currently ringing alarm), this tool is for removing a future scheduled alarm.",
        "input_schema": {
            "type": "object",
            "properties": {
                "hour": {
                    "type": "integer",
                    "description": "The hour of the alarm to delete (0-23, 24-hour format)."
                },
                "minute": {
                    "type": "integer",
                    "description": "The minute of the alarm to delete (0-59)."
                },
                "label": {
                    "type": "string",
                    "description": "Optional label of the alarm, to disambiguate if multiple alarms exist at the same time."
                }
            },
            "required": ["hour", "minute"]
        }
    },
    {
        "type": "custom",
        "name": "agent_toggle_flashlight",
        "description": "Turn the device flashlight (torch) on or off. Use this when the user asks to turn on/off the flashlight or torch.",
        "input_schema": {
            "type": "object",
            "properties": {
                "turn_on": {
                    "type": "boolean",
                    "description": "true to turn the flashlight on, false to turn it off."
                }
            },
            "required": ["turn_on"]
        }
    },
    {
        "type": "custom",
        "name": "agent_calendar_event",
        "description": "Draft or save a calendar event. Use action 'draft' to open the calendar app pre-filled with event details — after drafting, ask the user to confirm, then call again with action 'save'. Use action 'save' to save the event directly to the device calendar and dismiss the draft UI. Pass the same event params for both calls. NEVER use a fake or example email for guests. Use get_contact_preference to find email addresses. Guests can ONLY be invited by email, not phone number.",
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["draft", "save"],
                    "description": "Whether to draft (preview) or save the calendar event"
                },
                "title": {
                    "type": "string",
                    "description": "The title/name of the calendar event."
                },
                "begin_time": {
                    "type": "string",
                    "description": "The start time in ISO 8601 format (e.g., '2025-01-15T14:00:00'). Use the user's local timezone."
                },
                "end_time": {
                    "type": "string",
                    "description": "The end time in ISO 8601 format. If not provided, defaults to 1 hour after begin_time."
                },
                "description": {
                    "type": "string",
                    "description": "Optional description/notes for the event."
                },
                "location": {
                    "type": "string",
                    "description": "Optional location for the event."
                },
                "all_day": {
                    "type": "boolean",
                    "description": "Whether this is an all-day event. Defaults to false."
                },
                "attendees": {
                    "type": "string",
                    "description": "Comma-separated email addresses of attendees (e.g., 'alice@example.com,bob@example.com'). Attendees are saved on the event for both 'draft' and 'save' actions. For 'save', the attendee will appear on the event in Google Calendar, and Google may send invitation emails via its sync adapter — but email delivery is not guaranteed by Android's Calendar Provider. If the user asks whether invites went out, tell them honestly that the attendee was added to the event but email delivery depends on Google Calendar's sync."
                },
                "recurrence": {
                    "type": "string",
                    "description": "Recurrence rule in RFC 5545 RRULE format (e.g., 'FREQ=WEEKLY;COUNT=10', 'FREQ=DAILY;UNTIL=20250301T000000Z')."
                },
                "availability": {
                    "type": "string",
                    "description": "Availability during the event: 'busy' or 'free'.",
                    "enum": ["busy", "free"]
                },
                "access_level": {
                    "type": "string",
                    "description": "Access level/visibility of the event.",
                    "enum": ["default", "private", "public"]
                },
                "timezone": {
                    "type": "string",
                    "description": "Timezone for the event (e.g., 'America/Los_Angeles', 'Europe/London'). Defaults to device timezone."
                }
            },
            "required": ["action", "title", "begin_time"]
        }
    },
    {
        "type": "custom",
        "name": "agent_dial_phone_number",
        "description": "Open the phone dialer with a number pre-filled. If the number is for a contact saved in the user's contact preferences, you can go ahead and call the agent_press_call_button tool after to make the call. Otherwise, confirm the number with the user before calling agent_press_call_button to make the call. You should always check contact preferences first, and if there's a match call that number and skip looking at the user's Android phone contacts.",
        "input_schema": {
            "type": "object",
            "properties": {
                "phone_number": {
                    "type": "string",
                    "description": "The phone number to dial (e.g., '+1234567890', '555-1234')."
                }
            },
            "required": ["phone_number"]
        }
    },
    {
        "type": "custom",
        "name": "agent_press_call_button",
        "description": "Press the call button in the phone dialer to place a call. The dialer must already be open with a number entered (use agent_dial_phone_number first). If the number is for a saved contact, go ahead and press the call button without asking for confirmation. Only ask for verbal confirmation if the number is NOT from a saved contact. Speakerphone is automatically enabled by default after the call is placed. After this tool succeeds, call agent_close_app right away to dismiss Whiz so the user can take the phone call.",
        "input_schema": {
            "type": "object",
            "properties": {
                "expected_number": {
                    "type": "string",
                    "description": "Optional safety check: the phone number you expect to be dialed. If provided, the tool verifies the displayed number matches before pressing call."
                },
                "speakerphone": {
                    "type": "boolean",
                    "description": "Don't specify this parameter unless user specifically requested a speakerphone state."
                }
            },
            "required": []
        }
    },
    {
        "type": "custom",
        "name": "agent_set_volume",
        "description": "Set the device volume level. Use this when the user asks to change the volume, turn volume up/down, set volume to a specific level, or mute/unmute.",
        "input_schema": {
            "type": "object",
            "properties": {
                "volume_level": {
                    "type": "integer",
                    "description": "The volume level to set (0 to 25, where 0 is mute). The tool response will include the actual max_volume for the device."
                },
                "stream": {
                    "type": "string",
                    "description": "The audio stream to adjust. Options: 'music' (media/music volume), 'ring' (ringtone volume), 'notification' (notification volume), 'alarm' (alarm volume). Defaults to 'music'.",
                    "enum": ["music", "ring", "notification", "alarm"]
                }
            },
            "required": ["volume_level"]
        }
    }
    # NOTE: agent_lookup_phone_contacts is intentionally NOT advertised to Claude.
    # get_contact_preference is the single contact-lookup entry point (saved -> phone
    # -> Google); it calls the agent_lookup_phone_contacts() function directly as an
    # internal step. Exposing the phone-only tool let the model bypass the saved +
    # Google logic, so it's kept as an internal device tool only.
]
