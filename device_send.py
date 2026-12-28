"""Send a tool_execution payload to the Android device that asked for it, and make sure it arrives.

Device tool modules receive the WebSocket captured when the turn started. If the phone changes
networks during the turn that object is dead, and a write to it can even appear to succeed, so
the command vanishes and the tool waits out its whole timeout (bugs 1525 and 2024).

So the captured socket mainly tells which device asked. The command goes to that device's
newest connection to the chat (else the captured socket) and is held here until the phone acknowledges it
(note_ack). If the phone reconnects first, resend_pending sends it again; the phone drops a
second copy by request id. With no acknowledgement within ACK_WINDOW_SECONDS the outcome is
unknown, and the tool's wait_for_tool_result reports that at once. A command that could not be
sent fails as soon as the phone connects to another chat instead: it will not come back for it.

Held commands live in this process's memory. That works because nginx sends a device to the
same worker every time (whizvoice.com/nginx/whizvoice.com.conf).

A connection that gave no device_id, or a payload without client_chat_id, uses the older path:
the captured socket while the registry still lists it, then the chat's newest socket, then the
captured socket regardless. The first successful send wins and nothing is held.
"""
import asyncio
import json
import logging
from typing import Dict, Optional, Set, Tuple

import redis_helpers
import tool_payload_ids
from redis_managers import device_of
from tool_result_handler import tool_result_handler

logger = logging.getLogger(__name__)

# How long the phone has to acknowledge a command. Covers a Wi-Fi/cellular switch: the longest
# reconnect gap in bug 2024 was 7 s.
ACK_WINDOW_SECONDS = 8.0

UNCONFIRMED_TEXT = (
    "The phone's connection dropped and it did not confirm receiving this command, so it may or "
    "may not have run. Do not retry on your own. Tell the user what happened and ask whether to "
    "try again."
)

MOVED_TEXT = "Not sent: the phone had already switched to another chat."

# (client_chat_id, device_id) -> {request_id: payload} for commands not acknowledged yet
_held: Dict[Tuple[str, str], Dict[str, str]] = {}
# request_id -> True once the phone has shown it received the command, False once there is no point
# in waiting (never sent, and the phone moved to another chat)
_acks: Dict[str, asyncio.Future] = {}
# Held commands whose write failed, so the phone certainly does not have them
_unsent: Set[str] = set()
# device_id -> (client_chat_id, websocket) of the connection it opened last
_latest_connection: Dict[str, Tuple[str, object]] = {}


def _settle(request_id: Optional[str], received: bool) -> None:
    ack = _acks.get(request_id)
    if ack and not ack.done():
        ack.set_result(received)


def note_ack(request_id: Optional[str]) -> None:
    """The phone has this command. Called for its acknowledgement, and for any status or result,
    which prove the same thing. Ignored for a command nobody is waiting on."""
    _settle(request_id, True)


def _moved_to_another_chat(device_id: str, client_chat_id: str, failed_websocket) -> bool:
    """The device has opened another connection, for another chat. Then it will not reconnect to
    this one. A connection can carry several chats, so a chat mismatch alone proves nothing."""
    chat, websocket = _latest_connection.get(device_id, (client_chat_id, None))
    return chat != client_chat_id and websocket is not failed_websocket


async def resend_pending(client_chat_id: str, websocket) -> int:
    """The device connected to this chat: send it the chat's unacknowledged commands, and give up
    on commands for other chats that could not be sent. Returns how many were sent."""
    sent = 0
    device_id = device_of(websocket)
    if device_id:
        _latest_connection[device_id] = (client_chat_id, websocket)
        for (chat, device), commands in _held.items():
            if device == device_id and chat != client_chat_id:
                for request_id in _unsent.intersection(commands):
                    _settle(request_id, False)
    held = _held.get((client_chat_id, device_id), {})
    for request_id, payload in list(held.items()):
        if request_id not in held or _acks[request_id].done():
            continue  # settled while an earlier one was being sent
        try:
            await websocket.send_text(payload)
        except Exception as e:
            logger.warning(f"Re-send of {request_id} failed: {e}")
            continue
        sent += 1
        _unsent.discard(request_id)
        logger.info(f"Re-sent unacknowledged command {request_id} after the device reconnected")
    return sent


async def _send_until_acknowledged(turn_websocket, client_chat_id: str, device_id: str,
                                   message: dict, tool_name: str) -> Optional[str]:
    """Returns None once the caller should wait for the result, else why it was not sent."""
    request_id = message["request_id"]
    payload = json.dumps(message)
    key = (client_chat_id, device_id)
    # A fast tool can answer before the caller starts waiting for its result.
    tool_result_handler.register_pending_tool(request_id, tool_name)
    acknowledged = _acks[request_id] = asyncio.get_running_loop().create_future()
    # Held before the socket lookup, so a connection that opens after the lookup re-sends it.
    _held.setdefault(key, {})[request_id] = payload
    try:
        newest = await redis_helpers.redis_managers["local_objects"].newest_device_websocket(client_chat_id, device_id)
        # The app may use one connection for several chats, while it is registered under only one
        # of them. Then the turn's own socket is the right one; if it is dead, the re-send covers it.
        websocket = newest or turn_websocket
        try:
            await websocket.send_text(payload)
        except Exception as e:
            _unsent.add(request_id)
            if _moved_to_another_chat(device_id, client_chat_id, websocket):
                _settle(request_id, False)
            else:
                logger.warning(f"{tool_name or 'tool'}: send failed ({e}); holding {request_id} for the device's reconnect")
        try:
            if not await asyncio.wait_for(acknowledged, ACK_WINDOW_SECONDS):
                logger.warning(f"{tool_name or 'tool'}: {request_id} not sent, the device moved to another chat")
                return MOVED_TEXT
        except asyncio.TimeoutError:
            logger.warning(f"{tool_name or 'tool'}: no acknowledgement of {request_id} within {ACK_WINDOW_SECONDS}s; outcome unknown")
            tool_result_handler.mark_unconfirmed(request_id, UNCONFIRMED_TEXT, ACK_WINDOW_SECONDS)
        return None
    finally:
        # Also on cancellation: a command from a cancelled turn must not be sent later.
        _acks.pop(request_id, None)
        _unsent.discard(request_id)
        _held[key].pop(request_id, None)
        if not _held[key]:
            del _held[key]


async def _registered_sockets(client_chat_id: Optional[str]) -> list:
    """Live sockets registered for the chat, oldest first; empty when unknown or unavailable."""
    if not client_chat_id:
        return []
    managers = redis_helpers.redis_managers
    if not managers or "local_objects" not in managers:
        return []
    try:
        entries = await managers["local_objects"].get_conversation_websockets(client_chat_id)
    except Exception as e:
        logger.warning(f"Socket registry lookup failed for chat {client_chat_id}: {e}")
        return []
    return [ws for _, ws in entries]


async def send_tool_to_device(websocket, message: dict, tool_name: str = "") -> Optional[str]:
    """Send `message` (JSON-serialised) to the device. `websocket` is the socket captured at turn
    start. Returns None once the caller should wait for the result (which is an immediate
    "outcome unknown" if the phone never acknowledged), else the text of the send failure."""
    turn_request_id = tool_payload_ids.current_turn_request_id.get()
    if turn_request_id:
        message = {**message, "turn_request_id": turn_request_id}
    client_chat_id = message.get("client_chat_id")
    device_id = device_of(websocket)
    managers = redis_helpers.redis_managers
    if device_id and client_chat_id and managers and "local_objects" in managers:
        return await _send_until_acknowledged(websocket, client_chat_id, device_id, message, tool_name)

    registered = await _registered_sockets(client_chat_id)

    candidates = []
    if websocket is not None and any(ws is websocket for ws in registered):
        candidates.append(websocket)
    if registered:
        candidates.append(registered[-1])
    if websocket is not None:
        candidates.append(websocket)
    ordered = []
    for ws in candidates:
        if not any(ws is seen for seen in ordered):
            ordered.append(ws)

    payload = json.dumps(message)
    last_error: Optional[str] = "No connection to device available"
    for ws in ordered:
        try:
            await ws.send_text(payload)
        except Exception as e:
            last_error = str(e)
            logger.warning(f"{tool_name or 'tool'}: send failed on a socket ({last_error}); trying next candidate")
            continue
        if ws is not websocket:
            logger.info(f"{tool_name or 'tool'}: sent on the chat's newer socket (turn socket no longer live)")
        return None
    return last_error
