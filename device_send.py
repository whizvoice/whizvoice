"""Send a tool_execution payload to the Android device on the chat's live WebSocket.

Device tool modules receive the WebSocket captured when the turn started. If the phone drops
and reopens its connection during the turn, that object is dead: Starlette raises
"Unexpected ASGI message 'websocket.send', after sending 'websocket.close'" on every later
send, so each retry in the turn fails even though the phone is connected (bug 1525). Chat
replies already survive this because broadcast looks the chat's sockets up at send time;
this helper does the same for tool commands.

Candidate order (design choice): the captured socket while the registry still lists it,
then the newest socket registered for the chat, then the captured socket regardless. The
first successful send wins. Two devices on one chat could make "newest" the other device;
captured-first covers the common case and that is accepted.
"""
import json
import logging
from typing import Optional

import redis_helpers

logger = logging.getLogger(__name__)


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
    """Send `message` (JSON-serialised) to the device. Returns None on success, else the
    error text of the last failed attempt. `websocket` is the socket captured at turn start."""
    registered = await _registered_sockets(message.get("client_chat_id"))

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
