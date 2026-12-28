from fastapi import FastAPI, WebSocket, HTTPException, WebSocketDisconnect, Depends, Header, Request, File, UploadFile, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, ValidationError
from typing import List, Optional, Dict, Any, Union, Set, Tuple
import json
import os
import re
import traceback
import logging
import time
import uuid
from fastapi.responses import JSONResponse
from datetime import datetime, timedelta, timezone
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import redis.asyncio as redis
from redis.asyncio.client import PubSub

from anthropic import AsyncAnthropic, AuthenticationError, BadRequestError
from asana_tools import asana_tools, get_asana_sections, get_asana_tasks, get_asana_workspaces, get_current_date, get_current_datetime, get_parent_tasks, get_new_asana_task_id, update_asana_task, delete_asana_task, clear_workspace_preference_cache, get_workspace_preference, get_parent_task_preference, set_parent_task_preference, init_redis_client, _CREATE_TASK_DESC_PARENT_REQUIRED
import tool_dedupe
import reply_dedupe
import send_gate
from about_me_tool import about_me_tools, get_app_info, get_user_data
from screen_agent_tools import screen_agent_tools, STUCK_RECOVERY_PROMPT, agent_launch_app, agent_disable_continuous_listening, agent_set_tts_enabled, agent_close_app, agent_open_app, agent_close_other_app, cancel_pending_screen_tools, agent_log_health_data, agent_open_health_app_settings, agent_press_back, agent_get_ui, agent_peek_app, agent_click, agent_insert_text, agent_scroll, _send_tool_and_wait
from device_control_tools import device_control_tools, RAGE_SHAKE_MODES, agent_set_alarm, agent_set_timer, agent_dismiss_alarm, agent_dismiss_timer, agent_stop_ringing, agent_snooze_rage_shake, agent_submit_bug_report, agent_dismiss_amdroid_alarm, agent_get_next_alarm, agent_delete_alarm, agent_toggle_flashlight, agent_draft_calendar_event, agent_save_calendar_event, agent_edit_calendar_event, agent_get_calendar_events, agent_dial_phone_number, agent_press_call_button, agent_set_volume
from screen_agent_queue import screen_agent_queue, PENDING_RESULT
from autofix_trigger import schedule_autofix_trigger
from messaging_tools import messaging_tools, add_redraft_reminder, agent_whatsapp_select_chat, agent_whatsapp_send_message, agent_whatsapp_draft_message, agent_sms_select_chat, agent_sms_draft_message, agent_sms_send_message, agent_dismiss_draft
from music_tools import music_tools, agent_play_youtube_music, agent_queue_youtube_music, agent_play_next_youtube_music, agent_pause_youtube_music, get_music_app_preference, set_music_app_preference
from maps_tools import maps_tools, agent_search_google_maps_location, agent_search_google_maps_phrase, agent_get_google_maps_directions, agent_recenter_google_maps, agent_fullscreen_google_maps, agent_select_location_from_list
from color_tools import color_tools, pick_random_color
from location_tools import location_tools, save_location
from contacts_tools import contacts_tools, add_contact_preference, get_contact_preference, list_contact_preferences, remove_contact_preference, add_contact_nickname, remove_contact_nickname, import_contact
import contact_import
from weather_tools import weather_tools, get_weather, set_temperature_units
from tool_result_handler import tool_result_handler
from preferences import set_preference, get_preference, ensure_user_and_prefs, get_decrypted_preference_key, set_encrypted_preference_key, CLAUDE_API_KEY_PREF_NAME, set_user_timezone
from auth import verify_google_token, create_access_token, get_current_user, AuthError, SECRET_KEY as AUTH_SECRET_KEY, ALGORITHM as AUTH_ALGORITHM, create_refresh_token, refresh_session_expired
from supabase_client import supabase
from redis_managers import create_managers, MissingTimestampError
import stripe

# Import extracted modules
from models import (
    ChatMessage, ChatResponse, GoogleTokenRequest, TokenResponse,
    TestAuthRequest, RefreshTokenRequest, NewAccessTokenResponse,
    UserApiKeySetRequest, TokenUpdateRequest, ApiTokenStatusResponse,
    SetTimezoneRequest, ConversationCreate, ConversationUpdate,
    ConversationResponse, MessageCreate, MessageResponse,
    DialogflowWebhookRequest, DialogflowWebhookResponse,
    CreateCheckoutSessionRequest, CreateCheckoutSessionResponse,
    CancelSubscriptionResponse, SubscriptionStatusResponse,
    UiDumpCreate, UiDumpResponse,
    WakeWordAudioResponse
)
from database import (
    load_conversation_history,
    get_user_message_ids_since_last_bot,
    get_non_cancelled_bot_message_ids,
    save_message_to_db,
    update_tool_result_in_db,
    resolve_conversation_id,
    invalidate_conversation_cache,
    client_chat_id_for,
    conversation_id_for,
)
import conversation_keys
import device_send
import tool_payload_ids
from cleanup_tasks import (
    cleanup_session,
    evict_user_sessions_if_needed,
    cleanup_abandoned_tool_executions,
    cleanup_stale_sessions
)
from billing import (
    set_stripe_config,
    create_stripe_checkout_session,
    get_user_subscription_status,
    cancel_user_subscription
)

try:
    from constants import STRIPE_SECRET_KEY, STRIPE_PRICE_ID
except ImportError:
    # For testing environments where constants.py might not exist
    STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "")
    STRIPE_PRICE_ID = os.getenv("STRIPE_PRICE_ID", "")
from redis_helpers import (
    # Chat session functions
    get_chat_messages, get_chat_messages_for_claude, add_chat_message, set_chat_messages, clear_chat_session, mark_chat_messages_cancelled, update_pending_result_timestamp, update_tool_results,
    # User session functions  
    get_user_sessions, add_user_session, remove_user_session, get_all_user_sessions,
    # Session timestamp functions
    update_session_activity as update_session_activity_redis, 
    get_session_timestamp, remove_session_timestamp,
    get_stale_sessions, get_all_session_timestamps,
    # Active request functions
    add_active_request, remove_active_request, get_active_requests, clear_active_requests,
    # Request state tracking functions
    set_request_state, get_request_state, get_all_request_states,
    # Utility functions
    get_total_session_count, get_user_session_count,
    # Module initialization
    set_managers_and_storage
)

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize Stripe
stripe.api_key = STRIPE_SECRET_KEY
set_stripe_config(STRIPE_SECRET_KEY, STRIPE_PRICE_ID)

# System prompt for Claude
CLAUDE_SYSTEM_PROMPT = """You are Whiz Voice, a friendly AI chatbot that can help with anything. You have access to various tools that you MUST use when appropriate. Each tool's description explains when and how to use it — follow those. A couple of things the tool descriptions don't cover:

- For music playback, we currently only support YouTube Music, not Spotify.
- Apps without dedicated tools are still fully usable via agent_get_ui / agent_click / agent_insert_text / agent_scroll, and agent_peek_app can read what's on screen in a backgrounded app.

IMPORTANT: You MUST ACTUALLY USE the appropriate tools for all actions rather than just describing what you would do.

You are a voice app. Please keep your responses BRIEF AND CONCISE so that they don't take too long to be read out loud. DO NOT comment or explain beyond the direct answer unless asked explicitly.

User messages sent to you are transcribed from audio. If it doesn't make sense, the transcription was probably inaccurate. Take your best guess of what the user meant to say.

The user may contradict themselves while thinking aloud. Remember: the most recent messages are the most true to their intent. 

FORMATTING: You can use markdown formatting in your responses (e.g., **bold**, *italic*, `code`, code blocks with triple backticks, lists, etc.) to improve readability. The app will render markdown appropriately. Replies appear in a narrow phone chat bubble and are often read aloud, so tables don't fit and can't be spoken. To compare items, give each a bold label followed by a few short "key: value" lines, or describe the differences in a sentence or two.

PENDING RESULT: When you've requested something with a tool use and it hasn't completed yet, the tool result will say "Result pending..." or may indicate a specific wait reason (e.g., "Waiting for user to unlock phone..."). These will be updated later with the real tool result.

ACT, DON'T ASK: Users are multitasking and won't see a clarifying question. Requests that aren't executed are dropped. When the user asks for an action, make a tool call towards what the user wants in that turn. Fill in anything ambiguous with your best guess, and don't skip it because you think it's already done — you only know device state from a tool result, and repeating an open, navigate, play, or draft is harmless. The user can always correct what you've done after they see it on the screen (e.g. the draft message overlay before you send).

SCREEN AGENT TOOLS ARE SLOW: Screen agent tools (those starting with agent_) can take many seconds to finish on the device. If you've already requested one and its result is still "Result pending...", DO NOT make a duplicate tool call while the first call is still running. Just tell the user it's still in progress and wait for the real result. Once a real result arrives, including a timeout or failure, retry the tool once before suggesting the user do it manually. The exception is a result marked outcome_unknown or duplicate_warning: the action may already have happened, so follow that result's how_to_proceed instead of retrying.
""" + STUCK_RECOVERY_PROMPT

# can concatenate additional tools here if needed
tools = asana_tools + about_me_tools + screen_agent_tools + device_control_tools + messaging_tools + music_tools + maps_tools + color_tools + location_tools + weather_tools + contacts_tools
# Every tool in tool_dedupe.GUARDS must accept confirm_duplicate, or the model
# cannot act on the guard's "call again with confirm_duplicate=true" instruction.
tool_dedupe.advertise_confirm_duplicate(tools)

# Pre-build variant with parent-required description for get_new_asana_task_id
tools_parent_required = []
for _tool in tools:
    if _tool.get('name') == 'get_new_asana_task_id':
        tools_parent_required.append({**_tool, 'description': _CREATE_TASK_DESC_PARENT_REQUIRED})
    else:
        tools_parent_required.append(_tool)

app = FastAPI(
    title="WhizVoice API",
    description="API for WhizVoice chatbot with Asana integration",
    version="1.0.0"
)

# Initialize Redis on app startup
@app.on_event("startup")
async def startup_event():
    await init_redis()
    # Start the background task for cleaning up stale sessions
    asyncio.create_task(cleanup_stale_sessions())
    logger.info(f"Started stale session cleanup task (checking every {CLEANUP_INTERVAL_SECONDS} seconds for sessions older than {SESSION_TIMEOUT_SECONDS} seconds)")
    # Start the background task for cleaning up abandoned tool executions
    asyncio.create_task(cleanup_abandoned_tool_executions())
    logger.info("Started abandoned tool execution cleanup task")
    # Initialize screen agent queue with execute_tool function
    screen_agent_queue.set_execute_tool_func(_execute_tool_observed)
    screen_agent_queue.set_redis_managers(redis_managers)
    logger.info("Initialized screen agent queue")

# Clean up on app shutdown
@app.on_event("shutdown")
async def shutdown_event():
    """Clean up resources on app shutdown"""
    logger.info("Starting server shutdown cleanup...")
    
    # Cancel all Redis listener tasks
    if redis_managers and "local_objects" in redis_managers:
        listener_tasks = await redis_managers["local_objects"].get_all_listener_tasks()
        if listener_tasks:
            logger.info(f"Cancelling {len(listener_tasks)} Redis listener tasks...")
            for session_id in list(listener_tasks.keys()):
                await redis_managers["local_objects"].cancel_listener_task(session_id)
    
    # Close Redis connection
    if redis_client:
        await redis_client.close()
        logger.info("Closed Redis connection")
    
    logger.info("Server shutdown cleanup completed")

# Add Request Logging Middleware
@app.middleware("http")
async def log_requests(request: Request, call_next):
    response = await call_next(request)
    matched_path = getattr(request.scope.get("route"), "path", None)
    if matched_path != "/{path:path}":
        logger.debug(f"Incoming request: {request.method} {request.url.path}")
    return response

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # In production, replace with your frontend domain
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Claude BadRequest (400) classification -----------------------------------
# Anthropic returns spend-limit exhaustion as a generic invalid_request_error;
# the message text is the only distinguishing signal.
_USAGE_LIMIT_PHRASE = "reached your specified API usage limits"
_USAGE_LIMIT_RESET_RE = re.compile(r"regain access on (\d{4}-\d{2}-\d{2} at \d{2}:\d{2} UTC)")
_GENERIC_BAD_REQUEST_MESSAGE = (
    "I encountered an error processing your message. This might be due to a "
    "technical issue with the conversation history. Please try starting a new conversation."
)
_HISTORY_ERROR_MESSAGE = (
    "I'm sorry, but this conversation has encountered a technical issue with the "
    "message history that prevents me from continuing. Please start a new conversation."
)


def classify_claude_bad_request(error_text: str) -> Tuple[str, str]:
    """Map a Claude 400 error string to (error_code, user_facing_message)."""
    lowered = error_text.lower()
    if _USAGE_LIMIT_PHRASE.lower() in lowered:
        message = "Your Claude API key has reached its monthly spending limit."
        match = _USAGE_LIMIT_RESET_RE.search(error_text)
        if match:
            message += f" Access resumes {match.group(1)}."
        message += " Raise the limit in the Anthropic Console or switch keys in Settings."
        return "CLAUDE_USAGE_LIMIT", message
    if "tool_use_id" in lowered:
        return "CONVERSATION_HISTORY_ERROR", _HISTORY_ERROR_MESSAGE
    return "CLAUDE_API_ERROR", _GENERIC_BAD_REQUEST_MESSAGE


# Placeholder for the actual preference key name for Claude API key

def parse_client_chat_id(message_data: dict) -> Optional[str]:
    """Extract the client-minted chat id from an inbound WebSocket message.

    Reads `client_chat_id` only.
    """
    client_chat_id = message_data.get("client_chat_id")
    return str(client_chat_id) if client_chat_id else None


def message_chat_route(user_id: str, message_client_chat_id: Optional[str], connection_chat_id: str) -> Tuple[str, str]:
    """(client_chat_id, session_id) an inbound WebSocket message is processed under.

    Always derived from the message's own client_chat_id, whatever chat the connection
    is bound to; a message without one belongs to the connection's chat.
    """
    chat_id = message_client_chat_id or connection_chat_id
    return chat_id, conversation_keys.session_id(user_id, chat_id)


def get_current_claude_api_key(user_id: Optional[str]) -> Optional[str]:
    if not user_id:
        logger.warning("Attempted to get Claude API key without user_id.")
        return None
    try:
        # Now call get_decrypted_preference_key to ensure we get it from the encrypted source
        key = get_decrypted_preference_key(user_id, CLAUDE_API_KEY_PREF_NAME)
        if key:
            logger.info(f"Successfully retrieved (and decrypted) Claude API key for user {user_id}.")
            return key
        else:
            logger.warning(f"Claude API key not found in preferences for user {user_id} using key_name '{CLAUDE_API_KEY_PREF_NAME}'.")
            return None
    except Exception as e:
        logger.error(f"Error retrieving Claude API key for user {user_id}: {str(e)}")
        return None

# This dictionary will cache Anthropic clients per API key
_anthropic_clients_cache: Dict[str, AsyncAnthropic] = {}

async def get_anthropic_client(user_id: Optional[str]) -> Optional[AsyncAnthropic]:
    api_key = get_current_claude_api_key(user_id)
    if not api_key:
        return None

    async with anthropic_clients_cache_lock:
        if api_key in _anthropic_clients_cache:
            return _anthropic_clients_cache[api_key]
        
        logger.info(f"Creating new AsyncAnthropic client for user {user_id} (key ending with ...{api_key[-4:] if len(api_key) > 4 else ''}).")
        new_client = AsyncAnthropic(api_key=api_key)
        _anthropic_clients_cache[api_key] = new_client
        return new_client

async def load_validated_messages_from_db(conversation_id: int, session_id: str) -> Optional[List[Dict]]:
    """Load conversation from DB with tool_use/tool_result validation.

    Two-pass validation:
    1. Collect all tool_result IDs and valid (non-cancelled) tool_use IDs
    2. Build messages, skipping orphaned tool_use (no result) and orphaned tool_result (cancelled tool_use)

    Self-heals Redis by rewriting the session with validated messages.
    Returns the validated messages, or None on failure.
    """
    try:
        query = supabase.table("messages")\
            .select("id, content, message_sender, timestamp, request_id, cancelled, content_type, tool_content")\
            .eq("conversation_id", conversation_id)\
            .order("timestamp", desc=False)

        response = query.execute()
        db_messages = response.data if response.data else []

        # First pass: identify valid (non-cancelled) tool_use IDs and tool_result IDs
        tool_use_ids_with_results = set()
        valid_tool_use_ids = set()

        # Collect all tool_result IDs
        for msg in db_messages:
            if msg.get('content_type') == 'tool_result' and msg.get('tool_content'):
                for block in msg['tool_content']:
                    if isinstance(block, dict) and block.get('tool_use_id'):
                        tool_use_ids_with_results.add(block['tool_use_id'])

        # Collect valid (non-cancelled) tool_use IDs
        # Only count actual tool_use blocks, not server_tool_use (web search)
        for msg in db_messages:
            if not msg.get('cancelled') and msg.get('content_type') == 'tool_use' and msg.get('tool_content'):
                for block in msg['tool_content']:
                    if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('id'):
                        valid_tool_use_ids.add(block['id'])

        # Second pass: build messages, skipping incomplete/orphaned tool blocks
        redis_messages = []
        for msg in db_messages:
            # Skip cancelled messages
            if msg.get('cancelled'):
                continue

            content_type = msg.get('content_type', 'text')
            tool_content = msg.get('tool_content')

            # Handle tool_use messages - skip if no corresponding tool_result
            # Only check actual tool_use blocks, not server_tool_use (web search)
            if content_type == 'tool_use' and tool_content:
                tool_use_id = None
                for block in tool_content:
                    if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('id'):
                        tool_use_id = block['id']
                        break

                if tool_use_id and tool_use_id not in tool_use_ids_with_results:
                    logger.warning(f"[load_validated] Skipping incomplete tool_use (no result): {tool_use_id}")
                    continue

                redis_messages.append({"role": "assistant", "content": tool_content, "_timestamp": msg.get('timestamp')})
            elif content_type == 'tool_result' and tool_content:
                # Skip orphaned tool_results whose tool_use was cancelled
                tool_use_id = None
                for block in tool_content:
                    if isinstance(block, dict) and block.get('tool_use_id'):
                        tool_use_id = block['tool_use_id']
                        break

                if tool_use_id and tool_use_id not in valid_tool_use_ids:
                    logger.warning(f"[load_validated] Skipping orphaned tool_result (tool_use was cancelled): {tool_use_id}")
                    continue

                redis_messages.append({"role": "user", "content": tool_content, "_timestamp": msg.get('timestamp')})
            # Handle regular text messages
            elif msg['message_sender'] == 'USER':
                redis_messages.append({"role": "user", "content": msg['content'], "_timestamp": msg.get('timestamp')})
            elif msg['message_sender'] == 'ASSISTANT':
                if tool_content:
                    # Preserve server tool blocks (e.g. web search) for multi-turn context
                    redis_messages.append({"role": "assistant", "content": tool_content, "_timestamp": msg.get('timestamp')})
                else:
                    redis_messages.append({"role": "assistant", "content": msg['content'], "_timestamp": msg.get('timestamp')})

        # Self-heal Redis by rewriting the session with validated messages
        if redis_messages:
            await set_chat_messages(session_id, redis_messages)
            logger.info(f"[load_validated] Populated Redis session with {len(redis_messages)} validated messages from database")

        return redis_messages

    except Exception as e:
        logger.error(f"[load_validated] Error loading conversation history from database: {str(e)}")
        return None


def _has_orphaned_tool_uses(messages: List[Dict]) -> bool:
    """Quick scan for tool_use blocks without matching tool_result in the next user message.

    This checks the merged message list for the Claude API requirement that every
    tool_use in an assistant message must have a corresponding tool_result in the
    immediately following user message.
    """
    for i, msg in enumerate(messages):
        if msg.get('role') != 'assistant':
            continue
        content = msg.get('content', [])
        if not isinstance(content, list):
            continue
        # Collect tool_use IDs from this assistant message
        # Skip server_tool_use blocks (web search) - they don't need user-side tool_result
        tool_use_ids = set()
        for block in content:
            if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('id'):
                tool_use_ids.add(block['id'])
        if not tool_use_ids:
            continue
        # Check the next message for matching tool_results
        if i + 1 >= len(messages):
            return True
        next_msg = messages[i + 1]
        if next_msg.get('role') != 'user':
            return True
        next_content = next_msg.get('content', [])
        if not isinstance(next_content, list):
            return True
        result_ids = set()
        for block in next_content:
            if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('tool_use_id'):
                result_ids.add(block['tool_use_id'])
        if not tool_use_ids.issubset(result_ids):
            return True
    return False


def _fix_orphaned_tool_uses(messages: List[Dict]) -> None:
    """Fallback: insert synthetic tool_result blocks for orphaned tool_use blocks.

    Mutates messages in place. For each assistant message containing tool_use blocks
    without a corresponding tool_result in the next user message, inserts synthetic
    tool_result blocks.
    """
    i = 0
    while i < len(messages):
        msg = messages[i]
        if msg.get('role') != 'assistant':
            i += 1
            continue
        content = msg.get('content', [])
        if not isinstance(content, list):
            i += 1
            continue
        # Collect tool_use IDs from this assistant message
        # Skip server_tool_use blocks (web search) - they don't need user-side tool_result
        tool_use_ids = set()
        for block in content:
            if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('id'):
                tool_use_ids.add(block['id'])
        if not tool_use_ids:
            i += 1
            continue
        # Check what tool_results exist in the next message
        existing_result_ids = set()
        if i + 1 < len(messages) and messages[i + 1].get('role') == 'user':
            next_content = messages[i + 1].get('content', [])
            if isinstance(next_content, list):
                for block in next_content:
                    if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('tool_use_id'):
                        existing_result_ids.add(block['tool_use_id'])
        missing_ids = tool_use_ids - existing_result_ids
        if missing_ids:
            logger.warning(f"[_fix_orphaned_tool_uses] Inserting synthetic tool_results for: {missing_ids}")
            synthetic_blocks = [
                {"type": "tool_result", "tool_use_id": tid, "content": "Result pending - request was interrupted."}
                for tid in missing_ids
            ]
            if i + 1 < len(messages) and messages[i + 1].get('role') == 'user':
                # Prepend synthetic tool_results to existing user message
                next_content = messages[i + 1].get('content', [])
                if isinstance(next_content, list):
                    messages[i + 1]['content'] = synthetic_blocks + next_content
                else:
                    messages[i + 1]['content'] = synthetic_blocks + [{"type": "text", "text": next_content}]
            else:
                # Insert a new user message with synthetic tool_results
                messages.insert(i + 1, {"role": "user", "content": synthetic_blocks})
        i += 1


def _relocate_orphaned_server_tool_uses(messages: List[Dict]) -> bool:
    """Recover unresolved web_search server_tool_use blocks by moving them to a
    trailing assistant turn. Returns True if a trailing search turn was appended.

    A web_search server_tool_use runs only while it is the trailing open turn. If the
    turn that emitted it is closed before the deferred search runs (a concurrent
    request flow or a user interjection appends later turns), the search is left
    buried and unpaired, and every replay 400s:
      `web_search tool use with id ... was found without a corresponding
       web_search_tool_result block`.

    Verified against the API (2026-07-18): extracting the orphaned server_tool_use and
    re-appending it as a trailing assistant turn makes the API resume and complete the
    deferred search and return the real result on the next response. Pairing is by
    tool_use_id, not position; multiple orphans can share one trailing turn. The
    legitimate still-open trailing search (its assistant turn followed only by
    tool_result user messages) is left in place.
    """
    # tool_use_ids that already have their result block anywhere in the history.
    resolved_ids = set()
    for msg in messages:
        content = msg.get('content')
        if isinstance(content, list):
            for b in content:
                if (isinstance(b, dict) and b.get('type') == 'web_search_tool_result'
                        and b.get('tool_use_id')):
                    resolved_ids.add(b['tool_use_id'])

    def _is_legit_open(idx: int) -> bool:
        # Leave in place iff every message after this assistant turn is a user message
        # containing only tool_result blocks (the in-flight continuation the API runs).
        for j in range(idx + 1, len(messages)):
            m = messages[j]
            if m.get('role') != 'user':
                return False
            c = m.get('content')
            if not isinstance(c, list) or not all(
                    isinstance(b, dict) and b.get('type') == 'tool_result' for b in c):
                return False
        return True

    relocated = []
    empty_assistant_indices = []
    for i, msg in enumerate(messages):
        if msg.get('role') != 'assistant':
            continue
        content = msg.get('content')
        if not isinstance(content, list):
            continue
        has_unpaired = any(
            isinstance(b, dict) and b.get('type') == 'server_tool_use'
            and b.get('id') and b['id'] not in resolved_ids
            for b in content
        )
        if not has_unpaired or _is_legit_open(i):
            continue
        kept = []
        for b in content:
            if (isinstance(b, dict) and b.get('type') == 'server_tool_use'
                    and b.get('id') and b['id'] not in resolved_ids):
                relocated.append(b)
            else:
                kept.append(b)
        msg['content'] = kept
        if not kept:
            empty_assistant_indices.append(i)

    if not relocated:
        return False

    # Drop any assistant message left empty by the extraction (an empty content list
    # is not a valid message).
    if empty_assistant_indices:
        drop = set(empty_assistant_indices)
        messages[:] = [m for k, m in enumerate(messages) if k not in drop]

    ids = [b.get('id') for b in relocated]
    logger.warning(
        f"[_relocate_orphaned_server_tool_uses] Recovering {len(relocated)} buried "
        f"web_search server_tool_use block(s) by relocating to a trailing assistant "
        f"turn so the API completes them: {ids}"
    )
    messages.append({"role": "assistant", "content": relocated})
    return True


class _SafetyNetSkip(Exception):
    """Raised when the empty-context safety-net can't resolve a conversation and should skip silently."""
    pass


def wrap_in_flight_sibling_text(text: str) -> str:
    """How a sibling request's still-unanswered user message is shown to a continuing request."""
    return (f"[The user also said: '{text}'. A separate response is already handling this. "
            f"Do not answer it here.]")


def _mark_in_flight_sibling_messages(raw_messages, request_id: str, active_requests) -> list:
    """Strip Redis metadata and wrap user text written by sibling requests that are still running.

    Requests on one conversation share its context. When THIS request continues after a tool
    result it re-reads that context and finds any sibling's user message in it; left bare, the
    model answers the sibling's question itself and drops its own task (bug 1533: the weight
    turn picked a color and never confirmed the weight). A sibling that has already finished
    is plain history (its answer is in the list) and is left alone. Only text is wrapped;
    tool_result rows are never the model's to answer.
    """
    out = []
    for msg in raw_messages:
        rid = msg.get('_request_id')
        clean = {k: v for k, v in msg.items() if k not in ('_timestamp', '_request_id', '_cancelled')}
        if (msg.get('role') == 'user' and rid and rid != request_id and rid in active_requests):
            content = clean.get('content')
            if isinstance(content, str):
                clean['content'] = wrap_in_flight_sibling_text(content)
            elif isinstance(content, list):
                clean['content'] = [
                    {**b, 'text': wrap_in_flight_sibling_text(b['text'])}
                    if isinstance(b, dict) and b.get('type') == 'text' else b
                    for b in content
                ]
        out.append(clean)
    return out


async def call_claude_api(client: AsyncAnthropic, session_id: str, stream: bool = None, conversation_id: Optional[int] = None, with_tools: bool = True, user_id: str = None, request_id: Optional[str] = None):
    """
    Standard method to call Claude API with consistent parameters.

    Always uses stream=False with tools enabled for reliability.
    This ensures tools are always available when needed.

    Returns:
    - Coroutine for complete response (non-streaming)

    conversation_id: Optional - if provided, will reload context from DB if empty
    with_tools: Whether to include tools in the request (default True)
    request_id: Pass on a continuation call (after a tool result) so user messages owned by
                sibling requests that are still in flight are marked as theirs to answer.
    """
    # Get messages from session (without internal metadata fields like _timestamp)
    # This returns new dicts, so we don't mutate the original messages in Redis
    if request_id:
        raw_messages = await get_chat_messages(session_id)
        active_requests = await get_active_requests(session_id)
        messages = _mark_in_flight_sibling_messages(raw_messages, request_id, active_requests)
    else:
        messages = await get_chat_messages_for_claude(session_id)

    # SAFETY NET: If context is empty but we have a conversation_id, try to load from database
    # This handles edge cases where Redis session might have been cleared unexpectedly
    if len(messages) == 0 and conversation_id:
        logger.warning(f"[CLAUDE_CONTEXT] Empty context for conversation {conversation_id}, attempting to reload from database")
        try:
            # Resolve legacy negative client ids to the real DB ID before querying the messages table.
            # This handles a session_conversation_id that still holds the client's negative id
            # after the conversation has been persisted under a positive id.
            resolved_conversation_id = resolve_conversation_id(conversation_id, user_id)
            if resolved_conversation_id is None:
                logger.warning(
                    f"[CLAUDE_CONTEXT] Could not resolve conversation_id={conversation_id} for user {user_id}; "
                    f"skipping DB reload"
                )
                raise _SafetyNetSkip()
            if resolved_conversation_id != conversation_id:
                logger.info(
                    f"[CLAUDE_CONTEXT] Resolved client conversation_id {conversation_id} "
                    f"-> real id {resolved_conversation_id}"
                )
            query = supabase.table("messages")\
                .select("id, content, message_sender, timestamp, cancelled, content_type, tool_content, request_id")\
                .eq("conversation_id", resolved_conversation_id)\
                .order("timestamp", desc=False)

            response = query.execute()
            db_messages = response.data if response.data else []

            redis_messages = []
            # Build messages from database
            # NOTE: With atomic writes, tool_use and tool_result are always saved together,
            # so we no longer need to skip incomplete tool_use blocks
            for msg in db_messages:
                if msg.get('cancelled'):
                    continue

                content_type = msg.get('content_type', 'text')
                tool_content = msg.get('tool_content')

                # Handle tool_use messages
                if content_type == 'tool_use' and tool_content:
                    logger.info(f"📥 DB load: tool_use, db_timestamp={msg.get('timestamp')}")
                    redis_messages.append({"role": "assistant", "content": tool_content, "_timestamp": msg.get('timestamp'), "_request_id": msg.get('request_id')})
                elif content_type == 'tool_result' and tool_content:
                    logger.info(f"📥 DB load: tool_result, db_timestamp={msg.get('timestamp')}")
                    redis_messages.append({"role": "user", "content": tool_content, "_timestamp": msg.get('timestamp'), "_request_id": msg.get('request_id')})
                # Handle regular text messages
                elif msg['message_sender'] == 'USER':
                    logger.info(f"📥 DB load: USER text, db_timestamp={msg.get('timestamp')}")
                    redis_messages.append({"role": "user", "content": msg['content'], "_timestamp": msg.get('timestamp'), "_request_id": msg.get('request_id')})
                elif msg['message_sender'] == 'ASSISTANT':
                    logger.info(f"📥 DB load: ASSISTANT text, db_timestamp={msg.get('timestamp')}")
                    redis_messages.append({"role": "assistant", "content": msg['content'], "_timestamp": msg.get('timestamp'), "_request_id": msg.get('request_id')})

            if redis_messages:
                await set_chat_messages(session_id, redis_messages)
                # Re-fetch with stripping to ensure _timestamp is removed before sending to Claude
                messages = await get_chat_messages_for_claude(session_id)
                logger.info(f"[CLAUDE_CONTEXT] Reloaded {len(redis_messages)} messages from database")
        except _SafetyNetSkip:
            pass  # Already logged above; fall through with messages = []
        except Exception as e:
            logger.error(f"[CLAUDE_CONTEXT] Failed to reload context from database: {e}")

    # Always use non-streaming mode
    stream = False

    def _deduplicate_tool_results(blocks):
        """Keep only the last tool_result per tool_use_id."""
        seen = {}
        for i, b in enumerate(blocks):
            if isinstance(b, dict) and b.get('type') == 'tool_result':
                seen[b['tool_use_id']] = i
        # Keep blocks where: not a tool_result, OR it's the last one for its tool_use_id
        return [b for i, b in enumerate(blocks)
                if not (isinstance(b, dict) and b.get('type') == 'tool_result')
                or seen.get(b.get('tool_use_id')) == i]

    # CRITICAL: Merge consecutive messages with same role (Claude API requirement)
    # When merging user messages, tool_result blocks MUST come before text blocks
    merged_messages = []
    for msg in messages:
        if not merged_messages or merged_messages[-1]['role'] != msg['role']:
            # Different role or first message - just append
            merged_messages.append(msg)
        else:
            # Same role as previous - merge content
            prev_msg = merged_messages[-1]
            prev_content = prev_msg['content']
            curr_content = msg['content']

            # Convert both to lists of content blocks
            prev_blocks = prev_content if isinstance(prev_content, list) else [{"type": "text", "text": prev_content}]
            curr_blocks = curr_content if isinstance(curr_content, list) else [{"type": "text", "text": curr_content}]

            # For user messages: tool_result blocks MUST come first, then text blocks
            if msg['role'] == 'user':
                tool_results = [b for b in prev_blocks + curr_blocks if isinstance(b, dict) and b.get('type') == 'tool_result']
                text_blocks = [b for b in prev_blocks + curr_blocks if isinstance(b, dict) and b.get('type') == 'text']
                merged_content = _deduplicate_tool_results(tool_results) + text_blocks
            else:
                # For assistant messages: text blocks first, then other blocks (server_tool_use,
                # web_search_tool_result, tool_use) in their original order
                text_blocks = [b for b in prev_blocks + curr_blocks if isinstance(b, dict) and b.get('type') == 'text']
                other_blocks = [b for b in prev_blocks + curr_blocks if isinstance(b, dict) and b.get('type') != 'text']
                merged_content = text_blocks + other_blocks

            prev_msg['content'] = merged_content

    messages = merged_messages

    # Validate: check for orphaned tool_use blocks (no matching tool_result)
    # This can happen when user messages arrive while tools are executing
    if _has_orphaned_tool_uses(messages) and conversation_id:
        logger.warning(f"[CLAUDE_CONTEXT] Orphaned tool_use detected in session {session_id}, reloading from DB to self-heal")
        reloaded = await load_validated_messages_from_db(conversation_id, session_id)
        if reloaded:
            # Re-fetch stripped messages and re-run merge logic
            messages = await get_chat_messages_for_claude(session_id)
            merged_messages = []
            for msg in messages:
                if not merged_messages or merged_messages[-1]['role'] != msg['role']:
                    merged_messages.append(msg)
                else:
                    prev_msg = merged_messages[-1]
                    prev_content = prev_msg['content']
                    curr_content = msg['content']
                    prev_blocks = prev_content if isinstance(prev_content, list) else [{"type": "text", "text": prev_content}]
                    curr_blocks = curr_content if isinstance(curr_content, list) else [{"type": "text", "text": curr_content}]
                    if msg['role'] == 'user':
                        tool_results = [b for b in prev_blocks + curr_blocks if isinstance(b, dict) and b.get('type') == 'tool_result']
                        text_blocks = [b for b in prev_blocks + curr_blocks if isinstance(b, dict) and b.get('type') == 'text']
                        merged_content = _deduplicate_tool_results(tool_results) + text_blocks
                    else:
                        text_blocks = [b for b in prev_blocks + curr_blocks if isinstance(b, dict) and b.get('type') == 'text']
                        other_blocks = [b for b in prev_blocks + curr_blocks if isinstance(b, dict) and b.get('type') != 'text']
                        merged_content = text_blocks + other_blocks
                    prev_msg['content'] = merged_content
            messages = merged_messages
            logger.info(f"[CLAUDE_CONTEXT] Self-healed: reloaded and re-merged {len(messages)} messages")
        else:
            # Fallback: insert synthetic tool_results so the API call doesn't fail
            logger.warning(f"[CLAUDE_CONTEXT] DB reload failed, inserting synthetic tool_results as fallback")
            _fix_orphaned_tool_uses(messages)
    elif _has_orphaned_tool_uses(messages):
        # No conversation_id available, use fallback
        logger.warning(f"[CLAUDE_CONTEXT] Orphaned tool_use detected but no conversation_id, inserting synthetic tool_results")
        _fix_orphaned_tool_uses(messages)

    # Recover any buried, unresolved web_search server_tool_use (its turn was closed
    # before the deferred search ran — concurrent flow or user interjection) by
    # relocating it to a trailing assistant turn. The API then resumes and completes
    # the search and returns the real result. Without this, the orphaned block 400s on
    # every replay and permanently bricks the conversation. Runs on the final outgoing
    # list, so it covers the initial request, tool-loop continuations, and retries.
    relocated_search_turn = _relocate_orphaned_server_tool_uses(messages)

    # GUARD: the context must never end on an assistant message.
    # Under concurrent requests on one conversation, a sibling request can finish and append its
    # final assistant turn to the shared (per-conversation) context while THIS request is still
    # mid tool-loop. When this request then re-reads the context to continue after its tool
    # returns, the message list ends on that sibling's assistant message, and the Claude API
    # rejects it ("does not support assistant message prefill. The conversation must end with a
    # user message."). Insert a persisted user message so the list ends on a user turn. It is
    # stored as hidden_text so it stays out of the chat UI while remaining visible to the LLM,
    # and it is a permanent part of the conversation history (DB + Redis), not a temporary patch.
    # A relocated trailing search turn legitimately ends the list on an assistant
    # message (a valid server-tool resume shape); don't append a user filler over it.
    if (messages and messages[-1].get('role') == 'assistant'
            and not relocated_search_turn):
        # Wording matters: the list now ends on a sibling's answer, and the nearest user words
        # are the sibling's question. Steer the model back to its own tool result (bug 1533).
        filler_text = ("[system: the tool result above is for your request. Later exchanges above have "
                       "already been answered. Reply only about your own task.]")
        logger.warning(
            f"[CLAUDE_CONTEXT] Context for session {session_id} ends on an assistant message "
            f"(concurrent-request lap); inserting persisted hidden_text user filler to keep the call valid"
        )
        # Persist durably to the DB (now() timestamp sorts it after the lapping sibling, so
        # reloads stay valid) and mirror it into the live Redis context so both stores agree.
        # request_id is intentionally omitted so this filler is never pulled into another
        # request's timestamp window when that request's trailing assistant text is saved.
        # Reuse the DB-chosen timestamp for the Redis mirror so both stores score the
        # filler identically; add_chat_message raises MissingTimestampError without one.
        filler_timestamp = None
        if conversation_id and user_id:
            try:
                filler_result = save_message_to_db(user_id, conversation_id, filler_text, "USER", content_type="hidden_text")
                if filler_result:
                    filler_timestamp = filler_result[3]
            except Exception as filler_err:
                logger.error(f"[CLAUDE_CONTEXT] Failed to persist hidden_text filler: {filler_err}")
        if not filler_timestamp:
            filler_timestamp = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        await add_chat_message(session_id, {"role": "user", "content": filler_text}, timestamp=filler_timestamp)
        # End THIS call's outgoing message list on the user turn.
        messages.append({"role": "user", "content": filler_text})

    # Log the conversation context being sent to Claude
    logger.info(f"[CLAUDE_CONTEXT] Sending {len(messages)} messages to Claude for session {session_id}, stream={stream}")
    for i, msg in enumerate(messages):
        role = msg.get('role', 'unknown')
        content = msg.get('content', '')
        # Truncate content for logging
        content_preview = content[:100] + "..." if len(content) > 100 else content
        logger.debug(f"[CLAUDE_CONTEXT] Message {i}: role={role}, content={content_preview}")

    # Pick the right pre-built tools list based on parent task preference
    tools_to_send = None
    if with_tools:
        if user_id and await get_parent_task_preference(user_id) == "true":
            tools_to_send = tools_parent_required
        else:
            tools_to_send = tools

    current_dt = get_current_datetime(user_id) if user_id else get_current_datetime()
    if current_dt.startswith("Error"):
        logger.warning(f"[CLAUDE_CONTEXT] get_current_datetime fallback for user={user_id}: {current_dt}")
        current_dt = get_current_datetime()

    api_params = {
        "model": "claude-sonnet-4-6",
        "max_tokens": 1000,
        # Low effort + thinking disabled keeps latency/cost matched to the prior
        # Sonnet 4.5 behavior (4.5 had no effort param and no thinking by default).
        # Drop "thinking" to let 4.6 adaptively think on harder turns (slower).
        "output_config": {"effort": "low"},
        "thinking": {"type": "disabled"},
        "messages": messages,
        "system": [
            {
                "type": "text",
                "text": CLAUDE_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"}
            },
            {
                "type": "text",
                "text": f"Current date and time (user's local timezone): {current_dt}. Use this for all relative date reasoning ('today', 'yesterday', 'tomorrow', 'this week')."
            }
        ],
        "stream": stream
    }

    # Only add tools-related params if we have tools
    if tools_to_send:
        # Web search is a server-side tool with a different schema than custom tools
        web_search_tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 3}
        all_tools = tools_to_send + [web_search_tool]
        # Cache the entire tools prefix for prompt caching
        all_tools[-1] = {**all_tools[-1], "cache_control": {"type": "ephemeral"}}
        api_params["tools"] = all_tools
        api_params["tool_choice"] = {"type": "auto"}

    return client.messages.create(**api_params)

# Allow-list of preference keys that can be set via this endpoint
ALLOWED_API_KEY_NAMES = {
    "claude_api_key",
    "asana_access_token",
    # Add other future API key names here
}

# Allow-list of general preference keys that can be set via the user preference endpoint
ALLOWED_PREFERENCE_KEYS = {
    "voice_settings",
    "user_timezone",
    "asana_workspace_preference",
    "asana_parent_task_preference",
    "contacts",
}

# Configuration for session management
SESSION_TIMEOUT_SECONDS = 900  # 15 minutes timeout for inactive sessions
CLEANUP_INTERVAL_SECONDS = 300  # Run cleanup every 5 minutes
MAX_SESSIONS_PER_USER = int(os.getenv("MAX_SESSIONS_PER_USER", "5"))  # Max concurrent sessions per user
MAX_TOTAL_SESSIONS = int(os.getenv("MAX_TOTAL_SESSIONS", "500"))  # Max total concurrent sessions
SESSION_WARNING_THRESHOLD = 0.8  # Warn when at 80% capacity

# Redis connection and managers
redis_client: Optional[redis.Redis] = None
redis_managers = None  # Will be initialized after Redis connection

# Helper functions for managing pending tool execution counter
async def increment_pending_tools(client_chat_id: str):
    """Increment the pending tool counter for a conversation"""
    if redis_client:
        key = conversation_keys.pending_tools_key(client_chat_id)
        await redis_client.incr(key)
        await redis_client.expire(key, 60)  # Auto-cleanup after 60s
        logger.debug(f"Incremented pending tools for conversation {client_chat_id}")

async def decrement_pending_tools(client_chat_id: str):
    """Decrement the pending tool counter for a conversation"""
    if redis_client:
        key = conversation_keys.pending_tools_key(client_chat_id)
        current = await redis_client.get(key)
        if current and int(current) > 0:
            await redis_client.decr(key)
            logger.debug(f"Decremented pending tools for conversation {client_chat_id}")

async def get_pending_tools_count(client_chat_id: str) -> int:
    """Get the count of pending tool executions for a conversation"""
    if redis_client:
        key = conversation_keys.pending_tools_key(client_chat_id)
        count = await redis_client.get(key)
        return int(count) if count else 0
    return 0

async def wait_for_pending_tools(client_chat_id: str, timeout_seconds: float = 5.0) -> bool:
    """
    Wait for pending tool executions to complete.
    Returns True if all tools completed, False if timeout reached.
    """
    if not client_chat_id:
        return True

    start_time = time.time()
    max_attempts = int(timeout_seconds / 0.5)

    for attempt in range(max_attempts):
        pending_count = await get_pending_tools_count(client_chat_id)
        if pending_count == 0:
            logger.info(f"All pending tools completed for conversation {client_chat_id}")
            return True

        if time.time() - start_time >= timeout_seconds:
            logger.warning(f"Timeout waiting for {pending_count} pending tools in conversation {client_chat_id}")
            return False

        logger.debug(f"Waiting for {pending_count} pending tools (attempt {attempt + 1}/{max_attempts})")
        await asyncio.sleep(0.5)

    return False

# Local-only data structures moved to LocalObjectManager in redis_managers

request_states: Dict[str, Dict[str, Any]] = {}  # Track request states locally as fallback

# Define the response model for the new GET endpoint
ASANA_ACCESS_TOKEN_PREF_NAME = "asana_access_token" # Define this constant

# Locks for thread-safe access to shared dictionaries
chat_sessions_lock = asyncio.Lock()
user_sessions_lock = asyncio.Lock()
session_timestamps_lock = asyncio.Lock()
anthropic_clients_cache_lock = asyncio.Lock()
request_states_lock = asyncio.Lock()

# Per-conversation locks for subset detection to prevent race conditions
# when multiple messages arrive concurrently for the same conversation
subset_detection_locks: Dict[int, asyncio.Lock] = {}
subset_detection_locks_lock = asyncio.Lock()


async def get_subset_detection_lock(conversation_id: int) -> asyncio.Lock:
    """Get or create a per-conversation lock for subset detection"""
    async with subset_detection_locks_lock:
        if conversation_id not in subset_detection_locks:
            subset_detection_locks[conversation_id] = asyncio.Lock()
        return subset_detection_locks[conversation_id]



async def init_redis():
    """Initialize Redis connection for pub/sub and session management"""
    global redis_client, redis_managers
    try:
        # Connect to local Redis (default port 6379)
        redis_client = await redis.from_url(
            "redis://localhost:6379",
            encoding="utf-8",
            decode_responses=True
        )
        # Test the connection
        await redis_client.ping()
        logger.info("Successfully connected to Redis for pub/sub")
        
        # Share Redis client with asana_tools for cross-worker caching
        init_redis_client(redis_client)

        # Share Redis client with tool_dedupe. REQUIRED: uvicorn runs 4 workers,
        # so recent-call state must live in Redis to be visible across processes.
        tool_dedupe.init_redis_client(redis_client)
        # Contact-import candidates/hints are per conversation and must also be
        # visible across workers.
        contact_import.init_redis_client(redis_client)

        # Initialize Redis managers for distributed session state
        redis_managers = create_managers(redis_client)
        logger.info("Initialized Redis managers for distributed session management")
        
        # Initialize the helper module with managers and empty local storage (fully on Redis now)
        local_storage = {
            "chat_sessions": {},
            "user_sessions": {},
            "session_timestamps": {},
            "request_states": request_states
        }
        locks = {
            "chat_sessions_lock": chat_sessions_lock,
            "user_sessions_lock": user_sessions_lock,
            "session_timestamps_lock": session_timestamps_lock,
            "request_states_lock": request_states_lock
        }
        set_managers_and_storage(redis_managers, local_storage, locks)
        
    except Exception as e:
        logger.warning(f"Failed to connect to Redis: {str(e)}. WebSocket broadcasting will be limited to single process.")
        redis_client = None
        redis_managers = None


async def subscribe_to_conversation(session_id: str, client_chat_id: str, websocket: WebSocket):
    """Subscribe to Redis channel for a conversation"""
    if not redis_client:
        return

    try:
        # Create a pubsub instance for this WebSocket
        pubsub = redis_client.pubsub()
        channel_name = conversation_keys.channel(client_chat_id)
        
        # Subscribe to the conversation channel
        await pubsub.subscribe(channel_name)
        
        # Store pubsub in LocalObjectManager
        if redis_managers and "local_objects" in redis_managers:
            await redis_managers["local_objects"].add_pubsub(session_id, pubsub)
        else:
            logger.warning(f"Redis managers not available, pubsub for {session_id} not stored")

        # Start listening for messages in the background and track the task
        listener_task = asyncio.create_task(redis_message_listener(session_id, pubsub, websocket))
        if redis_managers and "local_objects" in redis_managers:
            await redis_managers["local_objects"].add_listener_task(session_id, listener_task)
        else:
            # Fallback if managers not initialized (shouldn't happen in practice)
            logger.warning(f"Redis managers not available, listener task for {session_id} not tracked")
        
    except Exception as e:
        logger.error(f"Failed to subscribe session {session_id} to conversation {client_chat_id}: {str(e)}")


async def unsubscribe_from_conversation(session_id: str):
    """Unsubscribe from Redis channels"""
    # Get and remove pubsub from LocalObjectManager
    pubsub = None
    if redis_managers and "local_objects" in redis_managers:
        pubsub = await redis_managers["local_objects"].remove_pubsub(session_id)
    
    if not pubsub:
        return
    
    try:
        await pubsub.unsubscribe()
        await pubsub.close()
        logger.info(f"Session {session_id} unsubscribed from Redis channels")
    except Exception as e:
        logger.error(f"Error unsubscribing session {session_id}: {str(e)}")


async def redis_message_listener(session_id: str, pubsub: PubSub, websocket: WebSocket):
    """Listen for Redis pub/sub messages and forward to WebSocket"""
    try:
        async for message in pubsub.listen():
            if message["type"] == "message":
                try:
                    # Parse the message data
                    data = json.loads(message["data"])
                    
                    # Don't send to the originating session
                    if data.get("exclude_session") == session_id:
                        continue
                    
                    # Forward the message to this WebSocket
                    # Update activity timestamp before forwarding
                    await update_session_activity_redis(session_id)
                    
                    await websocket.send_text(json.dumps(data["payload"]))
                    logger.info(f"Forwarded Redis message to session {session_id}")
                    
                except json.JSONDecodeError:
                    logger.error(f"Invalid JSON in Redis message: {message['data']}")
                except Exception as e:
                    logger.error(f"Error forwarding message to session {session_id}: {str(e)}")
                    # Don't break on transient forwarding errors - let client retry
                    if "WebSocket" in str(e):
                        break
    except asyncio.CancelledError:
        logger.info(f"Redis listener cancelled for session {session_id}")
        raise  # Re-raise to properly propagate cancellation
    except Exception as e:
        # Check if this is just a connection close during channel switch (expected)
        if "Connection closed by server" in str(e):
            logger.info(f"Redis listener connection closed for session {session_id} (likely during channel switch)")
        else:
            logger.error(f"Redis listener error for session {session_id}: {str(e)}")
            # Only close WebSocket on unexpected Redis failures
            try:
                await websocket.close(code=1011, reason="Redis connection lost")
            except:
                pass


def set_workspace_preference_with_cache_clear(user_id, key, value):
    """Set workspace preference and invalidate the in-memory cache."""
    result = set_preference(user_id, key, value)
    clear_workspace_preference_cache(user_id)
    return result

async def set_parent_task_preference_with_cache_clear(user_id, require_parent):
    """Set parent task preference (Redis cache is updated directly on set)."""
    result = await set_parent_task_preference(user_id, require_parent)
    return result


# ========== Routing functions for consolidated tools ==========

def _route_manage_workspace_preference(args, user_id):
    """Route manage_workspace_preference to get or set based on action."""
    if args.get('action') == 'get':
        return get_workspace_preference(user_id)
    else:
        return set_workspace_preference_with_cache_clear(user_id, 'asana_workspace_preference', args.get('workspace_gid'))


async def _route_manage_parent_task_preference(args, user_id):
    """Route manage_parent_task_preference to get or set based on action."""
    if args.get('action') == 'get':
        return await get_parent_task_preference(user_id)
    else:
        return await set_parent_task_preference_with_cache_clear(user_id, args.get('require_parent'))


def _route_manage_music_app_preference(args, user_id):
    """Route manage_music_app_preference to get or set based on action."""
    if args.get('action') == 'get':
        return get_music_app_preference(user_id)
    else:
        return set_music_app_preference(user_id, args.get('music_app'))


def _route_get_info(args, user_id):
    """Route get_info to get_app_info or get_user_data based on type."""
    if args.get('type') == 'app':
        return get_app_info(user_id)
    else:
        return get_user_data(user_id)


async def _route_agent_app_control(args, user_id, kwargs):
    """Route agent_app_control to launch or close based on action."""
    if args.get('action') == 'launch':
        return await agent_launch_app(
            args.get('app_name'), user_id,
            kwargs.get('websocket'), kwargs.get('tool_result_handler'), kwargs.get('conversation_id')
        )
    else:
        return await agent_close_other_app(
            args.get('app_name'), user_id,
            kwargs.get('websocket'), kwargs.get('tool_result_handler'), kwargs.get('conversation_id')
        )


# Fields an edit may change, and fields that only make sense when creating an event.
_CALENDAR_EDIT_CHANGE_FIELDS = ('title', 'begin_time', 'end_time', 'description', 'location',
                                'attendees', 'remove_attendees')
_CALENDAR_CREATE_ONLY_FIELDS = ('all_day', 'recurrence', 'availability', 'access_level', 'timezone')


def _validate_agent_calendar_event(args):
    """Per-action validation for agent_calendar_event. The schema only requires
    `action`, because an edit carries an event id and just the fields that change,
    while draft/save need a title and a start time."""
    action = args.get('action')
    if not action:
        return {"error": "action is required."}
    if action != 'edit':
        if not args.get('title'):
            return {"error": "title is required."}
        if not args.get('begin_time'):
            return {"error": "begin_time is required."}
        return None

    if args.get('event_id') is None:
        return {"error": "event_id is required for edit. Call agent_get_calendar_events first."}
    if not args.get('occurrence_start'):
        return {"error": "occurrence_start is required for edit."}
    if args.get('scope') is not None and args.get('scope') not in ('occurrence', 'series'):
        return {"error": "scope must be 'occurrence' or 'series'."}
    # A defaulted false/empty value is not an attempt to change the field.
    for field in _CALENDAR_CREATE_ONLY_FIELDS:
        if args.get(field) not in (None, False, ""):
            return {"error": f"{field} cannot be changed by edit."}
    # An empty title is a defaulted argument, not a request to leave the event unnamed.
    if isinstance(args.get('title'), str) and not args['title'].strip():
        return {"error": "title cannot be empty."}
    if not any(args.get(field) not in (None, "") for field in _CALENDAR_EDIT_CHANGE_FIELDS):
        return {"error": "edit needs at least one field to change."}
    return None


async def _route_agent_calendar_event(args, user_id, kwargs):
    """Route agent_calendar_event to draft, save or edit based on action."""
    if args.get('action') == 'edit':
        return await agent_edit_calendar_event(
            args.get('event_id'), args.get('occurrence_start'), args.get('scope'),
            args.get('title'), args.get('begin_time'), args.get('end_time'),
            args.get('description'), args.get('location'),
            args.get('attendees'), args.get('remove_attendees'),
            user_id, kwargs.get('websocket'), kwargs.get('tool_result_handler'), kwargs.get('conversation_id')
        )
    if args.get('action') == 'draft':
        return await agent_draft_calendar_event(
            args.get('title'), args.get('begin_time'), args.get('end_time'),
            args.get('description'), args.get('location'), args.get('all_day', False),
            args.get('attendees'), args.get('recurrence'), args.get('availability'),
            args.get('access_level'), args.get('timezone'),
            user_id, kwargs.get('websocket'), kwargs.get('tool_result_handler'), kwargs.get('conversation_id')
        )
    else:
        return await agent_save_calendar_event(
            args.get('title'), args.get('begin_time'), args.get('end_time'),
            args.get('description'), args.get('location'), args.get('all_day', False),
            args.get('attendees'), args.get('recurrence'), args.get('availability'),
            args.get('access_level'), args.get('timezone'),
            user_id, kwargs.get('websocket'), kwargs.get('tool_result_handler'), kwargs.get('conversation_id')
        )


async def _route_agent_select_chat(args, user_id, kwargs):
    """Route agent_select_chat to WhatsApp or SMS based on app."""
    ws = kwargs.get('websocket')
    trh = kwargs.get('tool_result_handler')
    cid = kwargs.get('conversation_id')
    if args.get('app') == 'whatsapp':
        return await agent_whatsapp_select_chat(args.get('contact_name'), user_id, ws, trh, cid)
    else:
        return await agent_sms_select_chat(args.get('contact_name'), user_id, ws, trh, cid)


# Names the model may use for the two apps that have their own draft/send flows. Anything else is
# a generic app. Without these, "messages" with a contact_name would take the generic flow, which
# ignores contact_name and drafts in whichever conversation the app happens to show.
_MESSAGING_FLOW_BY_APP_NAME = {
    "whatsapp": "whatsapp", "whats app": "whatsapp",
    "sms": "sms", "text": "sms", "texts": "sms", "text message": "sms", "text messages": "sms",
    "messages": "sms", "google messages": "sms",
}


def _messaging_flow(app_name):
    """'whatsapp', 'sms', or None for a generic app (or no app)."""
    return _MESSAGING_FLOW_BY_APP_NAME.get(" ".join((app_name or "").lower().split()))


async def _route_agent_draft_message(args, user_id, kwargs):
    """Route agent_draft_message to WhatsApp, SMS, or the generic handler based on app."""
    ws = kwargs.get('websocket')
    trh = kwargs.get('tool_result_handler')
    cid = kwargs.get('conversation_id')
    app_name = (args.get('app') or '').strip()
    app = _messaging_flow(app_name)
    if app == 'whatsapp':
        return await agent_whatsapp_draft_message(
            args.get('message'), args.get('contact_name'), user_id, ws, trh, cid, args.get('previous_text')
        )
    if app == 'sms':
        return await agent_sms_draft_message(
            args.get('message'), args.get('contact_name'), user_id, ws, trh, cid, args.get('previous_text')
        )
    # Generic path: forward to the device's executeDraftMessage handler. The device drafts in
    # the named app (opening it first), or with no app in whatever app is in front; it does not
    # navigate to a chat. The device reports where the draft landed as drafted_in_app.
    params = {"message": args.get('message')}
    if args.get('previous_text'):
        params['previous_text'] = args.get('previous_text')
    if app_name:
        params['app'] = app_name
    # Same wait as a WhatsApp draft that has to open its app first.
    return await _send_tool_and_wait(
        "agent_draft_message", params, user_id, ws, trh, cid, timeout=25.0
    )


async def _route_agent_send_message(args, user_id, kwargs):
    """Route agent_send_message to WhatsApp, SMS, or the generic handler based on app."""
    ws = kwargs.get('websocket')
    trh = kwargs.get('tool_result_handler')
    cid = kwargs.get('conversation_id')
    app = _messaging_flow(args.get('app'))
    if app == 'whatsapp':
        return await agent_whatsapp_send_message(args.get('message'), user_id, ws, trh, cid)
    if app == 'sms':
        return await agent_sms_send_message(args.get('message'), user_id, ws, trh, cid)
    # Generic path: the device sends in the app and chat the draft was made in (its own record),
    # bringing that app back to the front first, so no app is passed. Longer wait than before
    # because of that app switch.
    return await _send_tool_and_wait(
        "agent_send_message", {}, user_id, ws, trh, cid, timeout=15.0
    )


async def _route_agent_youtube_music(args, user_id, kwargs):
    """Route agent_youtube_music to play, queue, or play_next based on action."""
    ws = kwargs.get('websocket')
    trh = kwargs.get('tool_result_handler')
    cid = kwargs.get('conversation_id')
    action = args.get('action')
    if action == 'play':
        return await agent_play_youtube_music(
            args.get('query'), args.get('content_type'), user_id, ws, trh, cid
        )
    elif action == 'play_next':
        return await agent_play_next_youtube_music(args.get('query'), user_id, ws, trh, cid)
    else:
        return await agent_queue_youtube_music(args.get('query'), user_id, ws, trh, cid)


# Tool registry that maps tool names to their configuration
TOOL_REGISTRY = {
    "get_asana_workspaces": {
        "function_name": "get_asana_workspaces",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "get_asana_tasks": {
        "function_name": "get_asana_tasks", 
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id, args.get('start_date'), args.get('end_date'), args.get('assignee_email')),
        "validation": None
    },
    "get_asana_sections": {
        "function_name": "get_asana_sections",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "get_current_date": {
        "function_name": "get_current_date",
        "requires_auth": False,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "get_current_datetime": {
        "function_name": "get_current_datetime",
        "requires_auth": False,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "get_parent_tasks": {
        "function_name": "get_parent_tasks",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "get_new_asana_task_id": {
        "function_name": "get_new_asana_task_id",
        "requires_auth": True,
        "is_async": True,
        "args_mapping": lambda args, user_id: (
            user_id,
            args.get('name'),
            args.get('due_date'),
            args.get('notes'),
            args.get('parent_task_gid'),
            args.get('assignee_email'),
            args.get('is_parent_task', False),
            args.get('section')
        ),
        "validation": lambda args: {"error": "Task name is required."} if not args.get('name') else None
    },
    # Consolidated preference tools (route to existing functions based on action)
    "manage_workspace_preference": {
        "function_name": "_route_manage_workspace_preference",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (args, user_id),
        "validation": lambda args: (
            {"error": "action is required."} if not args.get('action') else
            {"error": "workspace_gid is required for 'set' action."} if args.get('action') == 'set' and not args.get('workspace_gid') else
            None
        )
    },
    # Keep old entries for backward compatibility (not sent to Claude, but Android may reference them)
    "set_workspace_preference": {
        "function_name": "set_workspace_preference_with_cache_clear",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id, 'asana_workspace_preference', args.get('workspace_gid')),
        "validation": lambda args: ValueError("Workspace GID is required for set_workspace_preference") if not args.get('workspace_gid') else None
    },
    "get_workspace_preference": {
        "function_name": "get_workspace_preference",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "manage_parent_task_preference": {
        "function_name": "_route_manage_parent_task_preference",
        "requires_auth": True,
        "is_async": True,
        "args_mapping": lambda args, user_id: (args, user_id),
        "validation": lambda args: (
            {"error": "action is required."} if not args.get('action') else
            {"error": "require_parent is required for 'set' action."} if args.get('action') == 'set' and args.get('require_parent') is None else
            None
        )
    },
    "get_parent_task_preference": {
        "function_name": "get_parent_task_preference",
        "requires_auth": True,
        "is_async": True,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "set_parent_task_preference": {
        "function_name": "set_parent_task_preference_with_cache_clear",
        "requires_auth": True,
        "is_async": True,
        "args_mapping": lambda args, user_id: (user_id, args.get('require_parent')),
        "validation": lambda args: {"error": "require_parent is required."} if args.get('require_parent') is None else None
    },
    "update_asana_task": {
        "function_name": "update_asana_task",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (
            user_id,
            args.get('task_gid'),
            args.get('name'),
            args.get('due_date'),
            args.get('notes'),
            args.get('completed'),
            args.get('parent_gid'),
            args.get('section')
        ),
        "validation": lambda args: (
            {"error": "Task GID is required."} if not args.get('task_gid') else None
        )
    },
    "delete_asana_task": {
        "function_name": "delete_asana_task",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id, args.get('task_gid')),
        "validation": lambda args: {"error": "Task GID is required."} if not args.get('task_gid') else None
    },
    "get_info": {
        "function_name": "_route_get_info",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (args, user_id),
        "validation": lambda args: {"error": "type is required."} if not args.get('type') else None
    },
    # Keep old entries for backward compatibility
    "get_app_info": {
        "function_name": "get_app_info",
        "requires_auth": False,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "get_user_data": {
        "function_name": "get_user_data",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "agent_app_control": {
        "function_name": "_route_agent_app_control",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (args, user_id, kwargs),
        "validation": lambda args: (
            {"error": "action is required."} if not args.get('action') else
            {"error": "app_name is required."} if not args.get('app_name') else
            None
        )
    },
    # Keep old entries for backward compatibility
    "agent_launch_app": {
        "function_name": "agent_launch_app",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('app_name'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "App name is required."} if not args.get('app_name') else None
    },
    # Unified messaging tools (route to WA or SMS based on app param)
    "agent_select_chat": {
        "function_name": "_route_agent_select_chat",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (args, user_id, kwargs),
        "validation": lambda args: (
            {"error": "app is required."} if not args.get('app') else
            {"error": "contact_name is required."} if not args.get('contact_name') else
            None
        )
    },
    "agent_draft_message": {
        "function_name": "_route_agent_draft_message",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (args, user_id, kwargs),
        "validation": lambda args: (
            {"error": "message is required."} if not args.get('message') else
            {"error": "contact_name is required when app is 'whatsapp' or 'sms'."} if args.get('app') in ('whatsapp', 'sms') and not args.get('contact_name') else
            None
        )
    },
    "agent_send_message": {
        "function_name": "_route_agent_send_message",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (args, user_id, kwargs),
        "validation": lambda args: (
            {"error": "message is required."} if not args.get('message') else
            None
        )
    },
    # Keep old entries for backward compatibility
    "agent_whatsapp_select_chat": {
        "function_name": "agent_whatsapp_select_chat",
        "requires_auth": False,
        "is_async": True,  # Mark this as an async tool
        "needs_websocket": True,  # This tool needs WebSocket context
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('chat_name'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Chat name is required."} if not args.get('chat_name') else None
    },
    "agent_whatsapp_send_message": {
        "function_name": "agent_whatsapp_send_message",
        "requires_auth": False,
        "is_async": True,  # Mark this as an async tool
        "needs_websocket": True,  # This tool needs WebSocket context
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('message'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Message is required."} if not args.get('message') else None
    },
    "agent_whatsapp_draft_message": {
        "function_name": "agent_whatsapp_draft_message",
        "requires_auth": False,
        "is_async": True,  # Mark this as an async tool
        "needs_websocket": True,  # This tool needs WebSocket context
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('message'),
            args.get('chat_name'),  # Required: recipient name/phone number
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id'),
            args.get('previous_text')
        ),
        "validation": lambda args: {"error": "Message is required."} if not args.get('message') else ({"error": "chat_name is required."} if not args.get('chat_name') else None)
    },
    "agent_sms_select_chat": {
        "function_name": "agent_sms_select_chat",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('contact_name'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Contact name is required."} if not args.get('contact_name') else None
    },
    "agent_sms_draft_message": {
        "function_name": "agent_sms_draft_message",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('message'),
            args.get('contact_name'),  # Required: recipient name/phone number
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id'),
            args.get('previous_text')
        ),
        "validation": lambda args: {"error": "Message is required."} if not args.get('message') else ({"error": "contact_name is required."} if not args.get('contact_name') else None)
    },
    "agent_sms_send_message": {
        "function_name": "agent_sms_send_message",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('message'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Message is required."} if not args.get('message') else None
    },
    "agent_dismiss_draft": {
        "function_name": "agent_dismiss_draft",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: None
    },
    "agent_disable_continuous_listening": {
        "function_name": "agent_disable_continuous_listening",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_set_tts_enabled": {
        "function_name": "agent_set_tts_enabled",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('enabled'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "enabled parameter is required."} if args.get('enabled') is None else None
    },
    "agent_close_app": {
        "function_name": "agent_close_app",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_open_app": {
        "function_name": "agent_open_app",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_close_other_app": {
        "function_name": "agent_close_other_app",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('app_name'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "app_name is required."} if not args.get('app_name') else None
    },
    # ========== Device Control Tools (direct intents/APIs) ==========
    "agent_set_alarm": {
        "function_name": "agent_set_alarm",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('hour'),
            args.get('minute'),
            args.get('label'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "hour is required."} if args.get('hour') is None else ({"error": "minute is required."} if args.get('minute') is None else None)
    },
    "agent_set_timer": {
        "function_name": "agent_set_timer",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('seconds'),
            args.get('label'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "seconds is required."} if args.get('seconds') is None else None
    },
    "agent_dismiss_alarm": {
        "function_name": "agent_dismiss_alarm",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_dismiss_timer": {
        "function_name": "agent_dismiss_timer",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_dismiss_amdroid_alarm": {
        "function_name": "agent_dismiss_amdroid_alarm",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_stop_ringing": {
        "function_name": "agent_stop_ringing",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_snooze_rage_shake": {
        "function_name": "agent_snooze_rage_shake",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('mode') or 'snooze',
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: (
            {"error": f"mode must be one of {list(RAGE_SHAKE_MODES)}."}
            if (args.get('mode') or 'snooze') not in RAGE_SHAKE_MODES else None
        )
    },
    "agent_submit_bug_report": {
        "function_name": "agent_submit_bug_report",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('message'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "message is required."} if not args.get('message') else None
    },
    "agent_get_next_alarm": {
        "function_name": "agent_get_next_alarm",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_delete_alarm": {
        "function_name": "agent_delete_alarm",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('hour'),
            args.get('minute'),
            args.get('label'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "hour is required."} if args.get('hour') is None else ({"error": "minute is required."} if args.get('minute') is None else None)
    },
    "agent_toggle_flashlight": {
        "function_name": "agent_toggle_flashlight",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('turn_on'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "turn_on is required."} if args.get('turn_on') is None else None
    },
    "agent_calendar_event": {
        "function_name": "_route_agent_calendar_event",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (args, user_id, kwargs),
        "validation": _validate_agent_calendar_event
    },
    "agent_get_calendar_events": {
        "function_name": "agent_get_calendar_events",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('start_time'),
            args.get('end_time'),
            args.get('query'),
            args.get('max_results'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    # Keep old entries for backward compatibility
    "agent_draft_calendar_event": {
        "function_name": "agent_draft_calendar_event",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('title'),
            args.get('begin_time'),
            args.get('end_time'),
            args.get('description'),
            args.get('location'),
            args.get('all_day', False),
            args.get('attendees'),
            args.get('recurrence'),
            args.get('availability'),
            args.get('access_level'),
            args.get('timezone'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "title is required."} if not args.get('title') else ({"error": "begin_time is required."} if not args.get('begin_time') else None)
    },
    "agent_save_calendar_event": {
        "function_name": "agent_save_calendar_event",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('title'),
            args.get('begin_time'),
            args.get('end_time'),
            args.get('description'),
            args.get('location'),
            args.get('all_day', False),
            args.get('attendees'),
            args.get('recurrence'),
            args.get('availability'),
            args.get('access_level'),
            args.get('timezone'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "title is required."} if not args.get('title') else ({"error": "begin_time is required."} if not args.get('begin_time') else None)
    },
    "agent_dial_phone_number": {
        "function_name": "agent_dial_phone_number",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('phone_number'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "phone_number is required."} if not args.get('phone_number') else None
    },
    "agent_press_call_button": {
        "function_name": "agent_press_call_button",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('expected_number'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: None
    },
    "agent_set_volume": {
        "function_name": "agent_set_volume",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('volume_level'),
            args.get('stream', 'music'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "volume_level is required."} if args.get('volume_level') is None else None
    },
    "agent_youtube_music": {
        "function_name": "_route_agent_youtube_music",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (args, user_id, kwargs),
        "validation": lambda args: (
            {"error": "action is required."} if not args.get('action') else
            {"error": "query is required."} if not args.get('query') else
            None
        )
    },
    # Keep old entries for backward compatibility
    "agent_play_youtube_music": {
        "function_name": "agent_play_youtube_music",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('query'),
            args.get('content_type'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Query is required."} if not args.get('query') else None
    },
    "agent_queue_youtube_music": {
        "function_name": "agent_queue_youtube_music",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('query'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Query is required."} if not args.get('query') else None
    },
    "agent_play_next_youtube_music": {
        "function_name": "agent_play_next_youtube_music",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('query'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Query is required."} if not args.get('query') else None
    },
    "agent_pause_youtube_music": {
        "function_name": "agent_pause_youtube_music",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "manage_music_app_preference": {
        "function_name": "_route_manage_music_app_preference",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (args, user_id),
        "validation": lambda args: (
            {"error": "action is required."} if not args.get('action') else
            {"error": "music_app is required for 'set' action."} if args.get('action') == 'set' and not args.get('music_app') else
            None
        )
    },
    # Keep old entries for backward compatibility
    "get_music_app_preference": {
        "function_name": "get_music_app_preference",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "set_music_app_preference": {
        "function_name": "set_music_app_preference",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id, args.get('music_app')),
        "validation": lambda args: {"error": "music_app parameter is required."} if not args.get('music_app') else None
    },
    "set_user_timezone": {
        "function_name": "set_user_timezone",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id, args.get('timezone')),
        "validation": lambda args: {"error": "timezone parameter is required."} if not args.get('timezone') else None
    },
    "agent_search_google_maps_location": {
        "function_name": "agent_search_google_maps_location",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('address_keyword'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Address keyword is required."} if not args.get('address_keyword') else None
    },
    "agent_search_google_maps_phrase": {
        "function_name": "agent_search_google_maps_phrase",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('search_phrase'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: {"error": "Search phrase is required."} if not args.get('search_phrase') else None
    },
    "agent_get_google_maps_directions": {
        "function_name": "agent_get_google_maps_directions",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('mode'),
            args.get('search'),
            args.get('position'),
            args.get('fragment'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_recenter_google_maps": {
        "function_name": "agent_recenter_google_maps",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_fullscreen_google_maps": {
        "function_name": "agent_fullscreen_google_maps",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_select_location_from_list": {
        "function_name": "agent_select_location_from_list",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('position'),
            args.get('fragment'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "pick_random_color": {
        "function_name": "pick_random_color",
        "requires_auth": False,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "save_location": {
        "function_name": "save_location",
        "requires_auth": True,
        "is_async": True,
        "args_mapping": lambda args, user_id: (
            args.get('location_name'),
            args.get('location_type'),
            user_id
        ),
        "validation": lambda args: (
            {"error": "location_name is required."} if not args.get('location_name') else
            {"error": "location_type is required."} if not args.get('location_type') else
            None
        )
    },
    "get_weather": {
        "function_name": "get_weather",
        "requires_auth": True,
        "is_async": True,
        "args_mapping": lambda args, user_id: (
            args.get('days_ahead', 0),
            user_id,
            args.get('location'),  # None if not provided, which will default to 'weather_default'
            args.get('temperature_units')  # None if not provided, will use saved preference or default to 'us'
        ),
        "validation": lambda args: (
            {"error": "days_ahead must be a number."} if args.get('days_ahead') is not None and not isinstance(args.get('days_ahead'), int) else
            {"error": "temperature_units must be 'us' or 'si'."} if args.get('temperature_units') is not None and args.get('temperature_units') not in ['us', 'si'] else
            None
        )
    },
    "set_temperature_units": {
        "function_name": "set_temperature_units",
        "requires_auth": True,
        "is_async": True,
        "args_mapping": lambda args, user_id: (
            args.get('unit'),
            user_id
        ),
        "validation": lambda args: (
            {"error": "unit is required."} if not args.get('unit') else
            {"error": "unit must be 'us' or 'si'."} if args.get('unit') not in ['us', 'si'] else
            None
        )
    },
    "cancel_pending_screen_tools": {
        "function_name": "cancel_pending_screen_tools",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "uses_kwargs": True,  # This tool takes **kwargs
        "args_mapping": lambda args, user_id, **kwargs: {
            "session_id": kwargs.get("session_id"),
            "user_id": user_id,
            "websocket": kwargs.get("websocket"),
            "conversation_id": kwargs.get("conversation_id")
        },
        "validation": None
    },
    "agent_log_health_data": {
        "function_name": "agent_log_health_data",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('data_type'),
            args.get('value'),
            args.get('date'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id'),
        ),
        "validation": lambda args: (
            {"error": "data_type is required."} if not args.get('data_type')
            else {"error": "data_type must be 'calories' or 'weight'."} if args.get('data_type') not in ("calories", "weight")
            else {"error": "value is required."} if args.get('value') is None
            else None
        ),
    },
    "agent_open_health_app_settings": {
        "function_name": "agent_open_health_app_settings",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id'),
        ),
        "validation": lambda args: None,
    },
    "add_contact_preference": {
        "function_name": "add_contact_preference",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (
            user_id,
            args.get('nickname'),  # Optional - defaults to real_name if not provided
            args.get('real_name'),
            args.get('preferred_app'),
            args.get('phone_number'),
            args.get('phone_label'),
            args.get('email'),
            args.get('email_label'),
            args.get('address'),
            args.get('address_label')
        ),
        "validation": lambda args: (
            {"error": "real_name is required."} if not args.get('real_name') else
            {"error": "preferred_app must be 'whatsapp' or 'sms'."} if args.get('preferred_app') not in ['whatsapp', 'sms'] else
            None
        )
    },
    "get_contact_preference": {
        "function_name": "get_contact_preference",
        "requires_auth": True,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            args.get('name'),
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id'),
            args.get('needed_fields'),
            kwargs.get('tracking_conversation_id'),
        ),
        "validation": lambda args: {"error": "name is required."} if not args.get('name') else None
    },
    "import_contact": {
        "function_name": "import_contact",
        "requires_auth": True,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            args.get('candidate_id'),
            args.get('preferred_app'),
            args.get('nicknames'),
            bool(args.get('never_ask_again')),
            kwargs.get('tracking_conversation_id') or kwargs.get('conversation_id'),
        ),
        "validation": lambda args: (
            {"error": "candidate_id is required."} if not args.get('candidate_id') else
            {"error": "preferred_app must be 'whatsapp' or 'sms' unless never_ask_again is true."}
            if not args.get('never_ask_again') and args.get('preferred_app') not in ['whatsapp', 'sms'] else
            None
        )
    },
    "list_contact_preferences": {
        "function_name": "list_contact_preferences",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id,),
        "validation": None
    },
    "remove_contact_preference": {
        "function_name": "remove_contact_preference",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id, args.get('name')),
        "validation": lambda args: {"error": "name is required."} if not args.get('name') else None
    },
    "add_contact_nickname": {
        "function_name": "add_contact_nickname",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id, args.get('name'), args.get('new_nickname')),
        "validation": lambda args: (
            {"error": "name is required."} if not args.get('name') else
            {"error": "new_nickname is required."} if not args.get('new_nickname') else
            None
        )
    },
    "remove_contact_nickname": {
        "function_name": "remove_contact_nickname",
        "requires_auth": True,
        "args_mapping": lambda args, user_id: (user_id, args.get('nickname')),
        "validation": lambda args: {"error": "nickname is required."} if not args.get('nickname') else None
    },
    "agent_press_back": {
        "function_name": "agent_press_back",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_get_ui": {
        "function_name": "agent_get_ui",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('scope', 'interactable'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": None
    },
    "agent_peek_app": {
        "function_name": "agent_peek_app",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('app_name'),
            args.get('scope', 'full'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: (
            {"error": "app_name is required."} if args.get('app_name') is None else None
        )
    },
    "agent_click": {
        "function_name": "agent_click",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('element_id'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: (
            {"error": "element_id is required."} if args.get('element_id') is None else None
        )
    },
    "agent_insert_text": {
        "function_name": "agent_insert_text",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('text'),
            args.get('element_id'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: (
            {"error": "text is required."} if args.get('text') is None else None
        )
    },
    "agent_scroll": {
        "function_name": "agent_scroll",
        "requires_auth": False,
        "is_async": True,
        "needs_websocket": True,
        "args_mapping": lambda args, user_id, **kwargs: (
            args.get('direction'),
            args.get('element_id'),
            args.get('until_text'),
            user_id,
            kwargs.get('websocket'),
            kwargs.get('tool_result_handler'),
            kwargs.get('conversation_id')
        ),
        "validation": lambda args: (
            None if args.get('direction') in ("down", "up", "left", "right")
            else {"error": "direction must be one of down, up, left, right."}
        )
    }
}

async def execute_tool(tool_name, tool_args, user_id: Optional[str] = None, **context):
    """Execute a tool using the tool registry
    
    Args:
        tool_name: Name of the tool to execute
        tool_args: Arguments for the tool
        user_id: User ID if authenticated
        **context: Additional context (websocket, tool_result_handler, conversation_id, etc.)
    """
    logger.info(f"Executing tool: {tool_name} with args: {tool_args} for user_id: {user_id}")
    
    # Check if tool exists
    if tool_name not in TOOL_REGISTRY:
        logger.error(f"Unknown tool requested: {tool_name}")
        raise ValueError(f"Unknown tool: {tool_name}")
    
    tool_config = TOOL_REGISTRY[tool_name]
    
    # Check authentication requirements
    if tool_config["requires_auth"] and not user_id:
        return {"error": f"User authentication required for tool: {tool_name}"}
    
    # Run validation if present
    if tool_config["validation"]:
        try:
            validation_result = tool_config["validation"](tool_args)
            
            if validation_result:
                if isinstance(validation_result, Exception):
                    logger.error(f"Validation failed for {tool_name}: {str(validation_result)}")
                    raise validation_result
                else:
                    return validation_result  # Return error dict
        except Exception as e:
            logger.error(f"Validation error for {tool_name}: {str(e)}")
            raise e
    
    # Get function arguments using the mapping
    try:
        # Check if this tool needs WebSocket context
        if tool_config.get("needs_websocket", False):
            # Pass additional context to the args mapping
            func_args = tool_config["args_mapping"](tool_args, user_id, **context)
        else:
            # Legacy tools don't need extra context
            func_args = tool_config["args_mapping"](tool_args, user_id)
        
        # Get the actual function using globals() for easy mocking
        function_name = tool_config["function_name"]
        if function_name in globals():
            func = globals()[function_name]
        else:
            raise ValueError(f"Function {function_name} not found")
        
        # Check if this is an async tool
        if tool_config.get("is_async", False):
            # For async tools, await the result
            import asyncio
            if asyncio.iscoroutinefunction(func):
                # Check if tool uses kwargs instead of positional args
                if tool_config.get("uses_kwargs", False):
                    return await func(**func_args)
                else:
                    return await func(*func_args)
            else:
                logger.error(f"Tool {tool_name} marked as async but function is not async")
                raise ValueError(f"Tool {tool_name} misconfigured: marked as async but function is not async")
        else:
            # For sync tools, call normally
            if tool_config.get("uses_kwargs", False):
                return func(**func_args)
            else:
                return func(*func_args)
        
    except Exception as e:
        logger.error(f"Error executing tool {tool_name}: {str(e)}")
        raise e


async def _execute_tool_observed(tool_name, tool_args, user_id: Optional[str] = None, **context):
    """execute_tool plus contact-import observation.

    This is the executor the screen-agent queue runs, both for immediate and
    deferred (queued) tools, so a send that was queued behind another tool still
    gets its suggest_import hint. Tracking is keyed on the real conversation id;
    `conversation_id` may be the client's legacy negative id (or None) on a chat's first turn.
    """
    result = await execute_tool(tool_name, tool_args, user_id, **context)
    result = add_redraft_reminder(tool_name, result)
    tracking_id = context.get("tracking_conversation_id") or context.get("conversation_id")
    return await contact_import.observe(tool_name, tool_args, user_id, tracking_id, result)


async def execute_tool_with_queue(tool_name, tool_args, user_id: Optional[str] = None,
                                  request_id: Optional[str] = None, **context):
    """
    Execute a tool, routing screen agent tools through the queue.

    Screen agent tools (those that operate on the device screen) are queued
    to ensure only one executes at a time per device. Other tools are
    executed directly.

    Args:
        tool_name: Name of the tool to execute
        tool_args: Arguments for the tool
        user_id: User ID if authenticated
        **context: Additional context (websocket, tool_result_handler, conversation_id, session_id, device_id, etc.)
    """
    # ===== Pre-execution send confirmation gate =====
    # A send with no user message after the draft overlay appeared is never
    # legitimate (bug 1543: draft and send in the same turn). Checked against the
    # conversation as the model sees it; degrades open if history is unavailable.
    if tool_name in send_gate.SEND_TOOLS and context.get("session_id"):
        try:
            history = await get_chat_messages_for_claude(context["session_id"])
            if not send_gate.send_is_confirmed(history):
                logger.warning(
                    f"Send gate refused {tool_name} for request {request_id}: "
                    f"no user message since the last draft overlay"
                )
                return send_gate.build_refusal(tool_name)
        except Exception as e:
            logger.warning(f"Send gate could not read history for {tool_name}, allowing: {e}")

    # ===== Pre-execution duplicate guard =====
    # Concurrent requests in one conversation run independent agent loops and can
    # each decide on the same mutation before either result exists in shared
    # context. The model decides on stale context; we re-check here, where the
    # earlier call's result is already committed. See tool_dedupe for rationale.
    confirmed = False
    if tool_dedupe.is_guarded(tool_name):
        confirmed = bool(tool_args.get("confirm_duplicate"))
        # Never forward the guard flag to the tool function itself.
        tool_args = {k: v for k, v in tool_args.items() if k != "confirm_duplicate"}
        # confirm_duplicate gets past the calls a warning has already shown,
        # but not past one that landed since: that is two concurrent requests
        # each confirming the same repeat. Confirming again then runs.
        recent = await tool_dedupe.find_recent_similar(
            tool_name, tool_args, user_id, confirmed=confirmed)
        if recent:
            logger.info(
                f"Duplicate guard triggered for {tool_name}"
                f"{' despite confirm_duplicate' if confirmed else ''}: similar "
                f"{'confirmed ' if recent.get('confirmed') else ''}call from "
                f"request {recent.get('request_id')} at {recent.get('ts')}"
            )
            return tool_dedupe.build_duplicate_warning(tool_name, recent, time.time())
        if confirmed:
            logger.info(f"Duplicate guard bypassed by confirm_duplicate for {tool_name}")

    # Check if this is a screen agent tool that needs queuing
    if screen_agent_queue.is_screen_agent_tool(tool_name):
        device_id = context.get("device_id")
        if not device_id:
            logger.warning(f"Screen agent tool {tool_name} called without device_id, returning error")
            return {
                "error": "device_id is required for screen agent tools. Please update your client.",
                "success": False
            }

        # A tool that has to wait behind another hands back a placeholder now; its real result
        # comes through on_result, possibly on another turn's task, so pin this call's ids here.
        from tool_result_handler import _current_tool_use_id
        tool_use_id = _current_tool_use_id.get()

        async def on_result(queued_result):
            await apply_queued_tool_result(tool_name, tool_args, user_id, request_id, confirmed,
                                           context, tool_use_id, queued_result)

        # Route through queue using device_id
        result = await screen_agent_queue.enqueue(
            device_id=device_id,
            tool_name=tool_name,
            tool_args=tool_args,
            context={"user_id": user_id, **context},
            on_result=on_result
        )
        if result == PENDING_RESULT:
            # Not run yet: nothing to record in the duplicate guard until on_result.
            return result
    else:
        # Non-screen agent tools execute directly
        result = await execute_tool(tool_name, tool_args, user_id, **context)

    if tool_dedupe.is_device_timeout(result):
        return await _handle_device_timeout(tool_name, tool_args, user_id, request_id, result, context)

    await tool_dedupe.record_call(tool_name, tool_args, user_id, result, request_id,
                                  confirmed=confirmed)
    return result


async def _handle_device_timeout(tool_name, tool_args, user_id, request_id, result, context,
                                 tool_use_id=None):
    """The server stopped waiting, but the phone may still finish and report.

    Remember enough to apply that late result (apply_late_tool_result). For a
    guarded tool, also record the call as "outcome unknown" so a retry is held
    by the duplicate guard, and tell the model not to retry on its own.

    `tool_use_id` is for a caller outside the asking turn's task (a queued tool);
    otherwise it is read from the turn's context.
    """
    # The device request id is plumbing for the late result, not for the model.
    result = dict(result)
    device_request_id = result.pop("request_id", None)
    if device_request_id:
        tool_result_handler.attach_late_context(device_request_id, {
            "tool_name": tool_name,
            "user_id": user_id,
            "conversation_id": context.get("tracking_conversation_id") or context.get("conversation_id"),
        })
    # The screen queue runs the next tool before handing back this timeout, so the real result may
    # have landed already.
    from tool_result_handler import _current_tool_use_id
    landed = tool_result_handler.late_result(tool_use_id or _current_tool_use_id.get())
    if landed is not None:
        await tool_dedupe.record_call(tool_name, tool_args, user_id, landed, request_id)
        return landed
    if not tool_dedupe.is_guarded(tool_name):
        return result
    logger.warning(f"{tool_name} timed out with outcome unknown (device request {device_request_id})")
    await tool_dedupe.record_unconfirmed(tool_name, tool_args, user_id, request_id, device_request_id)
    return tool_dedupe.build_unknown_outcome(tool_name, result.get("timeout_seconds"))


def prefer_late_result(tool_use_id: str, result: Any) -> Any:
    """What a turn should store for a tool call: `result`, unless that is a timeout or a queued
    tool's placeholder and the real outcome has arrived since (e.g. while the turn waited for a
    slower parallel tool)."""
    if not (tool_dedupe.is_device_timeout(result) or result == PENDING_RESULT):
        return result
    landed = tool_result_handler.late_result(tool_use_id)
    return result if landed is None else landed


async def apply_queued_tool_result(tool_name, tool_args, user_id, request_id, confirmed,
                                   context, tool_use_id, result) -> None:
    """Apply the real outcome of a screen tool that had to wait in the queue.

    The asking turn was handed "Result pending..." and has usually replied by now. Replace
    that placeholder in the stored chat, so the model's next turn sees what happened, and only
    now record the call in the duplicate guard: it had not run when it was queued.
    """
    logger.info(f"Applying queued result for {tool_name} (tool_use_id {tool_use_id}, request {request_id})")
    if tool_dedupe.is_device_timeout(result):
        result = await _handle_device_timeout(tool_name, tool_args, user_id, request_id, result,
                                              context, tool_use_id=tool_use_id)
    else:
        await tool_dedupe.record_call(tool_name, tool_args, user_id, result, request_id,
                                      confirmed=confirmed)
    if not tool_use_id:
        logger.warning(f"Queued result for {tool_name} has no tool_use_id; the placeholder stays")
        return
    # Before anything is stored: the turn may be about to write its placeholder (prefer_late_result).
    tool_result_handler.remember_late_result(tool_use_id, result)
    try:
        conversation_id = context.get("tracking_conversation_id") or context.get("conversation_id")
        if conversation_id is not None:
            update_tool_result_in_db(
                conversation_id=conversation_id,
                tool_use_id=tool_use_id,
                result_content=result,
                user_id=user_id,
            )
        if context.get("session_id"):
            await update_tool_results(context["session_id"], {tool_use_id: json.dumps(result)})
    except Exception as e:
        logger.error(f"Failed to store queued result for {tool_name} ({tool_use_id}): {e}")


async def apply_late_tool_result(tool_request_id: str, tool_result: Any) -> bool:
    """Apply a device result that arrived after the server timed out waiting for it.

    Replaces the stored timeout with the real outcome, so the model's next turn
    sees what actually happened, and settles the duplicate guard's "outcome
    unknown" entry. Returns False when the request never timed out.
    """
    late = tool_result_handler.take_timed_out(tool_request_id)
    if not late:
        return False
    tool_name = late.get("tool_name")
    tool_use_id = late.get("tool_use_id")
    logger.info(f"Applying late result for {tool_name} (device request {tool_request_id}, tool_use_id {tool_use_id})")

    stored = dict(tool_result) if isinstance(tool_result, dict) else {"result": tool_result}
    stored["arrived_after_timeout"] = True
    stored["note"] = ("This is the real outcome of the call that first reported a timeout; "
                      "the phone finished after the server stopped waiting.")
    if tool_use_id:
        # Before anything is stored: the turn may be about to write its timeout (prefer_late_result).
        tool_result_handler.remember_late_result(tool_use_id, stored)
    try:
        if tool_use_id and late.get("conversation_id") is not None:
            update_tool_result_in_db(
                conversation_id=late["conversation_id"],
                tool_use_id=tool_use_id,
                result_content=stored,
                user_id=late.get("user_id"),
            )
        if tool_use_id and late.get("session_id"):
            await update_tool_results(late["session_id"], {tool_use_id: json.dumps(stored)})
    except Exception as e:
        logger.error(f"Failed to store late result for {tool_request_id}: {e}")

    if tool_name:
        await tool_dedupe.resolve_unconfirmed(tool_name, late.get("user_id"), tool_request_id, tool_result)
    return True


@app.get("/")
async def root():
    return {"message": "Welcome to WhizVoice API"}

@app.post("/auth/google", response_model=TokenResponse)
async def login_with_google(token_request: GoogleTokenRequest):
    try:
        # Verify the Google token
        user_info = verify_google_token(token_request.token)

        # Ensure user and preferences exist
        ensure_user_and_prefs(user_info["sub"], email=user_info["email"])

        # If the client granted contacts access, exchange the one-time auth code for
        # a refresh token and store it so we can read Google Contacts server-side.
        # Failures here must not block sign-in.
        from google_contacts import store_refresh_token_from_auth_code, has_google_contacts_token
        if token_request.server_auth_code:
            store_refresh_token_from_auth_code(user_info["sub"], token_request.server_auth_code)
        # Tell the client whether we hold a usable contacts token, so it can decide
        # whether to prompt an interactive re-consent to capture a fresh auth code.
        user_info["has_google_contacts"] = has_google_contacts_token(user_info["sub"])

        # Create token data for our service tokens
        # For access token, include more details
        access_token_data = {
            "sub": user_info["sub"],
            "email": user_info["email"],
            "name": user_info["name"]
        }
        # For refresh token, only sub is strictly needed for stateless, but can include email for context
        refresh_token_data = {
            "sub": user_info["sub"]
            # "email": user_info["email"] # Optional: email can be in refresh token for context if desired
        }
        
        access_token = create_access_token(access_token_data)
        refresh_token = create_refresh_token(refresh_token_data)
        
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "user": user_info
        }
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except Exception as e:
        logger.error(f"Error during Google authentication: {str(e)}")
        raise HTTPException(status_code=500, detail="Authentication failed")

class TestAuthRequest(BaseModel):
    email: str
    user_id: str
    name: Optional[str] = "Test User"

def load_test_credentials():
    """Load test credentials from test_credentials.json file"""
    try:
        import json
        with open('test_credentials.json', 'r') as f:
            creds = json.load(f)
            return {
                'username': creds['google_test_account']['email'],
                'password': creds['google_test_account']['password'],
                'allowed_email': creds['google_test_account']['email'],
                'allowed_user_id': creds['google_test_account']['user_id'],
                'allowed_name': creds['google_test_account']['display_name']
            }
    except FileNotFoundError:
        logger.warning("test_credentials.json not found, falling back to environment variables")
        return {
            'username': os.getenv("TEST_AUTH_USERNAME"),
            'password': os.getenv("TEST_AUTH_PASSWORD"),
            'allowed_email': os.getenv("TEST_AUTH_USERNAME"),  # Use username as email fallback
            'allowed_user_id': "test_user_123",
            'allowed_name': "Test User"
        }
    except Exception as e:
        logger.error(f"Error loading test credentials: {e}")
        return None

@app.post("/auth/test", response_model=TokenResponse)
async def login_with_test_credentials(
    test_request: TestAuthRequest,
    credentials: HTTPBasicCredentials = Depends(HTTPBasic())
):
    """
    Test-only authentication endpoint that bypasses Google OAuth.
    Uses HTTP Basic Auth with credentials from test_credentials.json file.
    """
    # Load test credentials from file
    test_creds = load_test_credentials()
    
    if not test_creds or not test_creds['username'] or not test_creds['password']:
        logger.error("Test auth credentials not configured properly")
        raise HTTPException(status_code=503, detail="Test authentication not configured")
    
    # Verify basic auth credentials
    if credentials.username != test_creds['username'] or credentials.password != test_creds['password']:
        logger.warning(f"Invalid test auth credentials attempted from email: {test_request.email}")
        raise HTTPException(status_code=401, detail="Invalid credentials")
    
    # Additional security: only allow specific test email and user_id from credentials file
    if test_request.email != test_creds['allowed_email']:
        logger.warning(f"Test auth attempted with invalid email: {test_request.email}")
        raise HTTPException(status_code=401, detail="Invalid test email")
    
    if test_request.user_id != test_creds['allowed_user_id']:
        logger.warning(f"Test auth attempted with invalid user_id: {test_request.user_id}")
        raise HTTPException(status_code=401, detail="Invalid test user_id")
    
    try:
        logger.info(f"Test authentication for: {test_request.email} (user_id: {test_request.user_id})")
        
        # Create user info similar to Google auth
        user_info = {
            "sub": test_request.user_id,
            "email": test_request.email,
            "name": test_request.name,
            "picture": None,  # No profile picture for test users
            "email_verified": True  # Assume test emails are verified
        }

        # 🧪 For test accounts, look up the real Google user ID from Supabase if it exists
        actual_user_id = user_info["sub"]  # Default to the test user ID
        if user_info["email"] == "whizvoicetest@gmail.com":
            try:
                # Look up existing users by email, prioritize non-test user IDs
                existing_users = supabase.table("users").select("user_id").eq("email", user_info["email"]).execute()
                if existing_users.data:
                    # Find the first user that's not the test user ID
                    real_user_id = None
                    for user in existing_users.data:
                        if user["user_id"] != "test_user_123":
                            real_user_id = user["user_id"]
                            break
                    
                    if real_user_id:
                        logger.info(f"🧪 Found real Google user ID for test account: {real_user_id}")
                        actual_user_id = real_user_id
                        # Update user_info to use the real Google user ID
                        user_info["sub"] = actual_user_id
                    else:
                        logger.info(f"🧪 Only test user ID found for {user_info['email']}, using: {actual_user_id}")
                else:
                    logger.info(f"🧪 No existing user found for {user_info['email']}, using test user ID: {actual_user_id}")
            except Exception as e:
                logger.warning(f"🧪 Error looking up real user ID for test account: {e}")
        
        # Ensure user and preferences exist in database
        ensure_user_and_prefs(actual_user_id, email=user_info["email"])
        
        # Create token data (same as Google auth)
        access_token_data = {
            "sub": user_info["sub"],
            "email": user_info["email"],
            "name": user_info["name"]
        }
        refresh_token_data = {
            "sub": user_info["sub"]
        }
        
        access_token = create_access_token(access_token_data)
        refresh_token = create_refresh_token(refresh_token_data)
        
        logger.info(f"Test authentication successful for: {test_request.email}")
        
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "user": user_info
        }
    except Exception as e:
        logger.error(f"Error during test authentication: {str(e)}")
        raise HTTPException(status_code=500, detail="Test authentication failed")

@app.get("/me")
async def get_me(current_user: Dict = Depends(get_current_user)):
    return current_user

@app.get("/preferences/tokens", response_model=ApiTokenStatusResponse)
async def get_api_token_status(current_user: Dict = Depends(get_current_user)):
    user_id = current_user.get("sub")
    if not user_id:
        logger.error("get_api_token_status called without an authenticated user_id.")
        raise HTTPException(status_code=401, detail="User not authenticated")

    try:
        logger.info(f"🔍 [get_api_token_status] Checking tokens for user {user_id}")
        
        # CLAUDE_API_KEY_PREF_NAME should be imported from preferences or defined globally
        claude_key = get_decrypted_preference_key(user_id, CLAUDE_API_KEY_PREF_NAME)
        asana_key = get_decrypted_preference_key(user_id, ASANA_ACCESS_TOKEN_PREF_NAME)
        
        # Log token presence (not values)
        logger.info(f"  Claude key: present={claude_key is not None and claude_key != ''}")

        # Updated logic to handle both None and string "None"
        has_claude = bool(claude_key) and claude_key != "None"
        has_asana = bool(asana_key) and asana_key != "None"
        
        logger.info(f"  Results using updated logic (bool check + not 'None'):")
        logger.info(f"    has_claude_token: {has_claude}, has_asana_token: {has_asana}")
        
        return ApiTokenStatusResponse(
            has_claude_token=has_claude,
            has_asana_token=has_asana
        )
    except Exception as e:
        logger.error(f"Error checking token status for user {user_id}: {str(e)}")
        return ApiTokenStatusResponse(
            has_claude_token=False,
            has_asana_token=False
        )

@app.post("/user/api_key", status_code=200) # Singular, updates one key at a time
async def set_user_api_key(
    request: Request,
    current_user: Dict = Depends(get_current_user) # Ensures endpoint is protected
):
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    # Parse the body manually so 422s from the Android app are diagnosable.
    # Never log body contents here: the body contains the user's secret API key.
    try:
        body = await request.body()
        logger.info(f"📱 /user/api_key request from user {user_id}")
        logger.info(f"  Body length: {len(body)} bytes")
        
        body_str = body.decode('utf-8')
        
        # Parse the body as JSON
        body_json = json.loads(body_str)
        logger.info(f"  JSON keys: {list(body_json.keys())}")
        
        # Validate against our expected model
        api_request = UserApiKeySetRequest(**body_json)
        logger.info(f"  ✅ Successfully validated request: key_name='{api_request.key_name}', key_value={'[REDACTED]' if api_request.key_value else 'None/empty'}")
        
    except json.JSONDecodeError as e:
        logger.error(f"  ❌ JSON decode error: {e}")
        raise HTTPException(status_code=422, detail=f"Invalid JSON: {str(e)}")
    except ValidationError as e:
        logger.error(f"  ❌ Pydantic validation error: {e}")
        logger.error(f"  Expected fields: key_name (str), key_value (Optional[str])")
        logger.error(f"  Received keys: {list(body_json.keys())}")
        raise HTTPException(status_code=422, detail=f"Validation error: {str(e.errors())}")
    except Exception as e:
        logger.error(f"  ❌ Unexpected error parsing request: {type(e).__name__}: {e}")
        raise HTTPException(status_code=422, detail=f"Error parsing request: {str(e)}")
    
    # Use the validated request object from here
    request = api_request
    
    if request.key_name not in ALLOWED_API_KEY_NAMES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid key_name: '{request.key_name}'. Allowed keys are: {list(ALLOWED_API_KEY_NAMES)}"
        )
    
    # Check if this is a CLEAR operation (None or empty string)
    if request.key_value is None or request.key_value == "":
        # Use the new atomic clear-and-verify RPC function
        logger.info(f"🗑️ Clearing key '{request.key_name}' using atomic RPC for user {user_id}")
        
        from preferences import clear_and_verify_encrypted_token
        result = clear_and_verify_encrypted_token(user_id, request.key_name)
        
        if result and result.get('success') and result.get('token_cleared'):
            logger.info(f"✅ Successfully cleared '{request.key_name}' for user {user_id}")
            logger.info(f"  Clear result: {result}")
            
            # Return the updated token status immediately
            # get_decrypted_preference_key is already imported at the top
            claude_token = get_decrypted_preference_key(user_id, 'claude_api_key')
            asana_token = get_decrypted_preference_key(user_id, 'asana_access_token')
            
            return {
                "message": f"Successfully cleared API key: '{request.key_name}'",
                "cleared": True,
                "has_claude_token": bool(claude_token),
                "has_asana_token": bool(asana_token)
            }
        else:
            logger.error(f"Failed to clear '{request.key_name}' for user {user_id}. Result: {result}")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to clear API key: '{request.key_name}'"
            )
    else:
        # Normal SET operation for non-null values
        logger.info(f"🔑 Setting key '{request.key_name}' for user {user_id}")
        
        if set_encrypted_preference_key(user_id, request.key_name, request.key_value):
            logger.info(f"✅ Successfully set preference key '{request.key_name}' for user {user_id}.")
            
            # Verify the value was stored
            retrieved_value = get_decrypted_preference_key(user_id, request.key_name)
            logger.info(f"🔍 Verification - key '{request.key_name}' stored successfully: {retrieved_value is not None and retrieved_value != ''}")
            
            # Return the updated token status immediately
            # get_decrypted_preference_key is already imported at the top
            claude_token = get_decrypted_preference_key(user_id, 'claude_api_key')
            asana_token = get_decrypted_preference_key(user_id, 'asana_access_token')
            
            return {
                "message": f"Successfully set API key: '{request.key_name}'",
                "has_claude_token": bool(claude_token),
                "has_asana_token": bool(asana_token)
            }
        else:
            logger.error(f"Failed to set preference key '{request.key_name}' for user {user_id}.")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to set API key: '{request.key_name}'"
            )

class RefreshTokenRequest(BaseModel):
    refresh_token: str

class NewAccessTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    # Rotated refresh token. Optional so older app builds that ignore it keep working.
    refresh_token: Optional[str] = None

@app.post("/auth/refresh", response_model=NewAccessTokenResponse)
async def refresh_access_token(request_data: RefreshTokenRequest):
    try:
        from jose import jwt, JWTError # Ensure JWTError is available

        logger.info("Refresh token attempt")
        
        payload = jwt.decode(
            request_data.refresh_token,
            AUTH_SECRET_KEY, 
            algorithms=[AUTH_ALGORITHM],
            options={"verify_aud": False} # Assuming refresh tokens don't have specific audience
        )
        
        token_type = payload.get("type")
        if token_type != "refresh":
            logger.warning(f"Invalid token type for refresh: '{token_type}'")
            raise HTTPException(status_code=401, detail="Invalid token type for refresh")

        user_id = payload.get("sub")
        if not user_id:
            logger.warning("Refresh token payload missing 'sub' (user_id).")
            raise HTTPException(status_code=401, detail="Invalid refresh token: user_id missing")

        # For stateless refresh, we assume if it decodes and is type 'refresh', it's valid.
        # If we had a revocation list or stored refresh tokens, we'd check that here.
        if refresh_session_expired(payload):
            logger.info(f"Refresh session for user {user_id} passed the absolute cap; requiring re-sign-in")
            raise HTTPException(status_code=401, detail="Session expired, please sign in again")

        # Fetch user details from database to include in the new access token
        # This ensures the refreshed token has all the necessary fields (email, name, etc.)
        # that subscription and other endpoints might require
        try:
            user_data = supabase.table("users").select("email, user_id").eq("user_id", user_id).execute()
            if not user_data.data or len(user_data.data) == 0:
                logger.error(f"User {user_id} not found in database during token refresh")
                raise HTTPException(status_code=401, detail="User not found")

            user_email = user_data.data[0].get("email")

            # Create a new access token with complete user information
            new_access_token_data = {
                "sub": user_id,
                "email": user_email,
                # Include name if it was in the original token (check what /auth/google includes)
            }
            logger.info(f"Creating refreshed access token for user {user_id} with email {user_email}")
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error fetching user data during token refresh: {str(e)}")
            raise HTTPException(status_code=500, detail="Failed to fetch user data")

        new_access_token = create_access_token(new_access_token_data)
        # Rotate the refresh token, carrying the original sign-in time forward so the
        # sliding window stays bounded by the absolute session cap.
        new_refresh_token = create_refresh_token({
            "sub": user_id,
            "session_start": payload.get("session_start"),
        })

        logger.info(f"Successfully refreshed access token for user {user_id}.")
        return NewAccessTokenResponse(access_token=new_access_token, refresh_token=new_refresh_token)

    except JWTError as e:
        logger.warning(f"JWTError during refresh token validation: {str(e)}")
        raise HTTPException(status_code=401, detail=f"Invalid or expired refresh token: {str(e)}")
    except HTTPException as e: # Re-raise HTTPExceptions to ensure they propagate correctly
        raise e
    except Exception as e:
        logger.error(f"Unexpected error during token refresh: {str(e)}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail="Could not refresh token due to server error")

# Stripe Subscription Models
class CreateCheckoutSessionRequest(BaseModel):
    success_url: str
    cancel_url: str

class CreateCheckoutSessionResponse(BaseModel):
    checkout_url: str
    session_id: str

class CancelSubscriptionResponse(BaseModel):
    status: str
    message: str
    canceled_at: Optional[int] = None

class SubscriptionStatusResponse(BaseModel):
    has_subscription: bool
    subscription_id: Optional[str] = None
    status: Optional[str] = None
    current_period_end: Optional[int] = None
    cancel_at_period_end: Optional[bool] = None

# Stripe Subscription Endpoints
@app.post("/subscription/create-checkout-session", response_model=CreateCheckoutSessionResponse)
async def create_checkout_session(
    request_data: CreateCheckoutSessionRequest,
    current_user: dict = Depends(get_current_user)
):
    """Create a Stripe checkout session for subscription"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User ID not found")

    return await create_stripe_checkout_session(
        user_id=user_id,
        email=current_user.get("email"),
        success_url=request_data.success_url,
        cancel_url=request_data.cancel_url
    )

@app.get("/subscription/status", response_model=SubscriptionStatusResponse)
async def get_subscription_status(current_user: dict = Depends(get_current_user)):
    """Get current subscription status for the user"""
    user_id = current_user.get("sub")
    email = current_user.get("email")

    if not user_id or not email:
        raise HTTPException(status_code=401, detail="User information incomplete")

    return await get_user_subscription_status(user_id=user_id, email=email)

@app.post("/subscription/cancel", response_model=CancelSubscriptionResponse)
async def cancel_subscription(current_user: dict = Depends(get_current_user)):
    """Cancel the user's subscription at period end"""
    user_id = current_user.get("sub")
    email = current_user.get("email")

    if not user_id or not email:
        raise HTTPException(status_code=401, detail="User information incomplete")

    return await cancel_user_subscription(user_id=user_id, email=email)

@app.websocket("/chat")
async def websocket_endpoint(websocket: WebSocket):
    # Extract authentication token from query parameters or headers
    try:
        # Accept the connection first
        await websocket.accept()
        
        # Try to get auth token from query parameters or headers
        token = None
        
        if "authorization" in websocket.headers:
            auth_header = websocket.headers.get("authorization")
            if auth_header and auth_header.startswith("Bearer "):
                token = auth_header.replace("Bearer ", "")
        
        if not token and "token" in websocket.query_params:
            token = websocket.query_params["token"]
        
        # Get conversation_id from query parameters if provided
        conversation_id = None
        connect_ref = None  # client_chat_id (str) or conversation_id (int) from the query string
        if "client_chat_id" in websocket.query_params:
            connect_ref = websocket.query_params["client_chat_id"] or None
            logger.info(f"WebSocket connection requested for client_chat_id={connect_ref}")
        elif "conversation_id" in websocket.query_params:
            try:
                conversation_id = int(websocket.query_params["conversation_id"])
                connect_ref = conversation_id
                logger.info(f"WebSocket connection requested for conversation_id={conversation_id}")
            except ValueError:
                logger.warning(f"Invalid conversation_id parameter: {websocket.query_params['conversation_id']}")

        # Get device_id from query parameters if provided (for screen agent queue)
        device_id = None
        if "device_id" in websocket.query_params:
            device_id = websocket.query_params["device_id"]
            logger.info(f"WebSocket connection with device_id={device_id}")
        # Lets code holding only the socket tell which device it belongs to (redis_managers.device_of)
        websocket.state.device_id = device_id
        
        # Authenticate if token is present
        user_id = None
        resources_allocated = False  # Track if we've allocated resources that need cleanup
        if token:
            try:
                # Verify token using our server's algorithm (HS256)
                from jose import jwt, JWTError

                payload = jwt.decode(token, AUTH_SECRET_KEY, algorithms=[AUTH_ALGORITHM])
                user_id = payload.get("sub")
                user_email = payload.get("email")
                user_name = payload.get("name", "there")
                
                logger.info(f"Authenticated WebSocket connection for user {user_email} ({user_id})")
                
                # Check global session limit before creating new session
                total_sessions = await get_total_session_count()
                
                # Reject if at capacity
                if total_sessions >= MAX_TOTAL_SESSIONS:
                    logger.error(f"MAX_TOTAL_SESSIONS reached: {total_sessions}/{MAX_TOTAL_SESSIONS}. Rejecting connection from {user_email}")
                    
                    # Clean up any resources that may have been allocated before capacity check
                    # Note: At this point, session_id hasn't been created yet, so no cleanup needed
                    
                    error_payload = {
                        "type": "error",
                        "code": "SERVICE_AT_CAPACITY",
                        "message": "Service at capacity. Please try again later."
                    }
                    await websocket.send_text(json.dumps(error_payload))
                    await websocket.close(code=1013, reason="Service at capacity")  # 1013: Try Again Later
                    return
                
                # Warn if approaching capacity
                warning_threshold = int(MAX_TOTAL_SESSIONS * SESSION_WARNING_THRESHOLD)
                if total_sessions >= warning_threshold:
                    capacity_percent = (total_sessions / MAX_TOTAL_SESSIONS) * 100
                    logger.warning(f"Session count high: {total_sessions}/{MAX_TOTAL_SESSIONS} ({capacity_percent:.1f}% capacity)")
                
                # Resolve the connect reference (client_chat_id str or conversation_id int) once, to the
                # client_chat_id that keys this connection's session, channel and socket registration.
                # The key never changes afterwards, including when the conversation row is created.
                actual_conversation_id = None
                connection_chat_id = None
                if connect_ref is not None:
                    actual_conversation_id = resolve_conversation_id(connect_ref, user_id)
                    if isinstance(connect_ref, str):
                        connection_chat_id = connect_ref
                    elif actual_conversation_id is not None:
                        connection_chat_id = client_chat_id_for(actual_conversation_id)
                        if connection_chat_id is None:
                            # Every row has a client_chat_id (NOT NULL), so None means the lookup failed
                            raise RuntimeError(f"Could not read client_chat_id for conversation {actual_conversation_id}")
                    else:
                        logger.warning(f"conversation_id={connect_ref} not found for user {user_id}; starting a new chat session")

                # A connection whose URL named a chat is bound to it from the start. Otherwise the
                # connection gets its own chat id: the first message carrying a client_chat_id binds
                # the socket to that chat, and messages without one are saved under this id.
                connection_bound = connection_chat_id is not None
                if connection_chat_id is None:
                    connection_chat_id = str(uuid.uuid4())

                # Integer conversation id for the database and payloads: the row's id, or None (no row yet).
                session_conversation_id = actual_conversation_id

                # Two ids per connection:
                # - session_id: the chat's Redis context (and active requests), keyed by client_chat_id
                #   and shared by every socket on the chat.
                # - origin_session_id: this socket only. Socket registration, pubsub listener, activity
                #   timestamp, user-session membership and broadcast exclude_session use it, so two
                #   sockets on one chat never collide and a socket never receives its own broadcast.
                session_id = conversation_keys.session_id(user_id, connection_chat_id)
                origin_session_id = conversation_keys.connection_session_id(user_id, uuid.uuid4().hex)

                # IMPORTANT: Track session immediately to ensure cleanup even if errors occur
                await update_session_activity_redis(origin_session_id)
                resources_allocated = True  # Mark that we've started allocating resources

                conversation_history = load_conversation_history(user_id, actual_conversation_id)

                await set_chat_messages(session_id, conversation_history)

                # Register WebSocket and subscribe to the chat's channel for broadcasting
                if connection_bound:
                    await register_websocket_for_conversation(origin_session_id, connection_chat_id, websocket)
                    await subscribe_to_conversation(origin_session_id, connection_chat_id, websocket)
                    await device_send.resend_pending(connection_chat_id, websocket)

                if actual_conversation_id is None:
                    # No row yet: the conversation is created on the first message
                    logger.info(f"New chat session {session_id} - will create conversation on first message")

                # Log the resolution if it happened
                if connect_ref is not None and connect_ref != actual_conversation_id:
                    logger.info(f"WebSocket connected with ref {connect_ref} (client_chat_id={connection_chat_id}), resolved to conversation ID {actual_conversation_id}")
                    
            except JWTError as e:
                logger.warning(f"WebSocket JWTError: {str(e)}. Closing connection.")
                
                # Clean up any resources that may have been allocated
                if resources_allocated and 'origin_session_id' in locals():
                    logger.info(f"Cleaning up resources for failed auth session {origin_session_id}")

                    # Clean up session timestamp if it was set
                    await remove_session_timestamp(origin_session_id)

                    # The chat context (session_id) is shared with other sockets on the chat and
                    # expires by TTL (cleanup_session never owned it), so it is not cleared here.

                    # Clean up any Redis subscriptions
                    await unsubscribe_from_conversation(origin_session_id)

                    # Clean up conversation websockets
                    if redis_managers and "local_objects" in redis_managers:
                        await redis_managers["local_objects"].unregister_conversation_websocket(origin_session_id)

                    # Clean up from user sessions if it was added
                    if 'user_id' in locals() and user_id:
                        await remove_user_session(user_id, origin_session_id)

                error_payload = {
                    "type": "error",
                    "code": "AUTH_JWT_INVALID",
                    "message": "Authentication failed. Please login again."
                }
                await websocket.send_text(json.dumps(error_payload))
                await websocket.close(code=1008, reason="Invalid token") # 1008: Policy Violation
                return 
            except Exception as e:
                logger.error(f"Error during WebSocket authentication: {str(e)}")
                logger.error(traceback.format_exc())
                
                # Clean up any resources that may have been allocated
                if resources_allocated and 'origin_session_id' in locals():
                    logger.info(f"Cleaning up resources for failed auth session {origin_session_id}")

                    # Clean up session timestamp if it was set
                    await remove_session_timestamp(origin_session_id)

                    # The chat context (session_id) is shared with other sockets on the chat and
                    # expires by TTL (cleanup_session never owned it), so it is not cleared here.

                    # Clean up any Redis subscriptions
                    await unsubscribe_from_conversation(origin_session_id)

                    # Clean up conversation websockets
                    if redis_managers and "local_objects" in redis_managers:
                        await redis_managers["local_objects"].unregister_conversation_websocket(origin_session_id)

                    # Clean up from user sessions if it was added
                    if 'user_id' in locals() and user_id:
                        await remove_user_session(user_id, origin_session_id)
                
                error_payload = {
                    "type": "error",
                    "code": "AUTH_GENERAL_ERROR",
                    "message": "Authentication failed. Please contact support."
                }
                await websocket.send_text(json.dumps(error_payload))
                await websocket.close(code=1011)
                return
        else:
            # No anonymous connections allowed
            logger.warning("Unauthenticated WebSocket connection attempt")
            await websocket.send_text("Authentication required. Please login.")
            await websocket.close(code=1008, reason="Authentication required")
            return
        
        # Create a session ID (moved this up since we need it earlier)
        # Associate session with user
        await add_user_session(user_id, origin_session_id)

        # Check if user has exceeded session limit and evict old sessions if needed
        # IMPORTANT: Must happen AFTER adding new session to get accurate count
        await evict_user_sessions_if_needed(user_id, origin_session_id)

        try:
            while True:
                try:
                    # Receive message from client
                    message_text = await websocket.receive_text()

                    # Update session timestamp on activity
                    # Update activity timestamp for receiving a message
                    await update_session_activity_redis(origin_session_id)
                    logger.debug(f"Updated activity timestamp for session {origin_session_id} (received message)")
                    
                    # Parse incoming message - support both structured JSON and legacy plain text
                    request_id = None
                    message_type = "message"  # default type
                    client_chat_id = None
                    client_message_id = None
                    client_timestamp = None
                    try:
                        message_data = json.loads(message_text)
                        message = message_data.get("message", "")
                        request_id = message_data.get("request_id")
                        message_type = message_data.get("type", "message")  # Support message types
                        
                        # Get conversation_id from message (if provided)
                        message_conversation_id = message_data.get("conversation_id")
                        client_chat_id = parse_client_chat_id(message_data)
                        client_message_id = message_data.get("client_message_id")
                        # Get timestamp from client for preserving message order
                        client_timestamp = message_data.get("timestamp")
                        
                        logger.info(f"Received structured message with request_id: {request_id}, type: {message_type}, conversation_id: {message_conversation_id}, client_chat_id: {client_chat_id}, client_timestamp: {client_timestamp}")

                        # Require client_timestamp - fail fast if missing
                        if client_timestamp is None:
                            error_msg = f"Required timestamp missing in WebSocket message. request_id={request_id}, type={message_type}"
                            logger.error(f"MISSING_TIMESTAMP: {error_msg}")
                            await websocket.send_json({
                                "type": "error",
                                "code": "MISSING_TIMESTAMP",
                                "message": error_msg,
                                "request_id": request_id
                            })
                            raise MissingTimestampError(error_msg)

                        # A connection opened without naming a chat binds on the first frame that names
                        # one, or on its first user message (to the connection's own minted chat id,
                        # which that message is saved under). Other frames (cancel, tool_result, ...)
                        # without a client_chat_id leave the connection unbound.
                        if not connection_bound and (client_chat_id is not None or message_type == "message"):
                            connection_bound = True
                            if client_chat_id is not None and client_chat_id != connection_chat_id:
                                connection_chat_id = client_chat_id
                                session_id = conversation_keys.session_id(user_id, connection_chat_id)
                                session_conversation_id = conversation_id_for(connection_chat_id, user_id)
                            logger.info(f"Binding connection {origin_session_id} to client_chat_id={connection_chat_id} (conversation {session_conversation_id})")
                            # Register and subscribe so the WebSocket can receive broadcasts immediately
                            await register_websocket_for_conversation(origin_session_id, connection_chat_id, websocket)
                            await subscribe_to_conversation(origin_session_id, connection_chat_id, websocket)
                            await device_send.resend_pending(connection_chat_id, websocket)
                    except json.JSONDecodeError:
                        # Fallback for legacy plain text messages
                        message = message_text
                        logger.info("Received legacy plain text message")
                    
                    # Handle tool result messages from Android
                    if message_type == "tool_result":
                        tool_request_id = message_data.get("request_id")
                        tool_result = message_data.get("result", {})
                        
                        logger.info(f"Received tool_result for request_id: {tool_request_id}")
                        logger.info(f"Tool result content: {json.dumps(tool_result)}")
                        
                        # Pass the result to the handler which will complete the waiting Future
                        if tool_request_id:
                            success = tool_result_handler.handle_tool_result(tool_request_id, tool_result)
                            device_send.note_ack(tool_request_id)  # a result proves the command arrived
                            if success:
                                logger.info(f"Successfully delivered tool result for request {tool_request_id}")
                            else:
                                # The server may have timed out on this request while the phone
                                # was still working; its result is still the real outcome.
                                try:
                                    late_applied = await apply_late_tool_result(tool_request_id, tool_result)
                                except Exception as late_err:
                                    late_applied = False
                                    logger.error(f"Failed to apply late tool result {tool_request_id}: {late_err}")
                                if not late_applied:
                                    logger.warning(f"No pending execution found for tool result {tool_request_id}")
                            # Ack regardless of handler outcome — for unknown/duplicate request_ids
                            # the device should still stop retrying. A duplicate delivery is dropped
                            # by the handler; a late one (after a timeout) is applied above.
                            try:
                                await websocket.send_json({"type": "tool_result_ack", "request_id": tool_request_id})
                            except Exception as ack_err:
                                logger.warning(f"Failed to send tool_result_ack for {tool_request_id}: {ack_err}")
                        else:
                            logger.warning("Received tool_result without request_id")

                        continue  # Don't process as a regular message

                    # The phone received a tool command (it has not necessarily run it yet)
                    if message_type == "tool_execution_ack":
                        logger.info(f"Device acknowledged command {message_data.get('request_id')}")
                        device_send.note_ack(message_data.get("request_id"))
                        continue

                    # Handle tool status messages (e.g., waiting for unlock)
                    if message_type == "tool_status":
                        tool_request_id = message_data.get("request_id")
                        device_send.note_ack(tool_request_id)
                        status = message_data.get("status", "")
                        status_message = message_data.get("message", "")
                        logger.info(f"Received tool_status: request_id={tool_request_id}, status={status}")
                        if tool_request_id and status in ("waiting_for_unlock", "waiting_for_accessibility", "waiting_for_contacts_permission", "waiting_for_calendar_permission", "waiting_for_google_contacts_consent", "running"):
                            # The Google consent UI (full Google screen + unverified warning)
                            # takes longer than a one-tap permission grant, so extend further.
                            # "running" = a parked tool has resumed (phone unlocked / service connected):
                            # give it a fresh budget for its own work rather than a long user-action wait.
                            extension = (130.0 if status == "waiting_for_google_contacts_consent"
                                         else 30.0 if status == "running"
                                         else 65.0)
                            metadata = tool_result_handler.extend_deadline(tool_request_id, extension)
                            # Update the Redis placeholder so Claude sees the tool's CURRENT state
                            # (it answers mid-tool interjections from this text)
                            if metadata and metadata.get('tool_use_id') and metadata.get('session_id'):
                                placeholder = ("Waiting for user to unlock phone..." if status == "waiting_for_unlock"
                                               else (status_message or "Phone unlocked; tool is running...") if status == "running"
                                               else (status_message or "Waiting for user to enable the Whiz accessibility service...") if status == "waiting_for_accessibility"
                                               else "Waiting for user to grant calendar permission..." if status == "waiting_for_calendar_permission"
                                               else "Waiting for user to grant Google Contacts access..." if status == "waiting_for_google_contacts_consent"
                                               else "Waiting for user to grant contacts permission...")
                                await update_tool_results(
                                    metadata['session_id'],
                                    {metadata['tool_use_id']: json.dumps(placeholder)}
                                )
                                logger.info(f"Updated Redis placeholder for {metadata['tool_use_id']} to {status} status")
                        continue

                    # Handle cancellation requests
                    if message_type == "cancel":
                        cancel_request_id = message_data.get("cancel_request_id")
                        if cancel_request_id and redis_managers and "local_objects" in redis_managers:
                            task = await redis_managers["local_objects"].get_and_cancel_task(cancel_request_id)
                            if task:
                                logger.info(f"Cancelling request {cancel_request_id}")

                        # Cancel pending screen agent tools for this device
                        if device_id:
                            cancel_result = await screen_agent_queue.cancel_pending(device_id)
                            if cancel_result.get("cancelled_count", 0) > 0:
                                logger.info(f"Cancelled {cancel_result['cancelled_count']} pending screen agent tools for device {device_id}")

                        # Remove from active requests tracking in Redis
                        if redis_managers and "active_requests" in redis_managers:
                            await redis_managers["active_requests"].remove(session_id, cancel_request_id)

                        # Send cancellation confirmation
                        cancel_response = {
                            "type": "cancelled",
                            "cancelled_request_id": cancel_request_id,
                            "request_id": request_id
                        }
                        await websocket.send_text(json.dumps(cancel_response))
                        continue

                    # Hidden user messages (e.g. "[System: screen unlocked]" from Android client)
                    # are processed normally by the LLM but persisted with a content_type that
                    # is filtered out of the REST history sync, so they never appear in the chat UI.
                    is_hidden = bool(message_data.get("hidden", False))

                    # Handle regular messages
                    if message_type == "message" and message:
                        # Before creating the new task, detect and cancel subset requests
                        # We'll get the message IDs after the message is saved in process_message_task
                        # But we need to do detection after the task starts to get the correct message IDs
                        # So we'll move the detection into process_message_task itself
                        
                        # Define a callback to handle task completion
                        # request_id / session_id are parameters (not closure variables) so the cleanup
                        # uses this message's values, not whatever the loop holds when the task ends.
                        async def handle_task_completion(task_future, request_id, session_id):
                            try:
                                # Sessions and channels are keyed by client_chat_id, which does not change
                                # when the conversation row is created, so there is nothing to re-register.
                                await task_future
                            except asyncio.CancelledError:
                                # This shouldn't happen anymore since we only cancel streams, not tasks
                                logger.warning(f"Unexpected task cancellation for request {request_id}")
                                # Clean up tracking
                                if request_id and redis_managers:
                                    if "local_objects" in redis_managers:
                                        await redis_managers["local_objects"].remove_task(request_id)
                                    if "active_requests" in redis_managers:
                                        await redis_managers["active_requests"].remove(session_id, request_id)
                            except Exception as e:
                                logger.error(f"Error in task completion handler: {e}")
                                # Clean up tracking
                                if request_id and redis_managers:
                                    if "local_objects" in redis_managers:
                                        await redis_managers["local_objects"].remove_task(request_id)
                                    if "active_requests" in redis_managers:
                                        await redis_managers["active_requests"].remove(session_id, request_id)
                        
                        # The session key is always derived from the message's client_chat_id, so a
                        # message reaches its own conversation's Redis context even on a WebSocket opened
                        # for a different conversation. A message without one belongs to the connection's chat.
                        message_chat_id, message_session_id = message_chat_route(user_id, client_chat_id, connection_chat_id)
                        if message_chat_id == connection_chat_id:
                            if session_conversation_id is None:
                                session_conversation_id = conversation_id_for(message_chat_id, user_id)
                            message_conversation_id = session_conversation_id
                        else:
                            message_conversation_id = conversation_id_for(message_chat_id, user_id)
                        if message_session_id != session_id:
                            logger.info(f"Routing message to per-message session_id={message_session_id} based on client_chat_id={message_chat_id}")

                        # Create task for processing this message
                        task = asyncio.create_task(
                            process_message_task(
                                websocket=websocket,
                                session_id=message_session_id,
                                session_conversation_id=message_conversation_id,
                                user_id=user_id,
                                message=message,
                                request_id=request_id,
                                client_chat_id=message_chat_id,
                                client_message_id=client_message_id,
                                client_timestamp=client_timestamp,
                                device_id=device_id,
                                is_hidden=is_hidden,
                                origin_session_id=origin_session_id,
                            )
                        )
                        
                        # Track the task using the message's session_id
                        if request_id and redis_managers:
                            if "local_objects" in redis_managers:
                                await redis_managers["local_objects"].add_task(request_id, task)
                            if "active_requests" in redis_managers:
                                await redis_managers["active_requests"].add(message_session_id, request_id)
                        
                        # Create a separate task to handle completion without blocking
                        # This allows the WebSocket loop to continue receiving messages
                        asyncio.create_task(handle_task_completion(task, request_id, message_session_id))
                        
                        logger.info(f"Started background processing for request {request_id}, continuing to listen for messages")

                except AuthenticationError as claude_auth_exc: # MODIFIED: Use AuthenticationError directly
                    logger.warning(f"Anthropic authentication error for user {user_id} in session {session_id}: {claude_auth_exc}")
                    error_payload = {
                        "type": "error",
                        "code": "CLAUDE_AUTHENTICATION_ERROR",
                        "message": f"Claude API authentication failed: {str(claude_auth_exc)}. Please check your Claude API Key in settings.",
                        "request_id": request_id
                    }
                    await websocket.send_text(json.dumps(error_payload))
                    # Don't set _is_responding to False here, as the loop will continue or break
                    # Let the client handle this message and decide if it should resend or wait.
                    # Consider if the connection should be kept open or closed based on auth failure.
                    # For now, keeping it open to allow the user to fix the key.
                    continue # Continue to the next iteration of the loop to receive next message
                except StopIteration as si:
                    if str(si) == "AsanaAuthErrorHandled" or str(si) == "ToolBlockMissingError":
                        logger.info(f"Stopped iteration due to: {str(si)}. Awaiting next message.")
                        continue # Go to the top of the `while True` to await next user message
                    else:
                        logger.warning(f"Unhandled StopIteration: {str(si)}. Re-raising.")
                        raise # Re-raise other StopIterations if any
                except WebSocketDisconnect:
                    logger.info(f"WebSocket disconnected for session {session_id}, allowing active tasks to complete")
                    # Wait for any active tasks to complete (with timeout)
                    active_reqs = await get_active_requests(session_id)
                    if active_reqs:
                        logger.info(f"Waiting for {len(active_reqs)} active requests to complete for session {session_id}")
                        # Give tasks up to 65 seconds to complete (5 seconds more than API timeout)
                        wait_start = time.time()
                        max_wait = 65.0
                        
                        while time.time() - wait_start < max_wait:
                            active_reqs = await get_active_requests(session_id)
                            if not active_reqs:
                                logger.info(f"All tasks completed for session {session_id}")
                                break
                            await asyncio.sleep(0.5)
                        
                        if active_reqs:
                            logger.warning(f"Timed out waiting for {len(active_reqs)} tasks for session {session_id}")
                    
                    await cleanup_session(origin_session_id, user_id, session_conversation_id)
                    logger.info(f"WebSocket cleanup completed for session {origin_session_id}")
                    break
                except Exception as e:
                    # Check if this is a WebSocket disconnection error FIRST
                    if "WebSocket is not connected" in str(e) or "close message has been sent" in str(e) or "Need to call" in str(e):
                        logger.info(f"WebSocket connection lost for session {session_id}, allowing active tasks to complete")
                        # Wait for any active tasks to complete (with timeout)
                        active_reqs = await get_active_requests(session_id)
                        if active_reqs:
                            logger.info(f"Waiting for {len(active_reqs)} active requests to complete for session {session_id}")
                            # Give tasks up to 65 seconds to complete (5 seconds more than API timeout)
                            wait_start = time.time()
                            max_wait = 65.0
                            
                            while time.time() - wait_start < max_wait:
                                active_reqs = await get_active_requests(session_id)
                                if not active_reqs:
                                    logger.info(f"All tasks completed for session {session_id}")
                                    break
                                await asyncio.sleep(0.5)
                            
                            if active_reqs:
                                logger.warning(f"Timed out waiting for {len(active_reqs)} tasks for session {session_id}")
                        
                        await cleanup_session(origin_session_id, user_id, session_conversation_id)
                        logger.info(f"WebSocket cleanup completed for session {origin_session_id}")
                        break
                    
                    # For other errors, log and try to send error to client
                    logger.error(f"Error during WebSocket message processing for session {session_id}: {str(e)}", exc_info=True)
                    logger.error(traceback.format_exc())
                    try:
                        # Send a structured JSON error to the client
                        error_payload = {
                            "type": "error", 
                            "code": "SERVER_PROCESSING_ERROR", 
                            "message": f"An error occurred: {str(e)}",
                            "request_id": request_id
                        }
                        await websocket.send_text(json.dumps(error_payload))
                    except Exception as send_exc:
                        logger.error(f"Failed to send error to client for session {session_id}: {str(send_exc)}")
                    continue # Only continue for recoverable errors
                    
        except Exception as e:
            # Handle any other errors that might occur
            await cleanup_session(origin_session_id, user_id, session_conversation_id)
            logger.error(f"WebSocket error: {str(e)}")
            logger.error(traceback.format_exc())
            raise
    except Exception as e:
        logger.error(f"Error accepting WebSocket connection: {str(e)}")
        logger.error(traceback.format_exc())
        
        # Try to send error message if connection was already accepted
        try:
            await websocket.send_text(f"Error: {str(e)}")
            await websocket.close(code=1011)
        except:
            pass

async def register_websocket_for_conversation(session_id: str, client_chat_id: str, websocket: WebSocket):
    """Register a WebSocket for a conversation, keyed by its client_chat_id, and close the
    connections it replaces (the same device's older ones to this chat)."""
    if redis_managers and "local_objects" in redis_managers:
        replaced = await redis_managers["local_objects"].register_conversation_websocket(
            session_id, client_chat_id, websocket
        )
        for old_websocket in replaced:
            # In the background: closing a dead connection waits for a reply that never comes.
            task = asyncio.create_task(_close_replaced_websocket(old_websocket))
            _closing_websockets.add(task)
            task.add_done_callback(_closing_websockets.discard)


# Keeps the close tasks referenced until they finish, so they are not garbage collected.
_closing_websockets: Set[asyncio.Task] = set()


async def _close_replaced_websocket(websocket: WebSocket):
    try:
        await websocket.close(code=4001, reason="Replaced by a newer connection")
    except Exception as e:
        logger.info(f"Replaced WebSocket was already closed: {e}")


async def broadcast_to_conversation_id(conversation_id: Optional[int], message_payload: dict, exclude_session: Optional[str] = None):
    """Broadcast for a caller that holds only the integer conversation id.

    Looks up the conversation's client_chat_id (which keys the channel); if the row is
    gone there is nobody to deliver to, so the broadcast is logged and skipped.
    """
    client_chat_id = client_chat_id_for(conversation_id) if conversation_id is not None else None
    if client_chat_id is None:
        logger.warning(f"No client_chat_id for conversation {conversation_id}; skipping broadcast of {message_payload.get('type')}")
        return
    await broadcast_to_conversation(client_chat_id, message_payload, exclude_session=exclude_session)


async def broadcast_to_conversation_parallel(client_chat_id: str, message_payload: dict, exclude_session: Optional[str] = None):
    """
    Broadcast a message to all WebSocket connections for a specific conversation.
    
    This version uses parallel sending with asyncio.gather() but still iterates through
    connections list. Kept for reference/fallback. The main broadcast_to_conversation
    function now uses the fully optimized reverse-lookup approach.
    
    Performance improvement: ~10-100x faster than sequential sending for 10-100 connections.
    """
    
    # First, try Redis pub/sub for cross-process broadcasting
    if redis_client:
        try:
            channel_name = conversation_keys.channel(client_chat_id)
            message_data = {
                "payload": message_payload,
                "exclude_session": exclude_session
            }
            await redis_client.publish(channel_name, json.dumps(message_data))
            logger.info(f"Published message to Redis channel {channel_name} (excluding session: {exclude_session})")
        except Exception as e:
            logger.error(f"Failed to publish to Redis: {str(e)}")

    # Also use local broadcasting for WebSockets in this process
    connections = []

    if redis_managers and "local_objects" in redis_managers:
        local_objects = redis_managers["local_objects"]
        connections.extend(await local_objects.get_conversation_websockets(client_chat_id))

    if not connections:
        logger.info(f"No local WebSocket sessions registered for conversation {client_chat_id}")
        return
    
    # Remove duplicates and exclude the originating session
    unique_connections = {}
    for session_id, websocket in connections:
        if exclude_session and session_id == exclude_session:
            logger.info(f"Skipping originating session {session_id}")
            continue
        unique_connections[session_id] = websocket
    
    if not unique_connections:
        logger.info(f"No sessions to broadcast to after filtering")
        return
    
    logger.info(f"Broadcasting locally to conversation {client_chat_id} with {len(unique_connections)} registered sessions: {list(unique_connections.keys())}")
    
    # Pre-serialize the message once instead of per connection
    message_json = json.dumps(message_payload)
    
    # Helper function to send to a single session
    async def send_to_session(session_id: str, websocket):
        """Send message to a single session, return (session_id, websocket) if failed"""
        try:
            # Update activity for session receiving broadcast
            await update_session_activity_redis(session_id)
            await websocket.send_text(message_json)  # Use pre-serialized JSON
            logger.info(f"Broadcasted message locally to session {session_id} for conversation {client_chat_id}")
            return None  # Success
        except Exception as e:
            logger.warning(f"Failed to broadcast locally to session {session_id}: {str(e)}")
            return (session_id, websocket)  # Return failed connection info
    
    # Send to all connections IN PARALLEL using asyncio.gather
    results = await asyncio.gather(*[
        send_to_session(sid, ws)
        for sid, ws in unique_connections.items()
    ], return_exceptions=False)
    
    # Collect disconnected sessions from results
    disconnected_sessions = [result for result in results if result is not None]
    
    # Clean up disconnected sessions
    if disconnected_sessions and redis_managers and "local_objects" in redis_managers:
        # Clean up in parallel as well
        cleanup_tasks = [
            redis_managers["local_objects"].remove_websocket_from_conversation(
                client_chat_id, session_id, websocket
            )
            for session_id, websocket in disconnected_sessions
        ]
        await asyncio.gather(*cleanup_tasks, return_exceptions=True)


async def broadcast_to_conversation(client_chat_id: str, message_payload: dict, exclude_session: Optional[str] = None):
    """
    Highly optimized broadcast using reverse lookups with batched operations.
    
    This is the main broadcast function, fully optimized with:
    - Reverse lookup for O(1) WebSocket retrieval
    - Parallel sending using asyncio.gather()
    - Batched session activity updates
    - Efficient cleanup of failed connections
    
    Performance: ~10-100x faster than sequential sending for typical scenarios.
    """
    
    # First, try Redis pub/sub for cross-process broadcasting (same as before)
    if redis_client:
        try:
            channel_name = conversation_keys.channel(client_chat_id)
            message_data = {
                "payload": message_payload,
                "exclude_session": exclude_session
            }
            await redis_client.publish(channel_name, json.dumps(message_data))
            logger.info(f"Published to Redis channel {channel_name}")
        except Exception as e:
            logger.error(f"Failed to publish to Redis: {str(e)}")
    
    # Local broadcasting removed - Redis pub/sub handles all delivery via redis_message_listener
    # This prevents duplicate messages (sessions were receiving via both Redis and local broadcast)


def delete_message_payload(message_id: Optional[int], conversation_id: Optional[int],
                           request_id: Optional[str], reason: str) -> dict:
    """`delete_message` broadcast for a message (or, with message_id None, a request) in a conversation."""
    client_chat_id = client_chat_id_for(conversation_id) if conversation_id is not None and conversation_id > 0 else None
    return {
        "type": "delete_message",
        "message_id": message_id,
        "conversation_id": conversation_id,
        "client_chat_id": client_chat_id,
        "request_id": request_id,
        "reason": reason,
    }


async def cancel_and_broadcast_messages(
    message_ids: List[int],
    conversation_id: int,
    request_id: str,
    reason: str,
    session_id: str = None
):
    """
    Cancel messages in database and broadcast DeleteMessage notifications to all clients.

    This centralizes the cancellation logic to ensure clients always receive notifications
    when messages are cancelled, preventing display of stale cancelled messages.

    Args:
        message_ids: List of message IDs to cancel
        conversation_id: Conversation ID for broadcasting
        request_id: Request ID for client matching
        reason: Reason for cancellation (e.g., "superseded_by_new_message", "superseded_by_new_request")
        session_id: Optional session ID for marking messages as cancelled in Redis
    """
    if not message_ids:
        return

    logger.info(f"Cancelling {len(message_ids)} message(s) and broadcasting to conversation {conversation_id}: {message_ids}")

    # Mark messages as cancelled in Redis (for proper filtering during concurrent requests)
    if session_id and request_id:
        try:
            await mark_chat_messages_cancelled(session_id, request_id)
            logger.info(f"Marked messages for request {request_id} as cancelled in Redis")
        except Exception as e:
            logger.error(f"Failed to mark messages as cancelled in Redis: {e}")

    # Mark messages as cancelled in database (single batch update)
    try:
        supabase.table("messages")\
            .update({"cancelled": "now()"})\
            .in_("id", message_ids)\
            .execute()
        logger.info(f"Marked {len(message_ids)} messages as cancelled in database")
    except Exception as e:
        logger.error(f"Failed to batch-cancel messages {message_ids}: {e}")

    # Broadcast DeleteMessage to all clients in conversation
    for msg_id in message_ids:
        delete_notification = delete_message_payload(msg_id, conversation_id, request_id, reason)
        try:
            await broadcast_to_conversation_id(conversation_id, delete_notification)
            logger.info(f"Broadcasted delete notification for message {msg_id} to conversation {conversation_id}")
        except Exception as e:
            logger.error(f"Failed to broadcast delete notification for message {msg_id}: {e}")


async def detect_and_cancel_subset_requests(conversation_id: int, new_message_ids: List[int], websocket=None, session_id=None, new_request_id=None) -> List[str]:
    """
    Detect requests that are subsets of the new message set and cancel them.
    Returns list of cancelled request IDs.
    """
    cancelled_requests = []
    cancelled_bot_messages = []  # Track (bot_message_id, request_id) tuples for delete notifications

    if not redis_managers or "request_messages" not in redis_managers:
        return cancelled_requests

    try:
        # Get all requests for this conversation
        all_requests = await redis_managers["request_messages"].get_by_conversation(conversation_id)

        for request_id, request_data in all_requests.items():
            # Skip if already cancelled
            if request_data.get("status") == "cancelled":
                continue

            old_message_ids = set(request_data.get("message_ids", []))
            new_message_ids_set = set(new_message_ids)

            # Check if old request is a subset of new request
            if old_message_ids and old_message_ids.issubset(new_message_ids_set) and request_id != new_request_id:
                logger.info(f"Request {request_id} (messages {old_message_ids}) is subset of new request (messages {new_message_ids_set})")

                # Get all ASSISTANT messages for this request and filter out tool messages
                # This prevents race condition where tool messages are being saved while we check
                try:
                    # Get ALL ASSISTANT messages with their content_type in a single query
                    bot_msg_result = supabase.table("messages")\
                        .select("id")\
                        .eq("request_id", request_id)\
                        .eq("message_sender", "ASSISTANT")\
                        .is_("cancelled", "null")\
                        .not_.in_("content_type", ["tool_use", "tool_result"])\
                        .execute()

                    if bot_msg_result.data:
                        message_ids_to_cancel = [bot_msg["id"] for bot_msg in bot_msg_result.data]

                        if message_ids_to_cancel:
                            # Store tuples for tracking
                            for msg_id in message_ids_to_cancel:
                                cancelled_bot_messages.append((msg_id, request_id))
                            logger.info(f"Found {len(message_ids_to_cancel)} bot messages to cancel for request {request_id}")
                        else:
                            logger.info(f"Request {request_id} only has tool_use/tool_result messages, skipping cancellation to preserve tool execution history")
                            continue  # Skip cancellation for this request
                except Exception as e:
                    logger.error(f"Error getting messages for request {request_id}: {e}")
                
                # Cancel the Claude stream if it exists
                if redis_managers and "local_objects" in redis_managers:
                    stream_cancelled = await redis_managers["local_objects"].cancel_stream(request_id)
                    if stream_cancelled:
                        logger.info(f"Cancelled Claude stream for request {request_id}")
                
                # Mark request as cancelled in tracking
                await redis_managers["request_messages"].mark_cancelled(request_id)
                cancelled_requests.append(request_id)
                
                # Cancel only the Claude stream, not the entire task
                # This preserves the message in Redis while stopping Claude generation
                if redis_managers and "local_objects" in redis_managers:
                    stream_cancelled = await redis_managers["local_objects"].cancel_stream(request_id)
                    if stream_cancelled:
                        logger.info(f"Cancelled Claude stream for subset request {request_id}")
        
        if cancelled_requests:
            logger.info(f"Cancelled {len(cancelled_requests)} subset requests: {cancelled_requests}")

        # Cancel and broadcast delete notifications for cancelled bot messages
        if cancelled_bot_messages:
            # Group messages by request_id for efficient cancellation
            for bot_message_id, request_id in cancelled_bot_messages:
                await cancel_and_broadcast_messages(
                    message_ids=[bot_message_id],
                    conversation_id=conversation_id,
                    request_id=request_id,
                    reason="superseded_by_new_request",
                    session_id=session_id
                )

        # For cancelled requests that had no bot messages yet (still processing),
        # send a delete_message notification so the client can remove the request
        # from pendingRequests and stop the typing indicator.
        cancelled_with_bot_messages = {req_id for _, req_id in cancelled_bot_messages}
        for req_id in cancelled_requests:
            if req_id not in cancelled_with_bot_messages:
                logger.info(f"Sending delete notification for request {req_id} with no bot messages (superseded before response)")
                delete_notification = delete_message_payload(None, conversation_id, req_id, "superseded_by_new_request")
                try:
                    await broadcast_to_conversation_id(conversation_id, delete_notification)
                except Exception as e:
                    logger.error(f"Failed to broadcast delete notification for request {req_id}: {e}")
            
    except Exception as e:
        logger.error(f"Error detecting subset requests: {e}")
    
    return cancelled_requests

@app.post("/update_api_tokens")
async def update_api_tokens(
    request: TokenUpdateRequest,
    current_user: Dict = Depends(get_current_user)
):
    """Update the user's API tokens (Claude API key and/or Asana token)"""
    try:
        user_id = current_user.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="User not authenticated")
        
        # Handle Claude API key if provided
        if request.claude_api_key is not None:
            if request.claude_api_key.strip():  # Non-empty key
                success = set_encrypted_preference_key(user_id, "claude_api_key", request.claude_api_key.strip())
                if not success:
                    raise HTTPException(status_code=500, detail="Failed to save Claude API key")
            else:  # Empty key - remove it
                success = set_encrypted_preference_key(user_id, "claude_api_key", None)
                if not success:
                    logger.warning(f"Failed to remove Claude API key for user {user_id}")
        
        # Handle Asana token if provided
        if request.asana_access_token is not None:
            if request.asana_access_token.strip():  # Non-empty token
                success = set_encrypted_preference_key(user_id, "asana_access_token", request.asana_access_token.strip())
                if not success:
                    raise HTTPException(status_code=500, detail="Failed to save Asana token")
            else:  # Empty token - remove it
                success = set_encrypted_preference_key(user_id, "asana_access_token", None)
                if not success:
                    logger.warning(f"Failed to remove Asana token for user {user_id}")
        
        return {"message": "API tokens updated successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected exception in update_api_tokens: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update API tokens")

@app.get("/preferences/tokens")
async def get_api_tokens(current_user: Dict = Depends(get_current_user)):
    """Get the user's API token status."""
    try:
        user_id = current_user["sub"]
        
        logger.info(f"🔍 Checking token status for user {user_id}")
        
        # Get both tokens
        claude_token = get_decrypted_preference_key(user_id, 'claude_api_key')
        asana_token = get_decrypted_preference_key(user_id, 'asana_access_token')
        
        logger.info(f"  Claude token present: {claude_token is not None and claude_token != '' and claude_token != 'None'}")
        logger.info(f"  Asana token present: {asana_token is not None and asana_token != '' and asana_token != 'None'}")
        
        # Updated logic to handle both None and string "None"
        has_claude = claude_token is not None and claude_token != "None" and claude_token != ""
        has_asana = asana_token is not None and asana_token != "None" and asana_token != ""
        
        logger.info(f"  Updated logic results:")
        logger.info(f"    has_claude_token: {has_claude} (checks: not None, not 'None', not empty)")
        logger.info(f"    has_asana_token: {has_asana} (checks: not None, not 'None', not empty)")
        
        # Show what old logic would have given for comparison
        old_has_claude = claude_token is not None
        old_has_asana = asana_token is not None
        logger.info(f"  Old logic would have given:")
        logger.info(f"    has_claude_token: {old_has_claude}, has_asana_token: {old_has_asana}")
        
        return {
            "has_claude_token": has_claude,
            "has_asana_token": has_asana
        }
    except Exception as e:
        logger.error(f"Error getting tokens: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/user/timezone")
async def set_user_timezone_api(
    request: SetTimezoneRequest,
    current_user: dict = Depends(get_current_user)
):
    user_id = current_user.get("sub")
    if not user_id:
        # This should ideally not be reached if Depends(get_current_user) works as expected
        raise HTTPException(status_code=401, detail="User not authenticated")

    success, message = set_user_timezone(user_id, request.timezone)
    if success:
        logger.debug(f"Successfully set timezone for user {user_id} via API: {request.timezone}")
        return {"status": "success", "message": message}
    else:
        # set_user_timezone already logs detailed errors
        # We return a 400 if the timezone string was invalid or if saving failed
        logger.warning(f"Failed to set timezone for user {user_id} via API: {message}")
        raise HTTPException(status_code=400, detail=message)

# ================== USER PREFERENCE ENDPOINTS ==================

@app.get("/user/preference")
async def get_user_preference(
    key: str,
    current_user: Dict = Depends(get_current_user)
):
    """Get a specific user preference value"""
    try:
        user_id = current_user.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="User not authenticated")
        
        # Validate the preference key
        if key not in ALLOWED_PREFERENCE_KEYS:
            raise HTTPException(status_code=400, detail=f"Preference key '{key}' is not allowed")
        
        # Ensure user and preferences exist
        ensure_user_and_prefs(user_id)
        
        # Get the preference value (from unencrypted preferences)
        value = get_preference(user_id, key)
        
        logger.info(f"Retrieved preference '{key}' for user {user_id}")
        return value  # Return the value directly (can be None)
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting user preference '{key}' for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get user preference")

@app.post("/user/preference")
async def set_user_preference(
    key: str,
    request: Request,  # Get the raw request to read the body
    current_user: Dict = Depends(get_current_user)
):
    """Set a specific user preference value"""
    try:
        user_id = current_user.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="User not authenticated")
        
        # Validate the preference key
        if key not in ALLOWED_PREFERENCE_KEYS:
            raise HTTPException(status_code=400, detail=f"Preference key '{key}' is not allowed")
        
        # Ensure user and preferences exist
        ensure_user_and_prefs(user_id)
        
        # Read the value from the request body
        body = await request.body()
        value = body.decode('utf-8')
        
        # Set the preference value (in unencrypted preferences)
        success = set_preference(user_id, key, value)
        
        if not success:
            raise HTTPException(status_code=500, detail="Failed to save user preference")
        
        logger.info(f"Set preference '{key}' for user {user_id}")
        return {"status": "success", "message": f"Preference '{key}' updated successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error setting user preference '{key}' for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to set user preference")

# ================== SYNC HELPER FUNCTIONS ==================

def get_last_sync_timestamp(user_id: str, entity_type: str, entity_id: Optional[int] = None) -> Optional[str]:
    """Get the last sync timestamp for a user and entity type"""
    try:
        query = supabase.table("sync_metadata")\
            .select("last_sync_timestamp")\
            .eq("user_id", user_id)\
            .eq("entity_type", entity_type)
        
        if entity_id is not None:
            query = query.eq("entity_id", entity_id)
        else:
            query = query.is_("entity_id", "null")
        
        result = query.execute()
        if result.data:
            return result.data[0]["last_sync_timestamp"]
        return None
    except Exception as e:
        logger.error(f"Error getting last sync timestamp for user {user_id}, entity {entity_type}: {e}")
        return None

def update_last_sync_timestamp(user_id: str, entity_type: str, timestamp: str, entity_id: Optional[int] = None):
    """Update the last sync timestamp for a user and entity type"""
    try:
        data = {
            "user_id": user_id,
            "entity_type": entity_type,
            "last_sync_timestamp": timestamp,
            "entity_id": entity_id
        }
        
        # Use upsert to insert or update
        result = supabase.table("sync_metadata").upsert(data).execute()
        logger.info(f"Updated sync timestamp for user {user_id}, entity {entity_type}: {timestamp}")
        return True
    except Exception as e:
        logger.error(f"Error updating sync timestamp for user {user_id}, entity {entity_type}: {e}")
        return False

@app.get("/sync/metadata")
async def get_sync_metadata(current_user: Dict = Depends(get_current_user)):
    """Get sync metadata for the current user"""
    try:
        user_id = current_user.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="User not authenticated")
        
        result = supabase.table("sync_metadata")\
            .select("*")\
            .eq("user_id", user_id)\
            .execute()
        
        return {"sync_metadata": result.data if result.data else []}
    except Exception as e:
        logger.error(f"Error getting sync metadata: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get sync metadata")

@app.post("/sync/metadata")
async def update_sync_metadata(
    entity_type: str,
    timestamp: str,
    entity_id: Optional[int] = None,
    current_user: Dict = Depends(get_current_user)
):
    """Update sync metadata for the current user"""
    try:
        user_id = current_user.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="User not authenticated")
        
        success = update_last_sync_timestamp(user_id, entity_type, timestamp, entity_id)
        if not success:
            raise HTTPException(status_code=500, detail="Failed to update sync metadata")
        
        return {"success": True, "message": "Sync metadata updated"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating sync metadata: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to update sync metadata")

# ================== CONVERSATION HELPER FUNCTIONS ==================
# resolve_conversation_id now lives in database.py (imported above).

# ================== CONVERSATION ENDPOINTS ==================

@app.get("/conversations")
async def get_conversations(
    since: Optional[str] = None,  # ISO timestamp string for incremental sync
    current_user: Dict = Depends(get_current_user)
):
    """Get conversations for the current user with optional incremental sync"""
    try:
        user_id = current_user.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="User not authenticated")
        
        logger.debug(f"Getting conversations for user {user_id}, since: {since}")
        
        # Decide the sync filter up front; the builder itself is created fresh per page
        # because postgrest's .range() mutates the builder's params in place.
        updated_since = None
        exclude_deleted = False
        if since:
            try:
                # Parse the timestamp and filter for records updated after it
                since_timestamp = datetime.fromisoformat(since.replace('Z', '+00:00'))
                # Use slightly older timestamp to avoid edge case timing issues
                # Go back 1 second to catch any conversations that might be missed due to timing precision
                adjusted_timestamp = since_timestamp - timedelta(seconds=1)
                updated_since = adjusted_timestamp.isoformat()
                logger.info(f"Incremental sync: fetching conversations updated since {adjusted_timestamp} (original: {since_timestamp}, includes deleted)")
                # Note: For incremental sync, we include deleted conversations so client can handle deletions
            except ValueError as e:
                logger.warning(f"Invalid 'since' timestamp format: {since}, error: {e}")
                # Fall back to full sync if timestamp is invalid
        else:
            # For full sync (no 'since'), exclude deleted conversations
            exclude_deleted = True
            logger.debug(f"Full sync: excluding deleted conversations")

        def build_query():
            q = supabase.table('conversations')\
                .select('*')\
                .eq('user_id', user_id)\
                .order('updated_at', desc=True)\
                .order('id', desc=True)  # unique tiebreaker so offset paging is stable
            if updated_since is not None:
                q = q.gte('updated_at', updated_since)
            if exclude_deleted:
                q = q.is_('deleted_at', 'null')
            return q

        # PostgREST caps a select at 1000 rows, so page until a short page arrives
        page_size = 1000
        conversations = []
        start = 0
        while True:
            page = build_query().range(start, start + page_size - 1).execute()
            page_rows = page.data if page.data else []
            conversations.extend(page_rows)
            if len(page_rows) < page_size:
                break
            start += page_size

        # Log detailed information about what we're returning
        if conversations:
            logger.info(f"Found {len(conversations)} conversations for user {user_id}:")
            for conv in conversations[:3]:  # Log first 3 conversations
                logger.info(f"  - ID {conv['id']}: '{conv['title'][:30]}...' updated_at: {conv['updated_at']}")
        
        # Return with server timestamp for next incremental sync
        result = {
            'conversations': conversations,
            'server_timestamp': datetime.utcnow().isoformat() + 'Z',
            'is_incremental': since is not None,
            'count': len(conversations)
        }
        
        logger.debug(f"Returning {len(conversations)} conversations (incremental: {since is not None})")
        return result
        
    except Exception as e:
        logger.error(f"Error getting conversations: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get conversations")

@app.post("/conversations", response_model=ConversationResponse)
async def create_conversation(
    conversation: ConversationCreate,
    current_user: Dict = Depends(get_current_user)
):
    """Create a new conversation for the authenticated user"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    try:
        # Insert new conversation
        result = supabase.table("conversations").insert({
            "user_id": user_id,
            "title": conversation.title,
            "source": conversation.source,
            "google_session_id": conversation.google_session_id,
            **({"client_chat_id": conversation.client_chat_id} if conversation.client_chat_id else {})
        }).execute()
        
        if not result.data:
            raise HTTPException(status_code=500, detail="Failed to create conversation")
        
        row = result.data[0]
        return ConversationResponse(
            id=row["id"],
            user_id=row["user_id"],
            title=row["title"],
            created_at=row["created_at"],
            last_message_time=row["last_message_time"],
            source=row["source"],
            google_session_id=row.get("google_session_id"),
            deleted_at=row.get("deleted_at"),
            client_chat_id=row["client_chat_id"]
        )
    except Exception as e:
        logger.error(f"Error creating conversation for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to create conversation")

@app.get("/conversations/{conversation_ref}", response_model=ConversationResponse)
async def get_conversation(
    conversation_ref: str,
    current_user: Dict = Depends(get_current_user)
):
    """Get a specific conversation by ID (user must own it)"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    try:
        # Resolve the actual conversation ID (handles integer ids and client_chat_ids)
        actual_conversation_id = resolve_conversation_id(conversation_ref, user_id)
        if actual_conversation_id is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        # Fetch the full conversation data
        result = supabase.table("conversations")\
            .select("*")\
            .eq("id", actual_conversation_id)\
            .eq("user_id", user_id)\
            .is_("deleted_at", "null")\
            .execute()
        
        if not result.data:
            raise HTTPException(status_code=404, detail="Conversation not found")
        
        row = result.data[0]
        return ConversationResponse(
            id=row["id"],
            user_id=row["user_id"],
            title=row["title"],
            created_at=row["created_at"],
            last_message_time=row["last_message_time"],
            source=row["source"],
            google_session_id=row.get("google_session_id"),
            deleted_at=row.get("deleted_at"),
            client_chat_id=row["client_chat_id"]
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting conversation {conversation_ref} for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get conversation")

@app.put("/conversations/{conversation_ref}", response_model=ConversationResponse)
async def update_conversation(
    conversation_ref: str,
    update_data: ConversationUpdate,
    current_user: Dict = Depends(get_current_user)
):
    """Update conversation title (user must own it)"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    try:
        # Build update dict
        updates = {}
        if update_data.title is not None:
            updates["title"] = update_data.title
        
        if not updates:
            # No updates provided, just return current conversation
            return await get_conversation(conversation_ref, current_user)

        # Resolve the actual conversation ID (handles integer ids and client_chat_ids)
        actual_conversation_id = resolve_conversation_id(conversation_ref, user_id)
        if actual_conversation_id is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        
        # Update the conversation
        result = supabase.table("conversations")\
            .update(updates)\
            .eq("id", actual_conversation_id)\
            .eq("user_id", user_id)\
            .is_("deleted_at", "null")\
            .execute()
        
        if not result.data:
            raise HTTPException(status_code=404, detail="Conversation not found")
        
        row = result.data[0]
        return ConversationResponse(
            id=row["id"],
            user_id=row["user_id"],
            title=row["title"],
            created_at=row["created_at"],
            last_message_time=row["last_message_time"],
            source=row["source"],
            google_session_id=row.get("google_session_id"),
            deleted_at=row.get("deleted_at"),
            client_chat_id=row["client_chat_id"]
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating conversation {conversation_ref} for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to update conversation")

@app.delete("/conversations/{conversation_ref}")
async def delete_conversation(
    conversation_ref: str,
    current_user: Dict = Depends(get_current_user)
):
    """Delete a specific conversation by ID (user must own it) - uses soft delete with tombstone record"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    try:
        # Resolve the actual conversation ID (handles integer ids and client_chat_ids)
        actual_conversation_id = resolve_conversation_id(conversation_ref, user_id)
        if actual_conversation_id is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        # Check if already deleted
        verify_result = supabase.table("conversations")\
            .select("deleted_at")\
            .eq("id", actual_conversation_id)\
            .execute()
        
        if verify_result.data and verify_result.data[0].get("deleted_at") is not None:
            raise HTTPException(status_code=404, detail="Conversation not found")  # Already deleted
        
        # Soft delete: set deleted_at timestamp instead of hard delete
        result = supabase.table("conversations").update({
            "deleted_at": "now()"
        }).eq("id", actual_conversation_id).eq("user_id", user_id).execute()
        
        if not result.data:
            raise HTTPException(status_code=404, detail="Conversation not found")
        
        deleted_client_chat_id = client_chat_id_for(actual_conversation_id)
        invalidate_conversation_cache(actual_conversation_id)

        logger.info(f"Successfully soft-deleted conversation {actual_conversation_id} (requested: {conversation_ref}) for user {user_id}")
        return {
            "message": "Conversation deleted successfully",
            "conversation_id": actual_conversation_id,
            "client_chat_id": deleted_client_chat_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting conversation {conversation_ref} for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to delete conversation")

@app.delete("/conversations")
async def delete_all_conversations(current_user: Dict = Depends(get_current_user)):
    """Delete all conversations for the authenticated user"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")

    try:
        # Soft delete all conversations for user by setting deleted_at timestamp
        # This is consistent with single conversation delete behavior
        result = supabase.table("conversations").update({
            "deleted_at": "now()"
        }).eq("user_id", user_id).is_("deleted_at", "null").execute()

        deleted_count = len(result.data) if result.data else 0
        for deleted_row in (result.data or []):
            invalidate_conversation_cache(deleted_row["id"])
        logger.info(f"Successfully soft-deleted {deleted_count} conversations for user {user_id}")

        return {"message": "All conversations deleted successfully", "deleted_count": deleted_count}
    except Exception as e:
        logger.error(f"Error deleting all conversations for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to delete conversations")

@app.put("/conversations/{conversation_ref}/last_message_time")
async def update_conversation_last_message_time(
    conversation_ref: str,
    current_user: Dict = Depends(get_current_user)
):
    """Update the last_message_time for a conversation to now()"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    try:
        # Resolve the actual conversation ID (handles integer ids and client_chat_ids)
        actual_conversation_id = resolve_conversation_id(conversation_ref, user_id)
        if actual_conversation_id is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        # Update the last message time
        result = supabase.table("conversations").update({
            "last_message_time": "now()",
            "updated_at": "now()"  # Critical: update this so incremental sync catches conversation updates
        }).eq("id", actual_conversation_id).eq("user_id", user_id).execute()
        
        if not result.data:
            raise HTTPException(status_code=404, detail="Conversation not found")
        
        return {"message": "Last message time updated"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating last message time for conversation {conversation_ref}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to update last message time")

# ================== MESSAGE ENDPOINTS ==================

@app.get("/conversations/{conversation_ref}/messages")
async def get_messages(
    conversation_ref: str,
    since_timestamp: Optional[float] = None,  # Unix timestamp for incremental sync
    current_user: Dict = Depends(get_current_user)
):
    """Get messages for a conversation with optional incremental sync"""
    from datetime import datetime
    
    try:
        user_id = current_user.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="User not authenticated")
        
        logger.info(f"Getting messages for conversation {conversation_ref}, user {user_id}, since_timestamp: {since_timestamp}")

        # Resolve the actual conversation ID (handles integer ids and client_chat_ids)
        actual_conversation_id = resolve_conversation_id(conversation_ref, user_id)
        if actual_conversation_id is None:
            logger.warning(f"No conversation found for conversation ref {conversation_ref}")
            raise HTTPException(status_code=404, detail="Conversation not found")
        
        # Build the messages query - explicitly select fields including cancelled
        # Include ALL messages (including cancelled ones) so client can handle them appropriately
        # Filter out tool messages and hidden system messages - only send user-visible text to the Android client
        query = supabase.table("messages")\
            .select("id, conversation_id, content, message_sender, content_type, timestamp, updated_at, request_id, cancelled")\
            .eq("conversation_id", actual_conversation_id)\
            .neq("content_type", "tool_use")\
            .neq("content_type", "tool_result")\
            .neq("content_type", "hidden_text")\
            .order("timestamp", desc=False)
        
        # Add incremental sync filter if provided
        if since_timestamp:
            # Convert Unix timestamp to ISO format for Supabase
            since_datetime = datetime.fromtimestamp(since_timestamp).isoformat()
            # Use OR to catch both new messages and updates (like cancellations)
            query = query.or_(f"timestamp.gt.{since_datetime},updated_at.gt.{since_datetime}")
            logger.info(f"Incremental sync: fetching messages created or updated since {since_datetime}")
        
        
        response = query.execute()
        messages = response.data if response.data else []
        
        # Log raw messages from database
        logger.info(f"Fetched {len(messages)} messages from database for conversation {actual_conversation_id} (including cancelled)")
        
        # Update conversation_id in messages to use the actual server-backed ID
        # This ensures clients always receive messages with positive server-backed IDs
        for message in messages:
            message['conversation_id'] = actual_conversation_id
            # Ensure cancelled field is present (None if not cancelled, timestamp if cancelled)
            if 'cancelled' not in message:
                message['cancelled'] = None
            # Map message_sender -> message_type for API compatibility with Android client
            if 'message_sender' in message:
                message['message_type'] = message['message_sender']
                del message['message_sender']
            # Debug logging to diagnose timestamp
            logger.info(f"Message ID {message.get('id')}: type={message.get('message_type')}, cancelled={message.get('cancelled')}, timestamp={message.get('timestamp')}, content_preview={message.get('content', '')[:50]}")
        
        # Return with server timestamp for next incremental sync
        result = {
            'messages': messages,
            'conversation_id': actual_conversation_id,  # Return the resolved server-backed ID, not the parameter
            'server_timestamp': datetime.utcnow().isoformat() + 'Z',
            'is_incremental': since_timestamp is not None,
            'count': len(messages),
            'includes_cancelled': True  # Signal to client that cancelled messages are included
        }
        
        logger.info(f"Returning {len(messages)} messages for conversation {conversation_ref} (incremental: {since_timestamp is not None})")
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting messages for conversation {conversation_ref}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get messages")

@app.post("/messages", response_model=MessageResponse)
async def create_message(
    message: MessageCreate,
    current_user: Dict = Depends(get_current_user)
):
    """Create a new message in a conversation (user must own the conversation)"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    try:
        # A legacy negative client id resolves through the conversation's client_chat_id
        actual_conversation_id = message.conversation_id
        if message.conversation_id < 0:
            actual_conversation_id = resolve_conversation_id(message.conversation_id, user_id)
            if actual_conversation_id is not None:
                logger.info(f"Creating message for client chat id {message.conversation_id}, real ID {actual_conversation_id}")
            else:
                raise HTTPException(status_code=404, detail="Conversation not found")
        else:
            # First verify user owns the conversation
            conv_result = supabase.table("conversations").select("id").eq("id", message.conversation_id).eq("user_id", user_id).execute()
            if not conv_result.data:
                raise HTTPException(status_code=404, detail="Conversation not found")
        
        # Create the message with the actual conversation ID
        message_data = {
            "conversation_id": actual_conversation_id,
            "content": message.content,
            "message_sender": message.message_type,  # Note: message_type field from client maps to message_sender in DB
            "content_type": "text",  # REST API only supports text messages for now
            "request_id": message.request_id
        }
        
        # Include timestamp if provided to preserve message order
        if message.timestamp:
            message_data["timestamp"] = message.timestamp
            logger.info(f"Using client-provided timestamp for message: {message.timestamp}")
        else:
            logger.info(f"No timestamp provided for message, will use database default")
        
        # Log the data being sent to database
        logger.info(f"Inserting message to database with data: {json.dumps(message_data, default=str)}")
        
        result = supabase.table("messages").insert(message_data).execute()
        
        # Log what was actually saved
        if result.data:
            saved_msg = result.data[0]
            logger.info(f"Message saved to database - ID: {saved_msg.get('id')}, timestamp from DB: {saved_msg.get('timestamp')}, request_id: {saved_msg.get('request_id')}")
        
        if not result.data:
            raise HTTPException(status_code=500, detail="Failed to create message")
        
        row = result.data[0]
        return MessageResponse(
            id=row["id"],
            conversation_id=row["conversation_id"],
            content=row["content"],
            message_type=row["message_sender"],
            timestamp=row["timestamp"],
            request_id=row.get("request_id")
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating message: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to create message")

@app.get("/conversations/{conversation_ref}/messages/count")
async def get_message_count(
    conversation_ref: str,
    current_user: Dict = Depends(get_current_user)
):
    """Get the count of messages in a conversation"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    try:
        # Resolve the actual conversation ID (handles integer ids and client_chat_ids)
        actual_conversation_id = resolve_conversation_id(conversation_ref, user_id)
        if actual_conversation_id is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        # Get message count
        result = supabase.table("messages").select("id", count="exact").eq("conversation_id", actual_conversation_id).execute()
        
        return {"count": result.count}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting message count for conversation {conversation_ref}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get message count")

@app.post("/conversations/{conversation_ref}/check-retry")
async def check_and_retry_failed_messages(
    conversation_ref: str,
    current_user: Dict = Depends(get_current_user)
):
    """Check for error messages and retry getting assistant response from Claude"""
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")
    
    try:
        # Resolve the actual conversation ID (handles integer ids and client_chat_ids)
        actual_conversation_id = resolve_conversation_id(conversation_ref, user_id)
        if actual_conversation_id is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        # Get all messages for this conversation
        result = supabase.table("messages")\
            .select("*")\
            .eq("conversation_id", actual_conversation_id)\
            .order("timestamp", desc=False)\
            .execute()
        
        if not result.data:
            return {"retried": False, "reason": "No messages in conversation"}
        
        messages = result.data
        
        # Find the last message
        if messages:
            last_message = messages[-1]
            
            # Check if it's an error message (ASSISTANT type with JSON error content)
            if last_message.get("message_sender") == "ASSISTANT":
                try:
                    content = json.loads(last_message.get("content", ""))
                    if content.get("type") == "error":
                        error_code = content.get("code")
                        request_id = content.get("request_id")

                        logger.info(f"Found error message with code {error_code}, will retry getting assistant response")

                        # Find the user message before this error
                        user_message_content = None
                        for i in range(len(messages) - 2, -1, -1):
                            if messages[i].get("message_sender") == "USER":
                                user_message_content = messages[i].get("content")
                                break
                        
                        if user_message_content:
                            # Delete the error message immediately to prevent duplicate retries
                            logger.info(f"Deleting error message {last_message.get('id')} before retry")
                            supabase.table("messages")\
                                .delete()\
                                .eq("id", last_message.get("id"))\
                                .execute()
                            
                            # Create a temporary session ID for this retry
                            session_id = f"retry_{actual_conversation_id}_{int(time.time())}"
                            
                            # Build conversation history in chat session (exclude the error message)
                            chat_messages = []
                            for msg in messages[:-1]:  # Exclude the last error message
                                if msg.get("message_sender") == "USER":
                                    chat_messages.append({"role": "user", "content": msg.get("content")})
                                elif msg.get("message_sender") == "ASSISTANT":
                                    # Skip if it's an error message
                                    try:
                                        msg_content = json.loads(msg.get("content", ""))
                                        if msg_content.get("type") != "error":
                                            chat_messages.append({"role": "assistant", "content": msg.get("content")})
                                    except:
                                        # Regular assistant message
                                        chat_messages.append({"role": "assistant", "content": msg.get("content")})
                            
                            # Set up the chat session for retry
                            await set_chat_messages(session_id, chat_messages)
                            
                            # Get the anthropic client using the standard method
                            current_anthropic_client = await get_anthropic_client(user_id)
                            if not current_anthropic_client:
                                logger.warning(f"No Claude API key configured for user {user_id}")
                                return {
                                    "retried": False,
                                    "reason": "No Claude API key configured",
                                    "error_code": "CLAUDE_API_KEY_MISSING"
                                }
                            
                            try:
                                # Call Claude API using the same approach as process_message_task
                                logger.info(f"Calling Claude API to retry message for conversation {actual_conversation_id}")
                                
                                # For retry, we don't need streaming (simpler error handling)
                                retry_coroutine = await call_claude_api(
                                    current_anthropic_client,
                                    session_id,
                                    stream=False,  # No streaming for retries
                                    conversation_id=actual_conversation_id,
                                    user_id=user_id
                                )
                                
                                # Create task to avoid coroutine reuse
                                retry_task = asyncio.create_task(retry_coroutine)
                                
                                # Use timeout like in normal flow
                                response = await asyncio.wait_for(retry_task, timeout=60.0)
                                
                                # Extract text response (skip server_tool_use/web_search_tool_result blocks)
                                assistant_response = ""
                                for block in (response.content or []):
                                    if block.type == 'text':
                                        assistant_response = block.text
                                        break
                                
                                if assistant_response:
                                    # Save the new assistant response (error message already deleted)
                                    logger.info(f"Saving new assistant response for conversation {actual_conversation_id}")
                                    local_objects = redis_managers.get("local_objects") if redis_managers else None
                                    save_result = save_message_to_db(
                                        user_id=user_id,
                                        conversation_id=actual_conversation_id,
                                        content=assistant_response,
                                        message_sender="ASSISTANT",
                                        request_id=request_id,
                                        content_type="text",
                                        local_objects=local_objects
                                    )

                                    if save_result:
                                        saved_conversation_id, message_id, cancelled_ids, _ts = save_result
                                        logger.info(f"Successfully saved assistant response as message {message_id}")
                                        
                                        return {
                                            "retried": True,
                                            "reason": "Successfully got assistant response",
                                            "response": assistant_response,
                                            "message_id": message_id
                                        }
                                    else:
                                        logger.error(f"Failed to save assistant response to database")
                                        return {
                                            "retried": False,
                                            "reason": "Failed to save response to database"
                                        }
                                else:
                                    logger.warning(f"Got empty response from Claude")
                                    return {
                                        "retried": False,
                                        "reason": "Got empty response from Claude"
                                    }
                                    
                            except AuthenticationError as auth_error:
                                logger.warning(f"Claude authentication failed during retry: {str(auth_error)}")
                                # Re-save the error message since we deleted it
                                error_content = json.dumps({
                                    "type": "error",
                                    "code": "CLAUDE_AUTHENTICATION_ERROR",
                                    "message": f"Claude API authentication failed: {str(auth_error)}. Please check your Claude API Key in settings.",
                                    "request_id": request_id
                                })
                                local_objects = redis_managers.get("local_objects") if redis_managers else None
                                save_message_to_db(
                                    user_id=user_id,
                                    conversation_id=actual_conversation_id,
                                    content=error_content,
                                    message_sender="ASSISTANT",
                                    request_id=request_id,
                                    content_type="text",
                                    local_objects=local_objects
                                )
                                return {
                                    "retried": False,
                                    "reason": "Claude authentication still failing",
                                    "error": str(auth_error)
                                }
                            except Exception as api_error:
                                logger.error(f"Claude API error during retry: {str(api_error)}")
                                # Re-save error message with new error (since we deleted the old one)
                                new_error_content = json.dumps({
                                    "type": "error",
                                    "code": "CLAUDE_API_ERROR",
                                    "message": f"Claude API error: {str(api_error)}",
                                    "request_id": request_id
                                })
                                local_objects = redis_managers.get("local_objects") if redis_managers else None
                                save_message_to_db(
                                    user_id=user_id,
                                    conversation_id=actual_conversation_id,
                                    content=new_error_content,
                                    message_sender="ASSISTANT",
                                    request_id=request_id,
                                    content_type="text",
                                    local_objects=local_objects
                                )
                                
                                return {
                                    "retried": False,
                                    "reason": "Claude API error",
                                    "error": str(api_error)
                                }
                        else:
                            return {"retried": False, "reason": "No user message found to retry"}
                            
                except json.JSONDecodeError:
                    # Not a JSON error message, it's a regular assistant message
                    pass
        
        return {"retried": False, "reason": "No error message found"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error checking for retry in conversation {conversation_ref}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to check for retry")

@app.get("/requests/{request_id}/state")
async def get_request_state_endpoint(
    request_id: str,
    current_user: dict = Depends(get_current_user)
):
    """Get the state of a specific request"""
    state = await get_request_state(request_id)
    if not state:
        raise HTTPException(status_code=404, detail="Request state not found")
    
    # Verify the request belongs to the current user
    if state.get("metadata", {}).get("user_id") != current_user.get("sub"):
        raise HTTPException(status_code=403, detail="Access denied")
    
    return state

@app.get("/api/conversations/{conversation_ref}/pending-requests")
async def get_conversation_pending_requests(
    conversation_ref: str,
    current_user: dict = Depends(get_current_user)
):
    """Check if there are any in-flight requests for a conversation.
    Used by the Android client to restore the thinking indicator after navigation."""
    user_id = current_user.get("sub")

    try:
        conversation_id = resolve_conversation_id(conversation_ref, user_id)
        if conversation_id is None:
            # Client polls this after navigation; an unknown ref is just "nothing pending"
            return {"has_pending": False, "request_ids": []}
        client_chat_id = client_chat_id_for(conversation_id)
        if client_chat_id is None:
            logger.warning(f"No client_chat_id for conversation {conversation_id}; reporting nothing pending")
            return {"has_pending": False, "request_ids": []}
        # Active requests are tracked under the chat's session, keyed by client_chat_id
        session_id = conversation_keys.session_id(user_id, client_chat_id)
        active_request_ids = set(await get_active_requests(session_id))

        # Filter to only truly pending/processing requests
        pending_ids = []
        for request_id in active_request_ids:
            state = await get_request_state(request_id)
            # Include if no state record (still active) or state is not terminal
            if state is None or state.get("state") not in ("completed", "failed", "timeout"):
                pending_ids.append(request_id)

        return {
            "has_pending": len(pending_ids) > 0,
            "request_ids": pending_ids
        }
    except Exception as e:
        logger.error(f"Error checking pending requests for conversation {conversation_id}: {str(e)}")
        return {"has_pending": False, "request_ids": []}


# Dump reasons that should NOT trigger the Android autofix pipeline.
# Autofix targets client-side Android bugs; rage shakes are usually UX feedback,
# server_error_5xx reports describe server-side failures (handled separately), and
# process_death rows are diagnostic post-mortems (native crash / ANR / low-memory)
# that autofix can't act on.
NON_AUTOFIX_DUMP_REASONS = {"rage_shake", "server_error_5xx", "process_death"}


@app.post("/ui-dumps", response_model=UiDumpResponse)
async def create_ui_dump(
    ui_dump: UiDumpCreate,
    current_user: Dict = Depends(get_current_user)
):
    """
    Upload a UI hierarchy dump from the screen agent when navigation fails.
    Used for debugging and improving screen agent code.
    """
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")

    try:
        # Build the insert data
        insert_data = {
            "user_id": user_id,
            "dump_reason": ui_dump.dump_reason,
            "ui_hierarchy": ui_dump.ui_hierarchy or "",
        }

        # Add optional fields if provided
        if ui_dump.error_message:
            insert_data["error_message"] = ui_dump.error_message
        if ui_dump.package_name:
            insert_data["package_name"] = ui_dump.package_name
        if ui_dump.device_model:
            insert_data["device_model"] = ui_dump.device_model
        if ui_dump.device_manufacturer:
            insert_data["device_manufacturer"] = ui_dump.device_manufacturer
        if ui_dump.android_version:
            insert_data["android_version"] = ui_dump.android_version
        if ui_dump.screen_width:
            insert_data["screen_width"] = ui_dump.screen_width
        if ui_dump.screen_height:
            insert_data["screen_height"] = ui_dump.screen_height
        if ui_dump.app_version:
            insert_data["app_version"] = ui_dump.app_version
        if ui_dump.conversation_id:
            insert_data["conversation_id"] = ui_dump.conversation_id
        if ui_dump.recent_actions:
            insert_data["recent_actions"] = ui_dump.recent_actions
        if ui_dump.screen_agent_context:
            insert_data["screen_agent_context"] = ui_dump.screen_agent_context
        if ui_dump.is_emulator is not None:
            insert_data["is_emulator"] = ui_dump.is_emulator
        if ui_dump.expected_failure:
            insert_data["expected_failure"] = True

        # Insert into Supabase
        result = supabase.table("screen_agent_ui_dumps").insert(insert_data).execute()

        if not result.data:
            raise HTTPException(status_code=500, detail="Failed to save UI dump")

        row = result.data[0]
        logger.info(f"Saved UI dump for user {user_id}: reason={ui_dump.dump_reason}, id={row['id']}")

        # Trigger auto-fix pipeline for screen agent errors.
        # Skip for rage shakes, server-side error reports, and emulator dumps (dev/CI noise).
        # Autofix targets Android client bugs; server-side 5xx reports don't belong in that loop.
        if ui_dump.dump_reason not in NON_AUTOFIX_DUMP_REASONS and not ui_dump.is_emulator and not ui_dump.expected_failure:
            asyncio.create_task(schedule_autofix_trigger())
        else:
            logger.info(
                f"Skipping autofix trigger for UI dump id={row['id']} "
                f"(reason={ui_dump.dump_reason}, is_emulator={ui_dump.is_emulator}, "
                f"expected_failure={ui_dump.expected_failure})"
            )

        return UiDumpResponse(
            id=row["id"],
            created_at=row["created_at"]
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error saving UI dump for user {user_id}: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to save UI dump")


@app.post("/wake-word-audio", response_model=WakeWordAudioResponse)
async def upload_wake_word_audio(
    file: UploadFile = File(...),
    phrase: str = Form(...),
    confidence: str = Form(...),
    accepted: str = Form(...),
    timestamp: str = Form(...),
    raw_vosk_json: str = Form(...),
    classifier_score: str = Form(default="-1.0"),
    verifier_cosine: str = Form(default=""),
    verifier_decision: str = Form(default=""),
    outcome: str = Form(default="fired"),
    current_user: Dict = Depends(get_current_user)
):
    """
    Upload a wake word detection audio clip with metadata.
    Audio is stored in Supabase Storage, metadata in database.
    """
    user_id = current_user.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="User not authenticated")

    try:
        file_content = await file.read()
        file_size = len(file_content)

        storage_path = f"wake_word_audio/{user_id}/{file.filename}"

        supabase.storage.from_("wake-word-audio").upload(
            path=storage_path,
            file=file_content,
            file_options={"content-type": "audio/wav"}
        )

        confidence_val = float(confidence)
        accepted_val = accepted.lower() == "true"
        timestamp_val = int(timestamp)
        classifier_score_val = float(classifier_score)
        # Empty string means "not applicable" (e.g. voice match off) → store NULL.
        verifier_cosine_val = float(verifier_cosine) if verifier_cosine else None
        verifier_decision_val = verifier_decision if verifier_decision else None
        outcome_val = outcome if outcome else "fired"

        insert_data = {
            "user_id": user_id,
            "phrase": phrase,
            "confidence": confidence_val,
            "accepted": accepted_val,
            "detection_timestamp": timestamp_val,
            "raw_vosk_json": raw_vosk_json,
            "storage_path": storage_path,
            "file_size_bytes": file_size,
            "classifier_score": classifier_score_val,
            "verifier_cosine": verifier_cosine_val,
            "verifier_decision": verifier_decision_val,
            "outcome": outcome_val,
        }

        result = supabase.table("wake_word_audio_clips").insert(insert_data).execute()

        if not result.data:
            raise HTTPException(status_code=500, detail="Failed to save audio clip metadata")

        row = result.data[0]
        logger.info(f"Saved wake word audio for user {user_id}: phrase={phrase}, classifier_score={classifier_score_val}, accepted={accepted_val}, outcome={outcome_val}, verifier_cosine={verifier_cosine_val}, verifier_decision={verifier_decision_val}, id={row['id']}")

        return WakeWordAudioResponse(
            id=row["id"],
            created_at=row["created_at"]
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error uploading wake word audio: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to upload audio: {str(e)}")


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])
async def catch_all(path: str, request: Request):
    return JSONResponse({"error": "Not found"}, status_code=404)

async def process_message_task(websocket, session_id, session_conversation_id, user_id, message, request_id, client_chat_id: str, client_message_id=None, client_timestamp=None, device_id=None, is_hidden=False, origin_session_id: Optional[str] = None):
    """Process a single message in a cancellable task.

    `origin_session_id` is the originating socket's per-connection id; it is used only as the
    final broadcast's `exclude_session`, so that socket does not get its own reply twice.

    `session_id` is derived from `client_chat_id` (conversation_keys.session_id), which also keys
    the pub/sub channel and pending-tools counter; none of these change when the row is created.
    `session_conversation_id` is the integer the client knows the chat by (None before the row
    exists); the database id from the USER save (`processing_conversation_id`) is used for DB work.
    """
    # Database id; set from the USER save below
    processing_conversation_id = session_conversation_id

    def outbound_chat_id(conversation_id=None):
        """client_chat_id for outbound payloads: the request's, else looked up from the conversation."""
        if client_chat_id:
            return client_chat_id
        conv = conversation_id if conversation_id is not None else session_conversation_id
        return client_chat_id_for(conv) if conv is not None and conv > 0 else None

    # Helper function to safely send to WebSocket
    async def safe_websocket_send(payload):
        """Send payload to WebSocket, handling disconnection gracefully"""
        try:
            message_json = json.dumps(payload)
            logger.debug(f"Attempting to send WebSocket message (type: {payload.get('type', 'unknown')}, size: {len(message_json)} bytes)")
            await websocket.send_text(message_json)
            logger.debug(f"Successfully sent WebSocket message of type: {payload.get('type', 'unknown')}")
            return True
        except Exception as e:
            logger.warning(f"WebSocket send failed for session {session_id}: {str(e)} - Message type: {payload.get('type', 'unknown')}")
            return False
    
    try:
        # Track request state as pending
        await set_request_state(request_id, "pending", {
            "session_id": session_id,
            "conversation_id": session_conversation_id,
            "user_id": user_id,
            "message": message[:100],  # Store first 100 chars for debugging
            "start_time": time.time()
        })
        
        messages = await get_chat_messages(session_id)

        # Check if conversation history is complete (every tool_use has a tool_result)
        # This handles race conditions where a new message arrives while a tool is executing
        has_incomplete_tool = False
        if len(messages) > 0:
            for i, msg in enumerate(messages):
                if msg.get('role') == 'assistant' and isinstance(msg.get('content'), list):
                    for block in msg['content']:
                        if isinstance(block, dict) and block.get('type') == 'tool_use':
                            # Check if next message is a tool_result for this tool_use
                            tool_use_id = block.get('id')
                            if i + 1 >= len(messages):
                                has_incomplete_tool = True
                                break
                            next_msg = messages[i + 1]
                            if next_msg.get('role') != 'user':
                                has_incomplete_tool = True
                                break
                            next_content = next_msg.get('content', [])
                            if not isinstance(next_content, list):
                                has_incomplete_tool = True
                                break
                            # Check if any block in next message is a tool_result for our tool_use_id
                            has_result = False
                            for result_block in next_content:
                                if isinstance(result_block, dict) and \
                                   result_block.get('type') == 'tool_result' and \
                                   result_block.get('tool_use_id') == tool_use_id:
                                    has_result = True
                                    break
                            if not has_result:
                                has_incomplete_tool = True
                                break
                if has_incomplete_tool:
                    break

        # If we have an existing conversation but no messages in Redis OR incomplete tool execution,
        # populate from database. This handles reconnection scenarios and race conditions.
        # IMPORTANT: Also check for legacy negative client ids that may have messages in DB
        if (len(messages) == 0 or has_incomplete_tool) and session_conversation_id:
            if has_incomplete_tool:
                logger.warning(f"Redis session for conversation {session_conversation_id} has incomplete tool execution, reloading from database")
            elif len(messages) == 0:
                logger.info(f"Redis session empty for conversation {session_conversation_id}, loading history from database")
            validated = await load_validated_messages_from_db(session_conversation_id, session_id)
            if validated is not None:
                messages = validated
        
        logger.info(f"Processing message in session {session_id}, conversation {session_conversation_id}, context length: {len(messages)}")
        
        # Save user message to database and update session_conversation_id
        logger.info(f"About to save user message. Current session_conversation_id: {session_conversation_id}")
        local_objects = redis_managers.get("local_objects") if redis_managers else None
        # Hidden user messages get a distinct content_type so the REST history sync excludes them.
        user_content_type = "hidden_text" if is_hidden else "text"
        save_result = save_message_to_db(user_id, session_conversation_id, message, "USER", request_id, client_chat_id, client_timestamp, content_type=user_content_type, local_objects=local_objects)
        if save_result is None:
            logger.error("Failed to save user message to database")
            error_payload = {
                "type": "error",
                "code": "DATABASE_ERROR",
                "message": "Failed to save message to database",
                "request_id": request_id,
                "client_chat_id": outbound_chat_id(),
            }
            await safe_websocket_send(error_payload)
            return session_conversation_id

        real_conversation_id, user_message_id, cancelled_ids, _ts = save_result
        logger.info(f"After saving user message. Updated session_conversation_id: {real_conversation_id}, message_id: {user_message_id}")
        # Note: USER messages shouldn't have cancelled_ids (only ASSISTANT messages cancel previous ones)

        # Use the row's id for all database operations and message processing. The session,
        # channel and counters stay keyed by client_chat_id, so nothing is renamed here.
        processing_conversation_id = real_conversation_id if real_conversation_id else session_conversation_id

        # Wait for any pending tool executions to complete before processing new message
        # This prevents race conditions where new messages arrive while tools are still executing
        if client_chat_id:
            pending_count = await get_pending_tools_count(client_chat_id)
            if pending_count > 0:
                logger.info(f"Waiting for {pending_count} pending tool(s) to complete before processing new message")
                tools_completed = await wait_for_pending_tools(client_chat_id, timeout_seconds=5.0)
                if tools_completed:
                    logger.info(f"Pending tools completed, will reload history from database")
                else:
                    logger.warning(f"Timeout waiting for pending tools, proceeding anyway")

        # Add message to Redis IMMEDIATELY after getting real conversation ID
        # Use asyncio.shield to protect this from cancellation - MUST complete even if task is cancelled
        try:
            async with chat_sessions_lock:
                # CRITICAL: For new conversations, check if we need to load existing messages first
                # This handles the case where multiple messages were queued offline
                current_messages = await get_chat_messages(session_id)
                if len(current_messages) == 0 and processing_conversation_id:
                    # Try to load any existing messages from the database
                    logger.info(f"Loading existing messages for conversation {processing_conversation_id} before adding new message")
                    try:
                        query = supabase.table("messages")\
                            .select("id, content, message_sender, timestamp, request_id, cancelled, content_type, tool_content")\
                            .eq("conversation_id", processing_conversation_id)\
                            .order("timestamp", desc=False)

                        response = query.execute()
                        db_messages = response.data if response.data else []

                        # Build Redis session from database messages (excluding current message)
                        redis_messages = []
                        # First pass: identify tool_use IDs that have corresponding tool_results
                        tool_use_ids_with_results = set()
                        for msg in db_messages:
                            if msg.get('content_type') == 'tool_result' and msg.get('tool_content'):
                                for block in msg['tool_content']:
                                    if isinstance(block, dict) and block.get('tool_use_id'):
                                        tool_use_ids_with_results.add(block['tool_use_id'])

                        # Second pass: build messages, skipping incomplete tool_use blocks
                        for msg in db_messages:
                            # Skip cancelled messages and the current message (by request_id)
                            if msg.get('cancelled') or msg.get('request_id') == request_id:
                                continue

                            content_type = msg.get('content_type', 'text')
                            tool_content = msg.get('tool_content')

                            # Handle tool_use messages - skip if no corresponding tool_result
                            if content_type == 'tool_use' and tool_content:
                                tool_use_id = None
                                for block in tool_content:
                                    if isinstance(block, dict) and block.get('id'):
                                        tool_use_id = block['id']
                                        break

                                if tool_use_id and tool_use_id not in tool_use_ids_with_results:
                                    logger.warning(f"Skipping incomplete tool_use (no result): {tool_use_id}")
                                    continue

                                redis_messages.append({"role": "assistant", "content": tool_content, "_timestamp": msg.get('timestamp')})
                            elif content_type == 'tool_result' and tool_content:
                                redis_messages.append({"role": "user", "content": tool_content, "_timestamp": msg.get('timestamp')})
                            # Handle regular text messages
                            elif msg['message_sender'] == 'USER':
                                redis_messages.append({"role": "user", "content": msg['content'], "_timestamp": msg.get('timestamp')})
                            elif msg['message_sender'] == 'ASSISTANT':
                                redis_messages.append({"role": "assistant", "content": msg['content'], "_timestamp": msg.get('timestamp')})

                        if redis_messages:
                            await set_chat_messages(session_id, redis_messages)
                            logger.info(f"Pre-loaded {len(redis_messages)} existing messages into Redis session")
                    except Exception as e:
                        logger.error(f"Failed to pre-load existing messages: {e}")
                        # Continue without context rather than fail

                # No separator needed - USER messages with tool_result will naturally merge with
                # subsequent user messages, and the tool_result will remain first in the merged content
                # Now add the current message (with client_timestamp to ensure correct ZSET ordering)
                await asyncio.shield(add_chat_message(session_id, {"role": "user", "content": message}, timestamp=client_timestamp))
                logger.info(f"Added current message to Redis session for conversation {processing_conversation_id}")

                # CRITICAL: After adding message, check if Redis now has incomplete tool_use blocks
                # This handles race condition where tool_result was just saved to DB but not in Redis
                current_redis_messages = await get_chat_messages(session_id)
                has_incomplete_after_add = False
                for i, msg in enumerate(current_redis_messages):
                    if msg.get('role') == 'assistant' and isinstance(msg.get('content'), list):
                        for block in msg['content']:
                            if isinstance(block, dict) and block.get('type') == 'tool_use':
                                tool_use_id = block.get('id')
                                if i + 1 >= len(current_redis_messages):
                                    has_incomplete_after_add = True
                                    break
                                next_msg = current_redis_messages[i + 1]
                                if next_msg.get('role') != 'user':
                                    has_incomplete_after_add = True
                                    break
                                next_content = next_msg.get('content', [])
                                if not isinstance(next_content, list):
                                    has_incomplete_after_add = True
                                    break
                                has_result = False
                                for result_block in next_content:
                                    if isinstance(result_block, dict) and \
                                       result_block.get('type') == 'tool_result' and \
                                       result_block.get('tool_use_id') == tool_use_id:
                                        has_result = True
                                        break
                                if not has_result:
                                    has_incomplete_after_add = True
                                    break
                    if has_incomplete_after_add:
                        break

                # If Redis has incomplete tools after adding message, reload from DB
                if has_incomplete_after_add and processing_conversation_id:
                    logger.warning(f"Redis has incomplete tool_use after adding message, reloading from database for conversation {processing_conversation_id}")
                    try:
                        query = supabase.table("messages")\
                            .select("id, content, message_sender, timestamp, request_id, cancelled, content_type, tool_content")\
                            .eq("conversation_id", processing_conversation_id)\
                            .order("timestamp", desc=False)

                        response = query.execute()
                        db_messages = response.data if response.data else []

                        # Build complete history from DB, skipping incomplete/orphaned tool blocks
                        redis_messages = []
                        tool_use_ids_with_results = set()
                        valid_tool_use_ids = set()

                        # Collect all tool_result IDs
                        for msg in db_messages:
                            if msg.get('content_type') == 'tool_result' and msg.get('tool_content'):
                                for block in msg['tool_content']:
                                    if isinstance(block, dict) and block.get('tool_use_id'):
                                        tool_use_ids_with_results.add(block['tool_use_id'])

                        # Collect valid (non-cancelled) tool_use IDs
                        for msg in db_messages:
                            if not msg.get('cancelled') and msg.get('content_type') == 'tool_use' and msg.get('tool_content'):
                                for block in msg['tool_content']:
                                    if isinstance(block, dict) and block.get('id'):
                                        valid_tool_use_ids.add(block['id'])

                        for msg in db_messages:
                            if msg.get('cancelled'):
                                continue

                            content_type = msg.get('content_type', 'text')
                            tool_content = msg.get('tool_content')

                            if content_type == 'tool_use' and tool_content:
                                tool_use_id = None
                                for block in tool_content:
                                    if isinstance(block, dict) and block.get('id'):
                                        tool_use_id = block['id']
                                        break
                                if tool_use_id and tool_use_id not in tool_use_ids_with_results:
                                    logger.warning(f"Skipping incomplete tool_use in reload: {tool_use_id}")
                                    continue
                                redis_messages.append({"role": "assistant", "content": tool_content, "_timestamp": msg.get('timestamp')})
                            elif content_type == 'tool_result' and tool_content:
                                # Skip orphaned tool_results whose tool_use was cancelled
                                tool_use_id = None
                                for block in tool_content:
                                    if isinstance(block, dict) and block.get('tool_use_id'):
                                        tool_use_id = block['tool_use_id']
                                        break

                                if tool_use_id and tool_use_id not in valid_tool_use_ids:
                                    logger.warning(f"Skipping orphaned tool_result in reload (tool_use was cancelled): {tool_use_id}")
                                    continue

                                redis_messages.append({"role": "user", "content": tool_content, "_timestamp": msg.get('timestamp')})
                            elif msg['message_sender'] == 'USER':
                                redis_messages.append({"role": "user", "content": msg['content'], "_timestamp": msg.get('timestamp')})
                            elif msg['message_sender'] == 'ASSISTANT':
                                redis_messages.append({"role": "assistant", "content": msg['content'], "_timestamp": msg.get('timestamp')})

                        if redis_messages:
                            await set_chat_messages(session_id, redis_messages)
                            logger.info(f"Reloaded {len(redis_messages)} messages from DB to fix incomplete tool execution")
                    except Exception as e:
                        logger.error(f"Failed to reload from DB after incomplete tool detection: {e}")
        except Exception as e:
            logger.error(f"Failed to add message to Redis: {e}")
            # Continue anyway - better to process without full context than to fail

        # Track which message IDs this request is responding to
        # Use processing_conversation_id for database queries
        # CRITICAL: Lock per-conversation to prevent race condition when multiple messages
        # arrive concurrently (e.g. from retry queue). Without this lock, Task B's
        # detect_and_cancel_subset_requests() may run before Task A's set_messages()
        # completes, causing subset detection to miss requests not yet registered in Redis.
        subset_lock = await get_subset_detection_lock(processing_conversation_id)
        async with subset_lock:
            user_message_ids = get_user_message_ids_since_last_bot(processing_conversation_id)
            if redis_managers and "request_messages" in redis_managers:
                await redis_managers["request_messages"].set_messages(
                    request_id, user_message_ids, processing_conversation_id
                )
                logger.info(f"Tracking request {request_id} responding to message IDs: {user_message_ids}")

            # Detect and cancel subset requests
            cancelled_requests = await detect_and_cancel_subset_requests(
                processing_conversation_id, user_message_ids, websocket, session_id,
                new_request_id=request_id
            )
            if cancelled_requests:
                logger.info(f"Cancelled {len(cancelled_requests)} subset requests for conversation {processing_conversation_id}")

        # Check if this task has been marked for cancellation AFTER critical housekeeping
        # All important work (DB save, Redis add) is done, safe to exit if cancelled
        if asyncio.current_task().cancelled():
            logger.info(f"Task for request {request_id} was cancelled after housekeeping")
            await set_request_state(request_id, "cancelled", {
                "session_id": session_id,
                "conversation_id": session_conversation_id,
                "cancelled_before_api": True
            })
            return session_conversation_id

        current_anthropic_client = await get_anthropic_client(user_id)
        if not current_anthropic_client:
            error_payload_key = {
                "type": "error", 
                "code": "CLAUDE_API_KEY_MISSING",
                "message": "Claude API key is not set. Please configure it in settings.",
                "request_id": request_id,
                "conversation_id": session_conversation_id,  # Include conversation_id for client sync
                "client_chat_id": outbound_chat_id(),
            }
            await safe_websocket_send(error_payload_key)
            logger.warning(f"User {user_id} attempted to send message without Claude API key.")
            return session_conversation_id


        # Update state to processing
        await set_request_state(request_id, "processing", {
            "session_id": session_id,
            "conversation_id": session_conversation_id,
            "api_call_start": time.time()
        })

        try:
            # Log the tools being sent to Claude for debugging
            logger.info(f"Sending {len(tools)} tools to Claude")
            logger.debug(f"Tool names: {[tool.get('name') for tool in tools]}")
            # Create the stream/response (auto-detects whether to stream)
            # call_claude_api returns a coroutine that when awaited gives us either:
            # - AsyncStream (when stream=True)
            # - Message response (when stream=False)
            # Use processing_conversation_id for database operations
            api_coroutine = await call_claude_api(current_anthropic_client, session_id, conversation_id=processing_conversation_id, user_id=user_id)
            
            # The coroutine needs to be awaited to get the actual response
            # Create a task so it can be cancelled if needed
            api_task = asyncio.create_task(api_coroutine)
            
            # Await the task with timeout to get the actual stream or response
            api_result = await asyncio.wait_for(api_task, timeout=60.0)
            
            # Debug logging to understand what we got
            logger.info(f"API result type after awaiting: {type(api_result).__name__}, module: {getattr(type(api_result), '__module__', 'unknown')}")
            
            # Now check if we got a streaming response or a regular message
            # AsyncStream is from anthropic module and is for streaming
            # Message is for non-streaming responses (including tool calls)
            is_streaming = (
                type(api_result).__name__ == 'AsyncStream' or
                'AsyncStream' in str(type(api_result)) or
                'AsyncMessageStream' in str(type(api_result))
            ) and type(api_result).__name__ not in ('Message', 'BetaMessage')
            
            if is_streaming:
                logger.info(f"[STREAMING] Processing streaming response for request {request_id}")
                # Store the stream for potential cancellation
                if redis_managers and "local_objects" in redis_managers:
                    await redis_managers["local_objects"].add_stream(request_id, api_result)
                
                # Process streaming response
                full_response = ""
                response = None
                
                try:
                    async for chunk in api_result:
                        # Check for cancellation
                        if asyncio.current_task().cancelled():
                            logger.info(f"Stream cancelled for request {request_id}")
                            break
                        
                        # Handle different chunk types
                        # Skip server_tool_use and web_search_tool_result chunks (web search)
                        # - only extract text for the streaming response
                        if hasattr(chunk, 'type'):
                            if chunk.type == 'content_block_delta' and hasattr(chunk, 'delta'):
                                text_chunk = chunk.delta.text if hasattr(chunk.delta, 'text') else ""
                                full_response += text_chunk

                                # Don't send chunks to client - streaming is only for cancellation support
                                # The complete response will be sent once streaming finishes
                            elif chunk.type == 'message_stop':
                                # Stream complete, create a response object for compatibility
                                response = type('Response', (), {
                                    'content': [type('Content', (), {'type': 'text', 'text': full_response})()],
                                    'stop_reason': 'end_turn'
                                })()
                                break
                except asyncio.TimeoutError:
                    logger.error(f"Streaming timeout for request {request_id}")
                    raise
                
                # If stream was interrupted, create partial response
                if not response and full_response:
                    response = type('Response', (), {
                        'content': [type('Content', (), {'type': 'text', 'text': full_response})()],
                        'stop_reason': 'end_turn'
                    })()
            else:
                logger.info(f"[NON-STREAMING] Processing message response for request {request_id}")
                # For non-streaming (tool calls), we already have the response from awaiting the coroutine
                response = api_result
        except asyncio.TimeoutError:
            logger.error(f"Claude API timeout for request {request_id} after 60 seconds")
            await set_request_state(request_id, "timeout", {
                "session_id": session_id,
                "conversation_id": session_conversation_id,
                "error": "Claude API call timed out after 60 seconds"
            })
            
            # Send timeout error to client
            error_payload = {
                "type": "error",
                "code": "CLAUDE_TIMEOUT",
                "message": "Claude API request timed out. Please try again.",
                "request_id": request_id,
                "conversation_id": session_conversation_id,
                "client_chat_id": outbound_chat_id(),
            }
            await safe_websocket_send(error_payload)
            return session_conversation_id
        except AuthenticationError as auth_error:
            # Handle Claude API authentication errors (401 Unauthorized)
            logger.warning(f"Claude API authentication error for request {request_id}: {str(auth_error)}")
            await set_request_state(request_id, "auth_failed", {
                "session_id": session_id,
                "conversation_id": session_conversation_id,
                "error": str(auth_error)
            })
            
            # Create error payload
            error_payload = {
                "type": "error",
                "code": "CLAUDE_AUTHENTICATION_ERROR",
                "message": f"Claude API authentication failed: {str(auth_error)}. Please check your Claude API Key in settings.",
                "request_id": request_id,
                "conversation_id": session_conversation_id,
                "client_chat_id": outbound_chat_id(),
            }
            
            # Save error as ASSISTANT message to database (persists even if WebSocket fails)
            error_json_content = json.dumps(error_payload)
            logger.info(f"Saving authentication error as ASSISTANT message for conversation {session_conversation_id}")
            local_objects = redis_managers.get("local_objects") if redis_managers else None
            save_result = save_message_to_db(
                user_id=user_id,
                conversation_id=processing_conversation_id,
                content=error_json_content,
                message_sender="ASSISTANT",
                request_id=request_id,
                content_type="text",
                local_objects=local_objects
            )
            if save_result:
                saved_conversation_id, error_message_id, cancelled_ids, _ts = save_result
                logger.info(f"Authentication error saved as message {error_message_id} in conversation {saved_conversation_id}")
            else:
                logger.error(f"Failed to save authentication error message to database")
            
            # Try to send via WebSocket (may fail, but error is persisted in DB)
            await safe_websocket_send(error_payload)
            
            # Don't raise - let the client handle the error gracefully
            return session_conversation_id
        except asyncio.CancelledError:
            # Handle explicit task cancellation
            logger.info(f"Task for request {request_id} was cancelled")
            await set_request_state(request_id, "cancelled", {
                "session_id": session_id,
                "conversation_id": session_conversation_id
            })
            raise
        except Exception as api_error:
            # Check if this is a stream cancellation (from interrupt or subset detection)
            if "stream" in str(api_error).lower() or "cancelled" in str(api_error).lower() or "closed" in str(api_error).lower():
                logger.info(f"Claude stream cancelled for request {request_id} (likely due to interrupt)")
                await set_request_state(request_id, "interrupted", {
                    "session_id": session_id,
                    "conversation_id": session_conversation_id,
                    "reason": "Stream cancelled by newer request"
                })

                # Clean up the stream tracking
                if redis_managers and "local_objects" in redis_managers:
                    await redis_managers["local_objects"].remove_stream(request_id)

                # Don't send error to client - stream was cancelled by subset detection
                # The newer request will provide the response
                return session_conversation_id

            # Handle BadRequestError (400) from Claude API
            if isinstance(api_error, BadRequestError):
                logger.error(f"Claude API BadRequest (400) for request {request_id}: {str(api_error)}")
                await set_request_state(request_id, "bad_request_error", {
                    "session_id": session_id,
                    "conversation_id": session_conversation_id,
                    "error": str(api_error)
                })

                # Classify the 400 (usage limit vs history corruption vs generic)
                error_code, error_message = classify_claude_bad_request(str(api_error))

                # Create error payload
                error_payload = {
                    "type": "error",
                    "code": error_code,
                    "message": error_message,
                    "request_id": request_id,
                    "conversation_id": session_conversation_id,
                    "client_chat_id": outbound_chat_id(),
                    "client_message_id": client_message_id
                }

                # Save error as ASSISTANT message to database (persists even if WebSocket fails)
                logger.info(f"Saving BadRequest error as ASSISTANT message for conversation {session_conversation_id}")
                error_json_content = json.dumps(error_payload)
                local_objects = redis_managers.get("local_objects") if redis_managers else None
                save_result = save_message_to_db(
                    user_id=user_id,
                    conversation_id=processing_conversation_id,
                    content=error_json_content,
                    message_sender="ASSISTANT",
                    request_id=request_id,
                    content_type="text",
                    local_objects=local_objects
                )
                if save_result:
                    saved_conversation_id, error_message_id, cancelled_ids, _ts = save_result
                    logger.info(f"BadRequest error saved as message {error_message_id} in conversation {saved_conversation_id}")
                else:
                    logger.error(f"Failed to save BadRequest error message to database")

                # Log error to screen_agent_ui_dumps table for debugging
                try:
                    error_dump_data = {
                        "user_id": user_id,
                        "dump_reason": "BadRequestError from Claude API",
                        "error_message": str(api_error),
                        "conversation_id": session_conversation_id,
                        "ui_hierarchy": "",
                    }
                    supabase.table("screen_agent_ui_dumps").insert(error_dump_data).execute()
                    logger.info(f"Logged BadRequest error to screen_agent_ui_dumps for conversation {session_conversation_id}")
                except Exception as dump_error:
                    logger.error(f"Failed to log error to screen_agent_ui_dumps: {dump_error}")

                # Try to send via WebSocket (may fail, but error is persisted in DB)
                await safe_websocket_send(error_payload)

                # Don't raise - let the client handle the error gracefully
                return session_conversation_id

            # Handle overloaded errors (529) from Claude API
            if (hasattr(api_error, 'status_code') and api_error.status_code == 529) or 'overloaded_error' in str(api_error).lower():
                logger.warning(f"Claude API overloaded for request {request_id}: {str(api_error)}")
                await set_request_state(request_id, "overloaded", {
                    "session_id": session_id,
                    "conversation_id": session_conversation_id,
                    "error": str(api_error)
                })

                error_message = "Claude is currently overloaded with requests. Please try again in a moment."
                error_payload = {
                    "type": "error",
                    "code": "CLAUDE_OVERLOADED",
                    "message": error_message,
                    "request_id": request_id,
                    "conversation_id": session_conversation_id,
                    "client_chat_id": outbound_chat_id(),
                    "client_message_id": client_message_id
                }

                logger.info(f"Saving overloaded error as ASSISTANT message for conversation {session_conversation_id}")
                error_json_content = json.dumps(error_payload)
                local_objects = redis_managers.get("local_objects") if redis_managers else None
                try:
                    save_result = save_message_to_db(
                        user_id=user_id,
                        conversation_id=processing_conversation_id,
                        content=error_json_content,
                        message_sender="ASSISTANT",
                        request_id=request_id,
                        content_type="text",
                        local_objects=local_objects
                    )
                    if save_result:
                        saved_conversation_id, error_message_id, cancelled_ids, _ts = save_result
                        logger.info(f"Overloaded error saved as message {error_message_id} in conversation {saved_conversation_id}")
                except Exception as save_error:
                    logger.error(f"Failed to save overloaded error message to database: {save_error}")

                await safe_websocket_send(error_payload)
                return session_conversation_id

            # Handle other API errors
            logger.error(f"Claude API error for request {request_id}: {str(api_error)}")
            logger.error(f"Error type: {type(api_error).__name__}")
            logger.error(f"Error details: {repr(api_error)}")
            # Log if this is a tool-related error
            if "tool" in str(api_error).lower():
                logger.error(f"TOOL ERROR DETECTED: This appears to be a tool-related error")
            await set_request_state(request_id, "failed", {
                "session_id": session_id,
                "conversation_id": session_conversation_id,
                "error": str(api_error)
            })

            # For other errors, save generic error message to database
            error_message = "An unexpected error occurred. Please try again."
            error_payload = {
                "type": "error",
                "code": "INTERNAL_ERROR",
                "message": error_message,
                "request_id": request_id,
                "conversation_id": session_conversation_id,
                "client_chat_id": outbound_chat_id(),
                "client_message_id": client_message_id
            }

            # Save error to database
            logger.info(f"Saving generic error as ASSISTANT message for conversation {session_conversation_id}")
            error_json_content = json.dumps(error_payload)
            local_objects = redis_managers.get("local_objects") if redis_managers else None
            try:
                save_result = save_message_to_db(
                    user_id=user_id,
                    conversation_id=processing_conversation_id,
                    content=error_json_content,
                    message_sender="ASSISTANT",
                    request_id=request_id,
                    content_type="text",
                    local_objects=local_objects
                )
                if save_result:
                    saved_conversation_id, error_message_id, cancelled_ids, _ts = save_result
                    logger.info(f"Generic error saved as message {error_message_id} in conversation {saved_conversation_id}")
            except Exception as save_error:
                logger.error(f"Failed to save generic error message to database: {save_error}")

            # Try to send via WebSocket
            await safe_websocket_send(error_payload)

            # Don't raise - error has been handled
            return session_conversation_id

        # Check for cancellation after API call
        if asyncio.current_task().cancelled():
            await set_request_state(request_id, "cancelled", {
                "session_id": session_id,
                "conversation_id": session_conversation_id
            })
            return session_conversation_id

        # Check for application-level cancellation (subset detection)
        if redis_managers and "request_messages" in redis_managers:
            request_data = await redis_managers["request_messages"].get_messages(request_id)
            if request_data and request_data.get("status") == "cancelled":
                logger.info(f"Request {request_id} was cancelled by subset detection, skipping response processing")
                return session_conversation_id

        # Log the initial response to see if Claude is trying to use tools
        logger.info(f"Claude response stop_reason: {response.stop_reason}")
        if hasattr(response, 'content'):
            logger.info(f"Claude response content: {[{'type': getattr(block, 'type', 'unknown'), 'text': (getattr(block, 'text', '') or '')[:100] if hasattr(block, 'text') else None} for block in response.content]}")

        # Track the last tool_result timestamp for proper message ordering
        last_tool_result_timestamp = None

        # Handle tool calls
        while response.stop_reason == 'tool_use':
            # Check for cancellation before each tool iteration
            if asyncio.current_task().cancelled():
                logger.info(f"Request {request_id} cancelled during tool use")
                await set_request_state(request_id, "cancelled", {
                    "session_id": session_id,
                    "conversation_id": session_conversation_id
                })
                return session_conversation_id

            # Check for application-level cancellation (subset detection)
            if redis_managers and "request_messages" in redis_managers:
                request_data = await redis_managers["request_messages"].get_messages(request_id)
                if request_data and request_data.get("status") == "cancelled":
                    logger.info(f"Request {request_id} was cancelled by subset detection during tool loop, skipping")
                    return session_conversation_id

            # Log all content blocks from AI response
            logger.info(f"AI response stop_reason: {response.stop_reason}")
            logger.info(f"AI response content blocks: {[{'type': block.type, 'name': getattr(block, 'name', None)} for block in response.content]}")
            
            # Extract ALL tool_uses from response (not just first one)
            # Claude can return multiple tool_uses in one response
            tool_blocks = [block for block in response.content if block.type == 'tool_use']
            if not tool_blocks:
                logger.error("Stop reason is tool_use but no tool_use block found.")
                # Send some error or break, as this is an unexpected state
                error_payload = {
                    "error": "ServerError",
                    "detail": "Tool use indicated but no tool found.",
                    "request_id": request_id,
                    "client_chat_id": outbound_chat_id(),
                }
                await safe_websocket_send(error_payload)
                return

            logger.info(f"AI attempting to execute {len(tool_blocks)} tool(s): {[tb.name for tb in tool_blocks]}")
            for tb in tool_blocks:
                logger.info(f"Tool '{tb.name}' input parameters: {json.dumps(tb.input, indent=2)}")
                logger.debug(f"Executing tool: {tb.name} for user_id: {user_id} with input: {tb.input}")

            # Increment pending tool counter before execution (once per tool)
            for _ in tool_blocks:
                await increment_pending_tools(client_chat_id)

            # ===== CRITICAL: Save tool_use, TEXT, and PENDING tool_result IMMEDIATELY =====
            # This prevents race conditions where Claude sees incomplete conversation history
            # and triggers the same tool multiple times

            # Convert ALL tool_blocks to serializable dicts
            tool_block_dicts = []
            for tb in tool_blocks:
                tool_block_dicts.append({
                    "type": "tool_use",
                    "id": tb.id,
                    "name": tb.name,
                    "input": tb.input
                })

            # Serialize server tool blocks (server_tool_use + web_search_tool_result) for multi-turn context
            # These are server-side tool blocks that don't need user-side execution
            server_tool_block_dicts = []
            for block in response.content:
                if block.type == 'server_tool_use':
                    server_tool_block_dicts.append({
                        "type": "server_tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": block.input if hasattr(block, 'input') else {}
                    })
                elif block.type == 'web_search_tool_result':
                    # Content is Pydantic objects - serialize to dicts for JSON storage
                    raw_content = block.content if hasattr(block, 'content') else []
                    if isinstance(raw_content, list):
                        serialized_content = [item.model_dump() if hasattr(item, 'model_dump') else item for item in raw_content]
                    elif hasattr(raw_content, 'model_dump'):
                        serialized_content = raw_content.model_dump()
                    else:
                        serialized_content = raw_content
                    server_tool_block_dicts.append({
                        "type": "web_search_tool_result",
                        "tool_use_id": block.tool_use_id,
                        "content": serialized_content
                    })

            # Extract ALL text blocks from response - all text goes BEFORE tool_uses
            # Claude API expects: ASSISTANT [text, tool_use_A, tool_use_B] then USER [tool_result_A, tool_result_B]
            text_before_tool = []
            assistant_response_text_before = ""

            for block in response.content:
                if block.type == 'text':
                    text_dict = {"type": "text", "text": block.text}
                    text_before_tool.append(text_dict)
                    if not assistant_response_text_before:
                        assistant_response_text_before = block.text

            # Calculate timestamps to ensure correct ordering in database
            # Text must come BEFORE tool_use, so we use explicit timestamps
            from datetime import datetime, timedelta

            # For subsequent tool loop iterations, use last_tool_result_timestamp as base
            # This ensures each iteration's messages have timestamps AFTER the previous iteration
            # First iteration: last_tool_result_timestamp is None, use client_timestamp
            # Subsequent iterations: use last_tool_result_timestamp so timestamps increment
            #
            # NOTE: We intentionally do NOT check latest_redis_timestamp from other requests
            # because that would cause this request's timestamps to jump forward incorrectly,
            # breaking the tool_use/tool_result ordering for this request.
            if last_tool_result_timestamp:
                user_timestamp = last_tool_result_timestamp
            else:
                user_timestamp = client_timestamp

            # If client_timestamp not available, try database as fallback
            if not user_timestamp:
                user_msg_result = supabase.table("messages")\
                    .select("timestamp")\
                    .eq("conversation_id", processing_conversation_id)\
                    .eq("request_id", request_id)\
                    .eq("message_sender", "USER")\
                    .execute()
                if user_msg_result.data:
                    user_timestamp = user_msg_result.data[0]["timestamp"]

            if user_timestamp:
                # Parse and normalize timestamp
                timestamp_str = user_timestamp.replace('Z', '+00:00')
                if '.' in timestamp_str:
                    parts = timestamp_str.split('.')
                    if len(parts) == 2:
                        if '+' in parts[1]:
                            frac, tz = parts[1].split('+')
                            frac = frac.ljust(6, '0')[:6]
                            timestamp_str = f"{parts[0]}.{frac}+{tz}"
                        elif '-' in parts[1]:
                            frac, tz = parts[1].split('-')
                            frac = frac.ljust(6, '0')[:6]
                            timestamp_str = f"{parts[0]}.{frac}-{tz}"

                user_dt = datetime.fromisoformat(timestamp_str)
                # Set timestamps: text_before+tool_use (T+1ms), tool_result (T+2ms)
                # text_before and tool_use are merged into ONE message with timestamp T+1ms
                text_before_and_tool_use_timestamp = (user_dt + timedelta(milliseconds=1)).isoformat().replace('+00:00', 'Z')
                tool_result_timestamp = (user_dt + timedelta(milliseconds=2)).isoformat().replace('+00:00', 'Z')
                last_tool_result_timestamp = tool_result_timestamp  # Track for final message ordering
                logger.info(f"Using explicit timestamps from client_timestamp: text_before_and_tool_use={text_before_and_tool_use_timestamp}, tool_result={tool_result_timestamp}")
            else:
                # Fail fast if no timestamp available for tool execution
                error_msg = f"Required timestamp missing for tool execution. No client_timestamp and no USER message found with request_id {request_id}"
                logger.error(f"MISSING_TIMESTAMP: {error_msg}")
                await websocket.send_json({
                    "type": "error",
                    "code": "MISSING_TIMESTAMP",
                    "message": error_msg,
                    "request_id": request_id
                })
                raise MissingTimestampError(error_msg)

            # Save assistant message to Redis BEFORE executing the tool
            # IMPORTANT: Only include text BEFORE tool_use, not after
            # 🔒 USE DISTRIBUTED REDIS LOCK to prevent race conditions across worker processes
            # Without this, concurrent requests can read incomplete conversation history
            lock_key = conversation_keys.lock_key(client_chat_id)
            lock = None

            try:
                # Acquire distributed lock - blocks other workers from reading context during tool_use + pending result creation
                if redis_client:
                    lock = redis_client.lock(lock_key, timeout=10, blocking_timeout=5)
                    acquired = await lock.acquire(blocking=True, blocking_timeout=5)
                    if not acquired:
                        logger.error(f"Failed to acquire conversation lock for {client_chat_id}, falling back to local lock")
                        lock = None  # Fall back to local lock if Redis lock fails

                # If Redis lock failed or unavailable, use local lock as fallback
                if lock is None:
                    logger.warning(f"Using local lock (not distributed) for conversation {client_chat_id}")
                    await chat_sessions_lock.acquire()

                # Build assistant content: text_before + web search blocks + ALL tool_uses (NO text_after)
                # Server tool blocks (server_tool_use, web_search_tool_result) must be preserved
                # for multi-turn context so Claude knows what it already searched
                assistant_content = text_before_tool + server_tool_block_dicts + tool_block_dicts

                # CRITICAL: Create pending tool_result for EACH tool_use IMMEDIATELY
                # Add BOTH assistant message and pending results to Redis ATOMICALLY
                # This prevents race condition where another worker reads tool_use without its tool_result
                pending_tool_result_dicts = []
                for tb in tool_blocks:
                    pending_tool_result_dicts.append({
                        "type": "tool_result",
                        "tool_use_id": tb.id,
                        "content": "Result pending..."
                    })
                # ATOMIC: Add both messages to Redis in a single transaction
                # This ensures no other worker can read partial state (tool_use without tool_result)
                await add_chat_message(
                    session_id,
                    [
                        {"role": "assistant", "content": assistant_content},
                        {"role": "user", "content": pending_tool_result_dicts}
                    ],
                    timestamp=[text_before_and_tool_use_timestamp, tool_result_timestamp],
                    request_id=request_id
                )

                # Save merged text_before+web search blocks+ALL tool_uses to database as ONE message
                # content_type is "tool_use" even though it may also contain text/web search content
                # This ensures proper timestamp ordering: merged message at T+1ms
                local_objects = redis_managers.get("local_objects") if redis_managers else None
                tool_use_save_result = save_message_to_db(
                    user_id=user_id,
                    conversation_id=processing_conversation_id,
                    content=assistant_response_text_before,  # Include text_before (may be empty string)
                    message_sender="ASSISTANT",
                    request_id=request_id,
                    content_type="tool_use",  # Type is tool_use even with text/web search content
                    tool_content=server_tool_block_dicts + tool_block_dicts,  # Server tool blocks + ALL tool_uses
                    client_timestamp=text_before_and_tool_use_timestamp,
                    local_objects=local_objects
                )
                tool_names = [tb.name for tb in tool_blocks]
                if assistant_response_text_before:
                    logger.info(f"✅ Saved merged text+tool_use message to database: text='{assistant_response_text_before[:50]}...', tools={tool_names}")
                else:
                    logger.info(f"✅ Saved tool_use message to database (no text_before): tools={tool_names}")

                # Get the actual timestamp of the tool_use message we just saved
                # This is critical for ensuring the tool_result has the correct timestamp (+1ms after tool_use)
                if tool_use_save_result:
                    tool_use_conv_id, tool_use_msg_id, cancelled_ids, _ts = tool_use_save_result
                    # Note: tool_use messages shouldn't cancel previous messages (only text messages do)
                    tool_use_msg_result = supabase.table("messages")\
                        .select("timestamp")\
                        .eq("id", tool_use_msg_id)\
                        .execute()

                    if tool_use_msg_result.data:
                        # Parse the tool_use timestamp and add 1ms for tool_result
                        tool_use_timestamp_str = tool_use_msg_result.data[0]["timestamp"].replace('Z', '+00:00')
                        if '.' in tool_use_timestamp_str:
                            parts = tool_use_timestamp_str.split('.')
                            if len(parts) == 2:
                                if '+' in parts[1]:
                                    frac, tz = parts[1].split('+')
                                    frac = frac.ljust(6, '0')[:6]
                                    tool_use_timestamp_str = f"{parts[0]}.{frac}+{tz}"
                                elif '-' in parts[1]:
                                    frac, tz = parts[1].split('-')
                                    frac = frac.ljust(6, '0')[:6]
                                    tool_use_timestamp_str = f"{parts[0]}.{frac}-{tz}"

                        tool_use_dt = datetime.fromisoformat(tool_use_timestamp_str)
                        # Calculate tool_result timestamp as tool_use timestamp + 1ms
                        tool_result_timestamp = (tool_use_dt + timedelta(milliseconds=1)).isoformat().replace('+00:00', 'Z')
                        logger.info(f"Calculated tool_result_timestamp={tool_result_timestamp} (tool_use + 1ms)")
                    else:
                        logger.warning(f"Could not retrieve tool_use timestamp for message_id={tool_use_msg_id}, using fallback")
                        # Fallback to original logic if we can't get the timestamp
                        tool_result_timestamp = (user_dt + timedelta(milliseconds=2)).isoformat().replace('+00:00', 'Z')
                else:
                    logger.warning("tool_use_save_result is None, using fallback timestamp")
                    tool_result_timestamp = (user_dt + timedelta(milliseconds=2)).isoformat().replace('+00:00', 'Z')

                # pending_tool_result_dicts was already created and added to Redis above (atomically with tool_use)
                # Now save it to the database with the calculated timestamp

                # Save ALL PENDING tool_results to database with timestamp after tool_use
                pending_result_save = save_message_to_db(
                    user_id=user_id,
                    conversation_id=processing_conversation_id,
                    content="",  # Tool messages don't have text content
                    message_sender="USER",
                    request_id=request_id,
                    content_type="tool_result",
                    tool_content=pending_tool_result_dicts,  # ALL pending results
                    client_timestamp=tool_result_timestamp,
                    local_objects=local_objects
                )
                tool_use_ids = [tb.id for tb in tool_blocks]
                logger.info(f"✅ Saved {len(tool_blocks)} PENDING tool_result(s) to database BEFORE execution: tool_use_ids={tool_use_ids}")

                # Sync Redis with the recalculated timestamp (DB uses tool_use + 1ms)
                await update_pending_result_timestamp(session_id, tool_use_ids, tool_result_timestamp)

                # Lock will be released in finally block - other workers can now see the pending tool_result

            finally:
                # Release the distributed lock or local lock
                if lock is not None and redis_client:
                    # Redis distributed lock
                    try:
                        is_owned = await lock.owned()
                        if is_owned:
                            await lock.release()
                            logger.debug(f"✅ Released distributed conversation lock for {client_chat_id}")
                    except Exception as e:
                        logger.error(f"Error releasing distributed lock: {e}")
                elif lock is None and not redis_client:
                    # Local lock fallback
                    if chat_sessions_lock.locked():
                        chat_sessions_lock.release()
                        logger.debug(f"Released local conversation lock")

            # ===== Now execute ALL tools in parallel =====
            try:
                # Debug logging
                logger.info(f"🔧 TOOL_DEBUG execute_tool: About to execute {len(tool_blocks)} tool(s): {[tb.name for tb in tool_blocks]}")
                logger.info(f"🔧 TOOL_DEBUG execute_tool: session_id={session_id}, conversation_id={session_conversation_id}")
                logger.info(f"🔧 TOOL_DEBUG execute_tool: websocket is {'present' if websocket else 'None'}")
                if websocket:
                    try:
                        logger.info(f"🔧 TOOL_DEBUG execute_tool: websocket.client_state={websocket.client_state}")
                    except Exception as state_err:
                        logger.warning(f"🔧 TOOL_DEBUG execute_tool: Could not get websocket.client_state: {state_err}")
                logger.info(f"🔧 TOOL_DEBUG execute_tool: client_chat_id={client_chat_id}")

                # Execute ALL tools using execute_tool_with_queue
                # Screen agent tools will be queued (one at a time), others run in parallel
                async def execute_single_tool(tb):
                    """Execute a single tool and return (tool_block, result)"""
                    # Set contextvars so wait_for_tool_result can store metadata
                    # linking request_id -> tool_use_id/session_id for extend_deadline
                    from tool_result_handler import _current_tool_use_id, _current_session_id
                    _current_tool_use_id.set(tb.id)
                    _current_session_id.set(session_id)
                    # Tool modules' tool_execution payloads carry this chat's client_chat_id
                    tool_payload_ids.current_client_chat_id.set(client_chat_id)
                    tool_payload_ids.current_turn_request_id.set(request_id)
                    result = await execute_tool_with_queue(
                        tb.name,
                        tb.input,
                        user_id,
                        request_id=request_id,
                        websocket=websocket,
                        tool_result_handler=tool_result_handler,
                        conversation_id=session_conversation_id,
                        # Real DB id for server-side tracking (conversation_id may be a client id or None)
                        tracking_conversation_id=processing_conversation_id,
                        session_id=session_id,
                        device_id=device_id
                    )
                    return (tb, result)

                tool_tasks = [execute_single_tool(tb) for tb in tool_blocks]
                tool_results = await asyncio.gather(*tool_tasks, return_exceptions=True)

                # Process results and check for special errors
                tool_execution_results = {}  # Maps tool_use_id -> result
                asana_auth_error = None
                for item in tool_results:
                    if isinstance(item, Exception):
                        logger.error(f"Tool execution failed with exception: {item}")
                        continue
                    tb, result = item
                    tool_execution_results[tb.id] = result

                    # Check for Asana auth error
                    if isinstance(result, dict) and \
                       result.get("status_code") == 401 and \
                       "Asana authentication failed" in result.get("error", ""):
                        logger.info(f"Tool {tb.name} resulted in Asana auth error. Sending directly to client.")
                        result["request_id"] = request_id
                        result["client_chat_id"] = outbound_chat_id()
                        await safe_websocket_send(result)
                        asana_auth_error = result

                if asana_auth_error:
                    raise StopIteration("AsanaAuthErrorHandled")

                # ===== Update ALL PENDING tool_results with actual results =====
                # Build a dict of tool_updates: tool_use_id -> result content (JSON string)
                tool_updates = {}
                for tb in tool_blocks:
                    if tb.id not in tool_execution_results:
                        logger.warning(f"No result for tool_use_id={tb.id}, skipping update")
                        continue

                    tool_execution_results[tb.id] = prefer_late_result(tb.id, tool_execution_results[tb.id])
                    tool_updates[tb.id] = json.dumps(tool_execution_results[tb.id])

                    # Update database with actual result
                    update_success = update_tool_result_in_db(
                        conversation_id=processing_conversation_id,
                        tool_use_id=tb.id,
                        result_content=tool_execution_results[tb.id],
                        user_id=user_id
                    )
                    if update_success:
                        logger.info(f"✅ Updated database with actual tool_result for tool: {tb.name}")
                    else:
                        logger.error(f"❌ Failed to update database with actual tool_result for tool: {tb.name}")

                # Efficiently update only the changed messages in Redis (not all messages)
                if tool_updates:
                    updated_count = await update_tool_results(session_id, tool_updates)
                    logger.info(f"✅ Updated {updated_count} messages in Redis with actual tool_results")

                # NOTE: We no longer broadcast after each tool result replacement.
                # The broadcast will happen at the END of the conversation turn,
                # after Claude returns with stop_reason != 'tool_use'.
                # This prevents premature broadcasts while Claude is still in a tool loop.
            finally:
                # Always decrement counter for ALL tools, even if tool execution or saving fails
                for _ in tool_blocks:
                    await decrement_pending_tools(client_chat_id)
            
            # Use async API call for tool response
            try:
                # Tool responses should not stream (we explicitly pass stream=False)
                tool_coroutine = await call_claude_api(
                    current_anthropic_client,
                    session_id,
                    stream=False,  # Explicitly disable streaming for tool responses
                    conversation_id=processing_conversation_id,
                    user_id=user_id,
                    request_id=request_id,  # continuation: mark in-flight siblings' messages
                )
                
                # Create a task for cancellability (fixes "cannot reuse coroutine" error)
                tool_task = asyncio.create_task(tool_coroutine)
                
                # Note: We could store the task for cancellation if needed
                # For now, just await it with timeout
                response = await asyncio.wait_for(tool_task, timeout=60.0)  # 60 second timeout for tool responses too
            except asyncio.TimeoutError:
                logger.error(f"Claude API timeout during tool use for request {request_id}")
                await set_request_state(request_id, "timeout", {
                    "session_id": session_id,
                    "conversation_id": session_conversation_id,
                    "error": "Claude API timed out during tool use"
                })
                raise
            except AuthenticationError as auth_error:
                # Handle Claude API authentication errors during tool use
                logger.warning(f"Claude API authentication error during tool use for request {request_id}: {str(auth_error)}")
                await set_request_state(request_id, "auth_failed", {
                    "session_id": session_id,
                    "conversation_id": session_conversation_id,
                    "error": str(auth_error)
                })
                
                # Create error payload
                error_payload = {
                    "type": "error",
                    "code": "CLAUDE_AUTHENTICATION_ERROR",
                    "message": f"Claude API authentication failed: {str(auth_error)}. Please check your Claude API Key in settings.",
                    "request_id": request_id,
                    "conversation_id": session_conversation_id,
                    "client_chat_id": outbound_chat_id(),
                }
                
                # Save error as ASSISTANT message to database (persists even if WebSocket fails)
                error_json_content = json.dumps(error_payload)
                logger.info(f"Saving authentication error (during tool use) as ASSISTANT message for conversation {session_conversation_id}")
                local_objects = redis_managers.get("local_objects") if redis_managers else None
                save_result = save_message_to_db(
                    user_id=user_id,
                    conversation_id=processing_conversation_id,
                    content=error_json_content,
                    message_sender="ASSISTANT",
                    request_id=request_id,
                    content_type="text",
                    local_objects=local_objects
                )
                if save_result:
                    saved_conversation_id, error_message_id, cancelled_ids, _ts = save_result
                    logger.info(f"Authentication error saved as message {error_message_id} in conversation {saved_conversation_id}")
                else:
                    logger.error(f"Failed to save authentication error message to database")

                # Try to send via WebSocket (may fail, but error is persisted in DB)
                await safe_websocket_send(error_payload)

                # Don't raise - let the client handle the error gracefully
                return session_conversation_id
            except Exception as tool_api_error:
                # Check if this is a BadRequestError (400) from Claude API during tool use
                if isinstance(tool_api_error, BadRequestError):
                    # Classify the 400 (usage limit vs tool_use_id history corruption vs generic)
                    error_code, error_message = classify_claude_bad_request(str(tool_api_error))
                    logger.error(f"Claude API BadRequest (400) during tool use for request {request_id} [{error_code}]: {str(tool_api_error)}")
                    if error_code == "CONVERSATION_HISTORY_ERROR":
                        logger.error("Conversation history corrupted - cannot continue")

                    await set_request_state(request_id, "bad_request_error", {
                        "session_id": session_id,
                        "conversation_id": session_conversation_id,
                        "error": str(tool_api_error)
                    })

                    # Create error payload
                    error_payload = {
                        "type": "error",
                        "code": error_code,
                        "message": error_message,
                        "request_id": request_id,
                        "conversation_id": session_conversation_id,
                        "client_chat_id": outbound_chat_id(),
                        "client_message_id": client_message_id
                    }

                    # Save error as ASSISTANT message to database
                    logger.info(f"Saving BadRequest error (during tool use) as ASSISTANT message for conversation {session_conversation_id}")
                    error_json_content = json.dumps(error_payload)
                    local_objects = redis_managers.get("local_objects") if redis_managers else None
                    save_result = save_message_to_db(
                        user_id=user_id,
                        conversation_id=processing_conversation_id,
                        content=error_json_content,
                        message_sender="ASSISTANT",
                        request_id=request_id,
                        content_type="text",
                        local_objects=local_objects
                    )
                    if save_result:
                        saved_conversation_id, error_message_id, cancelled_ids, _ts = save_result
                        logger.info(f"BadRequest error (during tool use) saved as message {error_message_id} in conversation {saved_conversation_id}")
                    else:
                        logger.error(f"Failed to save BadRequest error message to database")

                    # Log error to screen_agent_ui_dumps table for debugging
                    try:
                        error_dump_data = {
                            "user_id": user_id,
                            "dump_reason": f"BadRequestError during tool use: {error_code}",
                            "error_message": str(tool_api_error),
                            "conversation_id": session_conversation_id,
                            "ui_hierarchy": "",
                        }
                        supabase.table("screen_agent_ui_dumps").insert(error_dump_data).execute()
                        logger.info(f"Logged BadRequest error to screen_agent_ui_dumps for conversation {session_conversation_id}")
                    except Exception as dump_error:
                        logger.error(f"Failed to log error to screen_agent_ui_dumps: {dump_error}")

                    # Try to send via WebSocket
                    await safe_websocket_send(error_payload)

                    # Don't raise - let the client handle the error gracefully
                    return session_conversation_id
                else:
                    # Re-raise other exceptions (non-BadRequestError)
                    raise

        # Log final response details
        logger.info(f"Final AI response - stop_reason: {response.stop_reason}")
        logger.info(f"Final AI response - content blocks: {[{'type': block.type, 'text': (getattr(block, 'text', '') or '')[:100] if hasattr(block, 'text') else None} for block in response.content]}")

        # Handle pause_turn stop reason (web search can produce this for long-running searches)
        # For v1, treat it the same as end_turn - extract whatever text Claude already returned
        if hasattr(response, 'stop_reason') and response.stop_reason == 'pause_turn':
            logger.warning(f"Received pause_turn stop_reason for request {request_id} - treating as end_turn. Response may be truncated.")

        # Extract text content from response
        assistant_response_text = ""
        all_text_parts = []
        content_list = []
        # Also collect server tool blocks for DB persistence (multi-turn context)
        server_tool_blocks = []
        # Collect citation URLs from web search text blocks
        citation_urls = []
        if response.content:
            for block in response.content:
                if block.type == 'text':
                    content_list.append({"type": "text", "text": block.text})
                    all_text_parts.append(block.text)
                    # Collect citations from web search results
                    if hasattr(block, 'citations') and block.citations:
                        for citation in block.citations:
                            url = getattr(citation, 'url', None) if hasattr(citation, 'url') else (citation.get('url') if isinstance(citation, dict) else None)
                            title = getattr(citation, 'title', None) if hasattr(citation, 'title') else (citation.get('title') if isinstance(citation, dict) else None)
                            if url and url not in [c[0] for c in citation_urls]:
                                citation_urls.append((url, title))
                elif block.type == 'server_tool_use':
                    server_tool_blocks.append({
                        "type": "server_tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": block.input if hasattr(block, 'input') else {}
                    })
                elif block.type == 'web_search_tool_result':
                    # Content is Pydantic objects - serialize to dicts for JSON storage
                    raw_content = block.content if hasattr(block, 'content') else []
                    if isinstance(raw_content, list):
                        serialized_content = [item.model_dump() if hasattr(item, 'model_dump') else item for item in raw_content]
                    elif hasattr(raw_content, 'model_dump'):
                        serialized_content = raw_content.model_dump()
                    else:
                        serialized_content = raw_content
                    server_tool_blocks.append({
                        "type": "web_search_tool_result",
                        "tool_use_id": block.tool_use_id,
                        "content": serialized_content
                    })
                # Skip tool_use blocks - they were already added in the tool loop

        # Combine all text parts and append citation sources if present
        combined_text = "\n\n".join(all_text_parts) if len(all_text_parts) > 1 else (all_text_parts[0] if all_text_parts else "")
        if citation_urls:
            sources_section = "\n\n**Sources:**\n" + "\n".join(
                f"- [{title or url}]({url})" for url, title in citation_urls
            )
            combined_text += sources_section
            logger.info(f"Appended {len(citation_urls)} citation sources to response")
        assistant_response_text = combined_text

        # Calculate timestamp for final assistant text (after tool_result if applicable)
        final_text_timestamp = None
        if last_tool_result_timestamp:  # last_tool_result_timestamp was set in the tool loop
            # Parse tool_result timestamp and add 1ms to ensure final text comes after
            try:
                from datetime import datetime, timedelta
                tool_result_dt = datetime.fromisoformat(last_tool_result_timestamp.replace('Z', '+00:00'))
                final_text_timestamp = (tool_result_dt + timedelta(milliseconds=1)).isoformat().replace('+00:00', 'Z')
                logger.info(f"Setting final assistant text timestamp to {final_text_timestamp} (after tool_result)")
            except Exception as e:
                error_msg = f"Failed to parse tool_result timestamp '{last_tool_result_timestamp}': {e}"
                logger.error(f"MISSING_TIMESTAMP: {error_msg}")
                await websocket.send_json({
                    "type": "error",
                    "code": "MISSING_TIMESTAMP",
                    "message": error_msg,
                    "request_id": request_id
                })
                raise MissingTimestampError(error_msg)
        else:
            # For non-tool responses, use client_timestamp + 1ms offset
            # This ensures assistant response is ordered immediately after user message
            # (matches tool flow pattern and CLAUDE.md timestamp constraints)
            from datetime import datetime, timedelta
            if client_timestamp:
                try:
                    timestamp_str = client_timestamp.replace('Z', '+00:00')
                    user_dt = datetime.fromisoformat(timestamp_str)
                    final_text_timestamp = (user_dt + timedelta(milliseconds=1)).isoformat().replace('+00:00', 'Z')
                except Exception as e:
                    error_msg = f"Failed to parse client_timestamp '{client_timestamp}': {e}"
                    logger.error(f"MISSING_TIMESTAMP: {error_msg}")
                    await websocket.send_json({
                        "type": "error",
                        "code": "MISSING_TIMESTAMP",
                        "message": error_msg,
                        "request_id": request_id
                    })
                    raise MissingTimestampError(error_msg)
            else:
                # No client_timestamp for non-tool response - this should never happen
                # since we validate client_timestamp at message intake
                error_msg = f"Required timestamp missing for non-tool response. request_id={request_id}"
                logger.error(f"MISSING_TIMESTAMP: {error_msg}")
                await websocket.send_json({
                    "type": "error",
                    "code": "MISSING_TIMESTAMP",
                    "message": error_msg,
                    "request_id": request_id
                })
                raise MissingTimestampError(error_msg)

        # Add assistant final response to session history (if not an intercepted error)
        # IMPORTANT: Only add text blocks here, NOT tool_use blocks
        # Tool_use blocks were already added in the tool loop above

        # STEP 1: Check if request was cancelled BEFORE adding to Redis
        # This prevents race condition where cancelled message appears in context for other requests
        request_cancelled = False
        if redis_managers and "request_messages" in redis_managers:
            request_data = await redis_managers["request_messages"].get_messages(request_id)
            if request_data and request_data.get("status") == "cancelled":
                request_cancelled = True
                logger.info(f"Request {request_id} was cancelled, skipping add to Redis session")

        # STEP 2: Only add to Redis if NOT cancelled
        # Include web search blocks in Redis content for multi-turn context
        redis_content_list = content_list + server_tool_blocks if server_tool_blocks else content_list
        async with chat_sessions_lock:
            # Only add message if there's text content AND not already cancelled
            if content_list and not request_cancelled:
                await add_chat_message(session_id, {"role": "assistant", "content": redis_content_list}, timestamp=final_text_timestamp, request_id=request_id)

                # STEP 3: Check AGAIN after adding to handle race condition
                # where request was cancelled during the add operation
                if redis_managers and "request_messages" in redis_managers:
                    request_data = await redis_managers["request_messages"].get_messages(request_id)
                    if request_data and request_data.get("status") == "cancelled":
                        request_cancelled = True
                        logger.info(f"Request {request_id} was cancelled during add, marking message as cancelled in Redis")
                        await mark_chat_messages_cancelled(session_id, request_id)

        # Check for duplicate responses (race condition where multiple requests have same message set)
        # Skip saving if another request already saved a response for this conversation after the user messages
        skip_duplicate_response = False
        if redis_managers and "request_messages" in redis_managers and assistant_response_text and not request_cancelled:
            try:
                current_request_data = await redis_managers["request_messages"].get_messages(request_id)
                if current_request_data:
                    current_message_ids = current_request_data.get("message_ids", [])
                    if reply_dedupe.another_request_already_replied(
                            supabase, processing_conversation_id, request_id, current_message_ids):
                        logger.info(f"Skipping duplicate response for request {request_id} - another request already replied to its newest message (tracking {current_message_ids})")
                        skip_duplicate_response = True
            except Exception as e:
                logger.error(f"Error checking for duplicate responses: {e}")

        # Save assistant message to database if there's text content (always save, but mark as cancelled if needed)
        # If web search blocks are present, save them as tool_content for multi-turn context
        saved_conversation_id = session_conversation_id
        save_result = None
        response_not_stored = False  # True when the reply had text but could not be saved (e.g. chat deleted mid-request)
        if assistant_response_text and not skip_duplicate_response:
            logger.info(f"About to save ASSISTANT message: conversation_id={session_conversation_id}, request_id={request_id}, cancelled={request_cancelled}, content_preview='{assistant_response_text[:50]}...'")
            local_objects = redis_managers.get("local_objects") if redis_managers else None
            # Only save as tool_use if there are actual client-side tool_use blocks
            # server_tool_use blocks (e.g. web search) are server-side and should be saved as text
            # so the Android sync API includes them
            has_client_tool_use = any(block.type == 'tool_use' for block in response.content)
            save_content_type = "tool_use" if has_client_tool_use else "text"
            # Still save server tool blocks in tool_content for multi-turn context
            save_tool_content = content_list + server_tool_blocks if server_tool_blocks else None
            save_result = save_message_to_db(user_id, processing_conversation_id, assistant_response_text, "ASSISTANT", request_id, content_type=save_content_type, tool_content=save_tool_content, client_timestamp=final_text_timestamp, local_objects=local_objects)
            if save_result:
                saved_conversation_id, bot_message_id, cancelled_ids, saved_timestamp = save_result
                logger.info(f"ASSISTANT message saved successfully: conversation_id={saved_conversation_id}, message_id={bot_message_id}")

                # Cancel and broadcast previous messages if any were superseded
                if cancelled_ids:
                    await cancel_and_broadcast_messages(
                        message_ids=cancelled_ids,
                        conversation_id=saved_conversation_id,
                        request_id=request_id,
                        reason="superseded_by_new_message",
                        session_id=session_id
                    )

                # If cancelled, cancel and broadcast
                if request_cancelled:
                    await cancel_and_broadcast_messages(
                        message_ids=[bot_message_id],
                        conversation_id=saved_conversation_id,
                        request_id=request_id,
                        reason="request_cancelled",
                        session_id=session_id
                    )
            else:
                # Usually the chat was deleted while Claude was still replying (deleted chats are
                # not resurrected). There is nothing to deliver, so skip the send/broadcast below.
                response_not_stored = True
                logger.warning(f"ASSISTANT message not saved for conversation_id={session_conversation_id}, request_id={request_id}; not delivering the reply")
        else:
            logger.info(f"No text content in Claude's response for request {request_id}, only tool calls. This is normal for tool-only responses.")

        # Check if most recent tool is a pending get_* tool
        # If so, skip broadcast and wait for real result to trigger it
        should_skip_broadcast_for_pending_get = False
        try:
            messages = await get_chat_messages(session_id)
            # Search backwards for the most recent tool_use
            for msg in reversed(messages):
                if msg.get("role") == "assistant":
                    content = msg.get("content", [])
                    if isinstance(content, list):
                        for block in content:
                            if isinstance(block, dict) and block.get("type") == "tool_use":
                                tool_name = block.get("name", "")
                                tool_use_id = block.get("id")

                                # Check if this is a get_* or agent_* tool
                                if tool_name.startswith("get_"):
                                    # Now check if its tool_result is still pending
                                    for user_msg in reversed(messages):
                                        if user_msg.get("role") == "user":
                                            user_content = user_msg.get("content", [])
                                            if isinstance(user_content, list):
                                                for user_block in user_content:
                                                    if isinstance(user_block, dict) and \
                                                       user_block.get("type") == "tool_result" and \
                                                       user_block.get("tool_use_id") == tool_use_id:
                                                        # Found the tool_result - check if it's pending
                                                        result_content = user_block.get("content", "")
                                                        if result_content == "Result pending...":
                                                            should_skip_broadcast_for_pending_get = True
                                                            logger.info(f"Skipping broadcast for request {request_id}: most recent tool {tool_name} has pending result, waiting for real result to trigger broadcast")
                                                        break
                                        if should_skip_broadcast_for_pending_get:
                                            break
                                # We found the most recent tool_use, stop searching
                                break
                    if should_skip_broadcast_for_pending_get or (msg.get("role") == "assistant" and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in (content if isinstance(content, list) else []))):
                        break
        except Exception as e:
            logger.error(f"Error checking for pending get_* tool: {e}")

        if not request_cancelled and not should_skip_broadcast_for_pending_get and not skip_duplicate_response and not response_not_stored:
            # Only send response if there's actual text content
            # Empty responses create blank message bubbles in the Android app
            if assistant_response_text and assistant_response_text.strip():
                # Send structured response with request_id and conversation_id
                response_payload = {
                    "response": assistant_response_text,
                    "request_id": request_id,
                    "conversation_id": saved_conversation_id,  # Include real conversation_id for client sync
                    "client_chat_id": outbound_chat_id(saved_conversation_id),  # Echo back the client's chat id
                    "client_message_id": client_message_id,  # Echo back the client's message ID
                    "timestamp": saved_timestamp,  # Authoritative stored timestamp so client adopts server ordering (no local +1 recompute)
                    "type": "response"  # Indicate this is a direct response (vs broadcast)
                }
                direct_send_succeeded = await safe_websocket_send(response_payload)
                if direct_send_succeeded:
                    logger.info(f"Successfully sent response for request {request_id} to session {session_id}")
                else:
                    logger.info(f"WebSocket send failed but response saved to database: conversation_id={saved_conversation_id}, request_id={request_id}, will be available on reconnect")

                # Broadcast to other WebSocket sessions for the same conversation
                # Use same format as regular response so clients can process it correctly
                broadcast_payload = {
                    "response": assistant_response_text,
                    "request_id": request_id,  # Include request_id so clients can track the message
                    "conversation_id": processing_conversation_id,  # Send the real conversation ID
                    "client_chat_id": outbound_chat_id(processing_conversation_id),  # Include for client validation
                    "client_message_id": client_message_id,  # Include for completeness
                    "timestamp": saved_timestamp,  # Authoritative stored timestamp so client adopts server ordering (no local +1 recompute)
                    "type": "broadcast"  # Keep type to indicate it's a broadcast
                }
                # Bot responses should go to ALL sessions - they originate from the server, not from any client session
                # One channel per conversation, keyed by client_chat_id
                # Only exclude session if direct send succeeded - if it failed, include it in broadcast so client can receive on reconnect
                await broadcast_to_conversation(client_chat_id, broadcast_payload, exclude_session=origin_session_id if direct_send_succeeded else None)
                logger.info(f"Broadcasted assistant message to all sessions for conversation {processing_conversation_id}")
            else:
                logger.info(f"Skipping empty response broadcast for tool-only response (request {request_id})")
        elif skip_duplicate_response or response_not_stored:
            # No reply will reach the phone for this request, so close it there;
            # otherwise the app keeps waiting for one.
            await safe_websocket_send(reply_dedupe.reply_dropped_notice(request_id))
            logger.info(f"Told the client request {request_id} will get no reply")

        # Clean up old request tracking data
        # Do this after saving the bot response to ensure we have the latest message IDs
        if save_result and redis_managers and "request_messages" in redis_managers:
            try:
                # Get all non-cancelled bot message IDs
                bot_message_ids = get_non_cancelled_bot_message_ids(saved_conversation_id)

                # Clean up requests that have 2+ bot messages after them
                cleaned_count = await redis_managers["request_messages"].cleanup_old_requests(
                    saved_conversation_id, bot_message_ids
                )

                if cleaned_count > 0:
                    logger.info(f"Cleaned up {cleaned_count} old request tracking entries for conversation {saved_conversation_id}")
            except Exception as e:
                logger.warning(f"Error cleaning up old request tracking: {e}")

        # Mark request as completed successfully
        await set_request_state(request_id, "completed", {
            "session_id": session_id,
            "conversation_id": session_conversation_id,
            "response_sent": True,
            "completion_time": time.time()
        })

        return session_conversation_id
    
    except asyncio.CancelledError:
        # Handle task cancellation gracefully
        # The task was cancelled before reaching Claude (interrupt detected early)
        logger.info(f"Request {request_id} was cancelled (task cancellation)")
        await set_request_state(request_id, "cancelled", {
            "session_id": session_id,
            "conversation_id": session_conversation_id,
            "cancelled_at": time.time()
        })
        # Don't re-raise - let the finally block run for cleanup
        return session_conversation_id
    
    except Exception as e:
        # This is a catch-all for any errors that weren't handled by specific handlers above
        # Should be rare, but ensures user always gets feedback
        logger.error(f"Unexpected error processing request {request_id}: {str(e)}")
        logger.error(f"This error should have been caught by a specific handler - please investigate")

        # Check if this request was already cancelled (e.g., by subset detection)
        request_state = await get_request_state(request_id)
        is_cancelled = request_state and request_state.get("state") == "cancelled"

        if is_cancelled:
            logger.info(f"Request {request_id} was already cancelled - saving error but marking as cancelled")

        await set_request_state(request_id, "failed" if not is_cancelled else "cancelled", {
            "session_id": session_id,
            "conversation_id": session_conversation_id,
            "error": str(e),
            "error_time": time.time()
        })

        # Send error message to user
        error_message = "An unexpected error occurred. Please try again."
        error_payload = {
            "type": "error",
            "code": "UNEXPECTED_ERROR",
            "message": error_message,
            "request_id": request_id,
            "conversation_id": session_conversation_id,
            "client_chat_id": outbound_chat_id(),
            "client_message_id": client_message_id
        }

        # Try to save to database
        error_json_content = json.dumps(error_payload)
        local_objects = redis_managers.get("local_objects") if redis_managers else None
        try:
            save_message_to_db(
                user_id=user_id,
                conversation_id=processing_conversation_id,
                content=error_json_content,
                message_sender="ASSISTANT",
                request_id=request_id,
                client_chat_id=client_chat_id,  # resolves the row if the error came before the USER save
                content_type="text",
                mark_cancelled=is_cancelled,  # Mark as cancelled if request was cancelled
                local_objects=local_objects
            )
        except Exception as save_error:
            logger.error(f"Failed to save unexpected error to database: {save_error}")

        # Try to send via WebSocket (only if not cancelled)
        if not is_cancelled:
            await safe_websocket_send(error_payload)
        else:
            logger.info(f"Skipping WebSocket send for cancelled request {request_id}")

        # Don't raise - error has been handled
        return session_conversation_id
        
    finally:
        # Clean up tracking
        if request_id:
            # Remove Claude stream from tracking
            if redis_managers and "local_objects" in redis_managers:
                await redis_managers["local_objects"].remove_stream(request_id)
            
            # Remove from local task tracking
            if redis_managers and "local_objects" in redis_managers:
                await redis_managers["local_objects"].remove_task(request_id)
            
            # Remove from active requests (both local and Redis)
            await remove_active_request(session_id, request_id)
            logger.debug(f"Removed request {request_id} from active requests for session {session_id}")
        
        # Clean up chat session if WebSocket is disconnected and no more active tasks
        # This ensures we don't leak memory from disconnected sessions
        try:
            # Check if WebSocket is still connected
            websocket_connected = False
            try:
                # Try to check WebSocket state without sending anything
                # WebSocket.client_state tells us if it's connected
                websocket_connected = websocket.client_state.name == "CONNECTED"
            except:
                websocket_connected = False
            
            # If disconnected and no more active tasks for this session, clean up chat history
            if not websocket_connected:
                # IMPORTANT: The chat context is shared by every socket on this chat. If another
                # socket (e.g. a reconnect) is registered for the chat, leave the context alone.
                other_sockets = []
                if redis_managers and "local_objects" in redis_managers:
                    registrations = await redis_managers["local_objects"].get_conversation_websockets(client_chat_id)
                    other_sockets = [sid for sid, ws in registrations if ws is not websocket]

                if other_sockets:
                    logger.info(f"Skipping cleanup for session {session_id}: other WebSocket(s) on the chat: {other_sockets}")
                else:
                    active_reqs = await get_active_requests(session_id)
                    session_has_active_requests = bool(active_reqs)

                    if not session_has_active_requests:
                        messages = await get_chat_messages(session_id)
                        if messages:
                            await clear_chat_session(session_id)
                            logger.info(f"Cleaned up chat session {session_id} after task completion (WebSocket disconnected)")
        except Exception as e:
            logger.warning(f"Error during post-task cleanup for session {session_id}: {str(e)}")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)