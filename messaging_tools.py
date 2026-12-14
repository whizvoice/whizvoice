"""
Messaging Tools - Tools for WhatsApp messaging via Android Accessibility Service
"""

import logging
import json
import uuid
import asyncio
from typing import Optional, Dict, Any

from tool_payload_ids import tool_payload_chat_ids
from device_send import send_tool_to_device
from send_gate import DRAFT_TOOLS

# Configure logging
logger = logging.getLogger(__name__)

# Added to every successful draft result. The system prompt already says to act rather than ask,
# but on "make it more polite" the model still proposed wording in chat instead of redrafting.
REDRAFT_REMINDER = (
    "If the user asks for changes, call the draft tool again with the changes right away "
    "so the user can review them. DO NOT propose changes in chat."
)


def add_redraft_reminder(tool_name: str, result: Any) -> Any:
    """Attach REDRAFT_REMINDER to a successful draft tool result; anything else is returned as is."""
    if tool_name in DRAFT_TOOLS and isinstance(result, dict) and result.get("success") is True:
        result["reminder"] = REDRAFT_REMINDER
    return result

async def agent_whatsapp_select_chat(chat_name: str, user_id: str = None, websocket = None,
                               tool_result_handler = None, conversation_id: str = None) -> dict:
    """
    Select a specific chat in WhatsApp on the user's Android device.

    Args:
        chat_name: The name of the chat/contact to select
        user_id: The user ID (for logging purposes)
        websocket: The WebSocket connection to send messages through
        tool_result_handler: Handler for tracking pending tool executions
        conversation_id: The conversation ID for context

    Returns:
        A dictionary containing the result of the chat selection operation
    """
    try:
        # Generate a unique request ID for tracking
        tool_request_id = f"tool_{uuid.uuid4().hex[:8]}"

        logger.info(f"Selecting WhatsApp chat '{chat_name}' (user: {user_id}, request: {tool_request_id})")

        # If no WebSocket provided, return error
        if not websocket:
            logger.error("No WebSocket connection available for WhatsApp chat selection")
            return {
                "error": "No connection to device available",
                "success": False
            }

        # Create the WebSocket message for the Android app
        timeout = 10.0
        tool_execution_message = {
            "type": "tool_execution",
            "tool": "agent_whatsapp_select_chat",
            "request_id": tool_request_id,
            "params": {
                "chat_name": chat_name
            },
            "conversation_id": conversation_id,
            "budget_ms": int(timeout * 1000),
            **tool_payload_chat_ids(conversation_id),
        }

        # Send to Android app via WebSocket
        logger.debug(f"Sending WhatsApp select chat message to Android: {tool_execution_message}")
        send_error = await send_tool_to_device(websocket, tool_execution_message, "agent_whatsapp_select_chat")
        if send_error:
            logger.error(f"Failed to send WebSocket message: {send_error}")
            return {
                "status": "error",
                "error": f"Failed to send command to device: {send_error}",
                "success": False
            }
        logger.info(f"Successfully sent agent_whatsapp_select_chat command for '{chat_name}'")

        # If we have a tool_result_handler, wait for the result
        if tool_result_handler:
            logger.info(f"Waiting for WhatsApp chat selection result from Android device (request_id: {tool_request_id})")

            try:
                # Wait for tool result with timeout (10 seconds for accessibility operations)
                result = await tool_result_handler.wait_for_tool_result(
                    request_id=tool_request_id,
                    timeout=timeout
                )

                logger.info(f"WhatsApp chat selection result for {tool_request_id}: {result}")
                return result

            except Exception as e:
                logger.error(f"Error waiting for WhatsApp chat selection result: {str(e)}")
                return {
                    "status": "error",
                    "error": f"Error waiting for device response: {str(e)}",
                    "success": False
                }
        else:
            # If no handler, just return success after sending
            return {
                "status": "sent",
                "message": f"Command to select chat '{chat_name}' sent to device",
                "request_id": tool_request_id
            }

    except Exception as e:
        logger.error(f"Error in whatsapp_select_chat for user {user_id}: {str(e)}")
        return {
            "error": f"Failed to select WhatsApp chat: {str(e)}",
            "success": False
        }

async def agent_whatsapp_draft_message(message: str, chat_name: str, user_id: str = None, websocket = None,
                                tool_result_handler = None, conversation_id: str = None, previous_text: str = None) -> dict:
    """
    Draft a message in WhatsApp by showing an overlay for user review.

    This tool shows a WhizVoice overlay with the message text for user confirmation
    before actually sending. Always use this before sending messages.

    The tool will automatically navigate to the specified chat if not already open.

    If previous_text is provided, the overlay will show tracked changes:
    - Deleted text appears with red strikethrough
    - Added text appears in blue
    - Unchanged text appears in black

    Args:
        message: The message text to draft for user review
        chat_name: The name, phone number, or contact of the recipient. The tool will
                   automatically navigate to this chat if not already open.
        previous_text: Optional. The previous version of the message for track changes display
        user_id: The user ID (for logging purposes)
        websocket: The WebSocket connection to send messages through
        tool_result_handler: Handler for tracking pending tool executions
        conversation_id: The conversation ID for context

    Returns:
        A dictionary containing the result of the draft operation
    """
    try:
        # Generate a unique request ID for tracking
        tool_request_id = f"tool_{uuid.uuid4().hex[:8]}"

        logger.info(f"Drafting WhatsApp message (user: {user_id}, request: {tool_request_id})")

        # If no WebSocket provided, return error
        if not websocket:
            logger.error("No WebSocket connection available for WhatsApp message draft")
            return {
                "error": "No connection to device available",
                "success": False
            }

        # Create the WebSocket message for the Android app
        params = {"message": message}
        if previous_text is not None:
            params["previous_text"] = previous_text
        if chat_name is not None:
            params["chat_name"] = chat_name

        # Longer budget if chat_name provided (may need to navigate first)
        timeout = 25.0 if chat_name else 5.0
        tool_execution_message = {
            "type": "tool_execution",
            "tool": "agent_whatsapp_draft_message",
            "request_id": tool_request_id,
            "params": params,
            "conversation_id": conversation_id,
            "budget_ms": int(timeout * 1000),
            **tool_payload_chat_ids(conversation_id),
        }

        # Send to Android app via WebSocket
        logger.debug(f"Sending WhatsApp draft message to Android: {tool_execution_message}")
        send_error = await send_tool_to_device(websocket, tool_execution_message, "agent_whatsapp_draft_message")
        if send_error:
            logger.error(f"Failed to send WebSocket message: {send_error}")
            return {
                "status": "error",
                "error": f"Failed to send command to device: {send_error}",
                "success": False
            }
        logger.info(f"Successfully sent agent_whatsapp_draft_message command")

        # If we have a tool_result_handler, wait for the result
        if tool_result_handler:
            logger.info(f"Waiting for WhatsApp message draft result from Android device (request_id: {tool_request_id})")

            try:
                result = await tool_result_handler.wait_for_tool_result(
                    request_id=tool_request_id,
                    timeout=timeout
                )

                logger.info(f"WhatsApp message draft result for {tool_request_id}: {result}")
                return result

            except Exception as e:
                logger.error(f"Error waiting for WhatsApp message draft result: {str(e)}")
                return {
                    "status": "error",
                    "error": f"Error waiting for device response: {str(e)}",
                    "success": False
                }
        else:
            # If no handler, just return success after sending
            return {
                "status": "sent",
                "message": f"Command to draft message sent to device",
                "request_id": tool_request_id
            }

    except Exception as e:
        logger.error(f"Error in whatsapp_draft_message for user {user_id}: {str(e)}")
        return {
            "error": f"Failed to draft WhatsApp message: {str(e)}",
            "success": False
        }

async def agent_whatsapp_send_message(message: str, user_id: str = None, websocket = None,
                                tool_result_handler = None, conversation_id: str = None) -> dict:
    """
    Send a message in the current WhatsApp chat on the user's Android device.

    This tool assumes a WhatsApp chat is already open and sends the specified message.

    Args:
        message: The message text to send
        user_id: The user ID (for logging purposes)
        websocket: The WebSocket connection to send messages through
        tool_result_handler: Handler for tracking pending tool executions
        conversation_id: The conversation ID for context

    Returns:
        A dictionary containing the result of the message send operation
    """
    try:
        # Generate a unique request ID for tracking
        tool_request_id = f"tool_{uuid.uuid4().hex[:8]}"

        logger.info(f"Sending WhatsApp message (user: {user_id}, request: {tool_request_id})")

        # If no WebSocket provided, return error
        if not websocket:
            logger.error("No WebSocket connection available for WhatsApp message send")
            return {
                "error": "No connection to device available",
                "success": False
            }

        # Create the WebSocket message for the Android app.
        # 15 s like the other press-and-verify tools: the phone keeps 3 s in reserve, and
        # sends measured up to 5.2 s normally and 11.3 s once (2026-12-13, sent twice).
        timeout = 15.0
        tool_execution_message = {
            "type": "tool_execution",
            "tool": "agent_whatsapp_send_message",
            "request_id": tool_request_id,
            "params": {
                "message": message
            },
            "conversation_id": conversation_id,
            "budget_ms": int(timeout * 1000),
            **tool_payload_chat_ids(conversation_id),
        }

        # Send to Android app via WebSocket
        logger.debug(f"Sending WhatsApp send message to Android: {tool_execution_message}")
        send_error = await send_tool_to_device(websocket, tool_execution_message, "agent_whatsapp_send_message")
        if send_error:
            logger.error(f"Failed to send WebSocket message: {send_error}")
            return {
                "status": "error",
                "error": f"Failed to send command to device: {send_error}",
                "success": False
            }
        logger.info(f"Successfully sent agent_whatsapp_send_message command")

        # If we have a tool_result_handler, wait for the result
        if tool_result_handler:
            logger.info(f"Waiting for WhatsApp message send result from Android device (request_id: {tool_request_id})")

            try:
                # Wait for tool result with timeout
                result = await tool_result_handler.wait_for_tool_result(
                    request_id=tool_request_id,
                    timeout=timeout
                )

                logger.info(f"WhatsApp message send result for {tool_request_id}: {result}")
                return result

            except Exception as e:
                logger.error(f"Error waiting for WhatsApp message send result: {str(e)}")
                return {
                    "status": "error",
                    "error": f"Error waiting for device response: {str(e)}",
                    "success": False
                }
        else:
            # If no handler, just return success after sending
            return {
                "status": "sent",
                "message": f"Command to send message sent to device",
                "request_id": tool_request_id
            }

    except Exception as e:
        logger.error(f"Error in whatsapp_send_message for user {user_id}: {str(e)}")
        return {
            "error": f"Failed to send WhatsApp message: {str(e)}",
            "success": False
        }


# ========== SMS Functions ==========

async def agent_sms_select_chat(contact_name: str, user_id: str = None, websocket = None,
                          tool_result_handler = None, conversation_id: str = None) -> dict:
    """
    Select a specific SMS conversation on the user's Android device.

    Args:
        contact_name: The name of the contact to select
        user_id: The user ID (for logging purposes)
        websocket: The WebSocket connection to send messages through
        tool_result_handler: Handler for tracking pending tool executions
        conversation_id: The conversation ID for context

    Returns:
        A dictionary containing the result of the conversation selection operation
    """
    try:
        # Generate a unique request ID for tracking
        tool_request_id = f"tool_{uuid.uuid4().hex[:8]}"

        logger.info(f"Selecting SMS chat '{contact_name}' (user: {user_id}, request: {tool_request_id})")

        # If no WebSocket provided, return error
        if not websocket:
            logger.error("No WebSocket connection available for SMS chat selection")
            return {
                "error": "No connection to device available",
                "success": False
            }

        # Create the WebSocket message for the Android app
        timeout = 10.0
        tool_execution_message = {
            "type": "tool_execution",
            "tool": "agent_sms_select_chat",
            "request_id": tool_request_id,
            "params": {
                "contact_name": contact_name
            },
            "conversation_id": conversation_id,
            "budget_ms": int(timeout * 1000),
            **tool_payload_chat_ids(conversation_id),
        }

        # Send to Android app via WebSocket
        logger.debug(f"Sending SMS select chat message to Android: {tool_execution_message}")
        send_error = await send_tool_to_device(websocket, tool_execution_message, "agent_sms_select_chat")
        if send_error:
            logger.error(f"Failed to send WebSocket message: {send_error}")
            return {
                "status": "error",
                "error": f"Failed to send command to device: {send_error}",
                "success": False
            }
        logger.info(f"Successfully sent agent_sms_select_chat command for '{contact_name}'")

        # If we have a tool_result_handler, wait for the result
        if tool_result_handler:
            logger.info(f"Waiting for SMS chat selection result from Android device (request_id: {tool_request_id})")

            try:
                # Wait for tool result with timeout (10 seconds for accessibility operations)
                result = await tool_result_handler.wait_for_tool_result(
                    request_id=tool_request_id,
                    timeout=timeout
                )

                logger.info(f"SMS chat selection result for {tool_request_id}: {result}")
                return result

            except Exception as e:
                logger.error(f"Error waiting for SMS chat selection result: {str(e)}")
                return {
                    "status": "error",
                    "error": f"Error waiting for device response: {str(e)}",
                    "success": False
                }
        else:
            # If no handler, just return success after sending
            return {
                "status": "sent",
                "message": f"Command to select conversation '{contact_name}' sent to device",
                "request_id": tool_request_id
            }

    except Exception as e:
        logger.error(f"Error in sms_select_chat for user {user_id}: {str(e)}")
        return {
            "error": f"Failed to select SMS chat: {str(e)}",
            "success": False
        }


async def agent_sms_draft_message(message: str, contact_name: str, user_id: str = None, websocket = None,
                            tool_result_handler = None, conversation_id: str = None,
                            previous_text: str = None) -> dict:
    """
    Draft an SMS message with a visual overlay for user confirmation before sending.

    The tool will automatically navigate to the specified contact's conversation if not already open.

    Args:
        message: The message text to draft
        contact_name: The name or phone number of the contact to send the message to.
                      The tool will automatically navigate to this conversation if not already open.
        user_id: The user ID (for logging purposes)
        websocket: The WebSocket connection to send messages through
        tool_result_handler: Handler for tracking pending tool executions
        conversation_id: The conversation ID for context
        previous_text: Optional previous version of the message (for tracked changes)

    Returns:
        A dictionary containing the result of the draft operation
    """
    try:
        # Generate a unique request ID for tracking
        tool_request_id = f"tool_{uuid.uuid4().hex[:8]}"

        logger.info(f"Drafting SMS message (user: {user_id}, request: {tool_request_id})")
        logger.debug(f"Message content: '{message}', previous_text: '{previous_text}'")

        # If no WebSocket provided, return error
        if not websocket:
            logger.error("No WebSocket connection available for SMS message draft")
            return {
                "error": "No connection to device available",
                "success": False
            }

        # Create the WebSocket message for the Android app
        params = {"message": message}
        if previous_text:
            params["previous_text"] = previous_text
        if contact_name:
            params["contact_name"] = contact_name

        # Longer budget if contact_name provided (may need to navigate first)
        timeout = 25.0 if contact_name else 5.0
        tool_execution_message = {
            "type": "tool_execution",
            "tool": "agent_sms_draft_message",
            "request_id": tool_request_id,
            "params": params,
            "conversation_id": conversation_id,
            "budget_ms": int(timeout * 1000),
            **tool_payload_chat_ids(conversation_id),
        }

        # Send to Android app via WebSocket
        logger.debug(f"Sending SMS draft message to Android: {tool_execution_message}")
        send_error = await send_tool_to_device(websocket, tool_execution_message, "agent_sms_draft_message")
        if send_error:
            logger.error(f"Failed to send WebSocket message: {send_error}")
            return {
                "status": "error",
                "error": f"Failed to send command to device: {send_error}",
                "success": False
            }
        logger.info(f"Successfully sent agent_sms_draft_message command")

        # If we have a tool_result_handler, wait for the result
        if tool_result_handler:
            logger.info(f"Waiting for SMS draft message result from Android device (request_id: {tool_request_id})")

            try:
                result = await tool_result_handler.wait_for_tool_result(
                    request_id=tool_request_id,
                    timeout=timeout
                )

                logger.info(f"SMS draft message result for {tool_request_id}: {result}")
                return result

            except Exception as e:
                logger.error(f"Error waiting for SMS draft message result: {str(e)}")
                return {
                    "status": "error",
                    "error": f"Error waiting for device response: {str(e)}",
                    "success": False
                }
        else:
            # If no handler, just return success after sending
            return {
                "status": "sent",
                "message": "SMS draft command sent to device",
                "request_id": tool_request_id
            }

    except Exception as e:
        logger.error(f"Error in sms_draft_message for user {user_id}: {str(e)}")
        return {
            "error": f"Failed to draft SMS message: {str(e)}",
            "success": False
        }


async def agent_sms_send_message(message: str, user_id: str = None, websocket = None,
                           tool_result_handler = None, conversation_id: str = None) -> dict:
    """
    Send an SMS message. Must have already drafted the message for user confirmation.

    Args:
        message: The message text to send
        user_id: The user ID (for logging purposes)
        websocket: The WebSocket connection to send messages through
        tool_result_handler: Handler for tracking pending tool executions
        conversation_id: The conversation ID for context

    Returns:
        A dictionary containing the result of the send operation
    """
    try:
        # Generate a unique request ID for tracking
        tool_request_id = f"tool_{uuid.uuid4().hex[:8]}"

        logger.info(f"Sending SMS message (user: {user_id}, request: {tool_request_id})")

        # If no WebSocket provided, return error
        if not websocket:
            logger.error("No WebSocket connection available for SMS message send")
            return {
                "error": "No connection to device available",
                "success": False
            }

        # Create the WebSocket message for the Android app (15 s: see agent_whatsapp_send_message)
        timeout = 15.0
        tool_execution_message = {
            "type": "tool_execution",
            "tool": "agent_sms_send_message",
            "request_id": tool_request_id,
            "params": {
                "message": message
            },
            "conversation_id": conversation_id,
            "budget_ms": int(timeout * 1000),
            **tool_payload_chat_ids(conversation_id),
        }

        # Send to Android app via WebSocket
        logger.debug(f"Sending SMS send message to Android: {tool_execution_message}")
        send_error = await send_tool_to_device(websocket, tool_execution_message, "agent_sms_send_message")
        if send_error:
            logger.error(f"Failed to send WebSocket message: {send_error}")
            return {
                "status": "error",
                "error": f"Failed to send command to device: {send_error}",
                "success": False
            }
        logger.info(f"Successfully sent agent_sms_send_message command")

        # If we have a tool_result_handler, wait for the result
        if tool_result_handler:
            logger.info(f"Waiting for SMS send message result from Android device (request_id: {tool_request_id})")

            try:
                # Wait for tool result with timeout
                result = await tool_result_handler.wait_for_tool_result(
                    request_id=tool_request_id,
                    timeout=timeout
                )

                logger.info(f"SMS send message result for {tool_request_id}: {result}")
                return result

            except Exception as e:
                logger.error(f"Error waiting for SMS send message result: {str(e)}")
                return {
                    "status": "error",
                    "error": f"Error waiting for device response: {str(e)}",
                    "success": False
                }
        else:
            # If no handler, just return success after sending
            return {
                "status": "sent",
                "message": "SMS send command sent to device",
                "request_id": tool_request_id
            }

    except Exception as e:
        logger.error(f"Error in sms_send_message for user {user_id}: {str(e)}")
        return {
            "error": f"Failed to send SMS message: {str(e)}",
            "success": False
        }


async def agent_dismiss_draft(user_id: str = None, websocket = None,
                             tool_result_handler = None, conversation_id: str = None) -> dict:
    """
    Dismiss the currently displayed message draft overlay.

    Args:
        user_id: The user ID (for logging purposes)
        websocket: The WebSocket connection to send messages through
        tool_result_handler: Handler for tracking pending tool executions
        conversation_id: The conversation ID for context

    Returns:
        A dictionary containing the result of the dismiss operation
    """
    try:
        tool_request_id = f"tool_{uuid.uuid4().hex[:8]}"

        if websocket:
            timeout = 5.0
            tool_execution_message = {
                "type": "tool_execution",
                "tool": "agent_dismiss_draft",
                "request_id": tool_request_id,
                "params": {},
                "conversation_id": conversation_id,
                "budget_ms": int(timeout * 1000),
                **tool_payload_chat_ids(conversation_id),
            }

            if tool_result_handler:
                tool_result_handler.register_pending_tool(tool_request_id, "agent_dismiss_draft")

            logger.debug(f"Sending dismiss draft command to Android: {tool_execution_message}")
            send_error = await send_tool_to_device(websocket, tool_execution_message, "agent_dismiss_draft")
            if send_error:
                logger.error(f"Failed to send WebSocket message: {send_error}")
                return {
                    "error": f"Failed to send dismiss command to device: {send_error}",
                    "success": False
                }
            logger.info(f"Successfully sent agent_dismiss_draft command")

            if tool_result_handler:
                try:
                    result = await tool_result_handler.wait_for_tool_result(
                        request_id=tool_request_id,
                        timeout=timeout
                    )
                    logger.info(f"Dismiss draft result for {tool_request_id}: {result}")
                    return result
                except Exception as e:
                    logger.error(f"Error waiting for dismiss draft result: {str(e)}")
                    return {
                        "status": "error",
                        "error": f"Error waiting for device response: {str(e)}",
                        "success": False
                    }
            else:
                return {
                    "status": "sent",
                    "message": "Dismiss draft command sent to device",
                    "request_id": tool_request_id
                }
        else:
            return {
                "error": "No WebSocket connection available",
                "success": False
            }

    except Exception as e:
        logger.error(f"Error in dismiss_draft for user {user_id}: {str(e)}")
        return {
            "error": f"Failed to dismiss draft: {str(e)}",
            "success": False
        }


# Define the messaging tools for Claude
messaging_tools = [
    {
        "type": "custom",
        "name": "agent_select_chat",
        "description": "Select a specific chat/conversation by contact or group name. Works with both WhatsApp and SMS (Google Messages). The app will be opened automatically if not already open. Use this when the user wants to open a conversation with a specific person or group. ALWAYS look up get_contact_preference for the name you're given IN PARALLEL with this tool, so that if you find there's a nickname or common mispelling, you can reissue agent_select_chat with the correct spelling.",
        "input_schema": {
            "type": "object",
            "properties": {
                "app": {
                    "type": "string",
                    "enum": ["whatsapp", "sms"],
                    "description": "Which messaging app to use"
                },
                "contact_name": {
                    "type": "string",
                    "description": "The name, phone number, or group chat to select"
                }
            },
            "required": ["app", "contact_name"]
        }
    },
    {
        "type": "custom",
        "name": "agent_draft_message",
        "description": "Draft a message and show it in an overlay for user review. Three modes: (1) WhatsApp — set app='whatsapp' and provide contact_name; the app will be opened and navigated to that chat automatically. (2) SMS / Google Messages — set app='sms' and provide contact_name; same auto-navigation. (3) Any other app (Signal, Telegram, Discord, Slack, brightwheel, any compose field, etc.): Whiz does not find the chat for you and contact_name is not used. First open the app and navigate to the right chat yourself (agent_launch_app, agent_get_ui, agent_click), then call this, passing the app's name in app. If app is omitted the draft goes to the app currently in front; if that is Whiz the call fails and tells you to open or name the app. The result's drafted_in_app says where the draft is. When you redraft with previous_text, the draft stays in that same app and chat automatically. You MUST use this BEFORE sending any message, so the user can review and confirm. The message appears in an overlay. If editing a previously drafted message, you MUST provide previous_text to show tracked changes (deletions in red strikethrough, additions in blue). If the message or the contact name is unclear, draft anyway with your best guess (look up the closest contact with get_contact_preference); the user sees both on screen and can correct them.",
        "input_schema": {
            "type": "object",
            "properties": {
                "app": {
                    "type": "string",
                    "description": "Optional. 'whatsapp' or 'sms' opens that app and navigates to contact_name's chat. Any other app name (e.g. 'signal', 'telegram', 'slack') opens that app and drafts in the chat it is showing. Omit to draft in the app currently in front."
                },
                "message": {
                    "type": "string",
                    "description": "The message text to draft for user review before sending"
                },
                "contact_name": {
                    "type": "string",
                    "description": "The name, phone number, or contact of the recipient. Required when app is 'whatsapp' or 'sms' so the tool can navigate to that chat. Not needed (and ignored) for any other app or when app is omitted."
                },
                "previous_text": {
                    "type": "string",
                    "description": "The previous version of the message text. You MUST provide this when modifying a previously drafted message to show tracked changes. If there isn't a previously drafted version, don't use this parameter."
                }
            },
            "required": ["message"]
        }
    },
    {
        "type": "custom",
        "name": "agent_send_message",
        "description": "Send a previously drafted message. When app is 'whatsapp' or 'sms', opens that messaging app if needed and taps its send button. When app is omitted, sends in the app and chat the draft was made in (drafted_in_app), bringing it back to the front if needed (works for Signal, Telegram, Discord, Slack, and any other compose field). If that app is now showing a different chat, nothing is sent and the error says which chat is showing. IMPORTANT: You MUST have already: 1) Drafted the message (agent_draft_message), 2) Received explicit user confirmation that they are ready to send. If the result contains suggest_import or suggest_update_preferred_app, follow its instruction after confirming the send.",
        "input_schema": {
            "type": "object",
            "properties": {
                "app": {
                    "type": "string",
                    "enum": ["whatsapp", "sms"],
                    "description": "Optional. Set to 'whatsapp' or 'sms' to send via that messaging app. Omit to send in the app the draft was made in."
                },
                "message": {
                    "type": "string",
                    "description": "The exact message text that was drafted and confirmed by the user"
                }
            },
            "required": ["message"]
        }
    },
    {
        "type": "custom",
        "name": "agent_dismiss_draft",
        "description": "Dismiss the currently displayed message draft overlay. Use this when the user wants to cancel or discard a drafted message (WhatsApp or SMS) that is currently shown on screen for review. This removes the draft overlay from the screen.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    }
]
