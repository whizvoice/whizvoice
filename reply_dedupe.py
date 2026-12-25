"""Dropping a text reply that another request has already given.

Two requests can end up answering the same user message (a retry, a resend).
The second reply to arrive is dropped rather than shown twice.
"""

from typing import Dict, List


def another_request_already_replied(db, conversation_id: int, request_id: str,
                                    message_ids: List[int]) -> bool:
    """True when a different request has already saved a text reply to the
    newest message this request is answering.

    Tool results are stored as USER rows and so are among message_ids, but they
    are not something to reply to: a tool result is stamped just before the
    reply of the request that ran the tool, so measuring from one makes that
    request's own reply look like an answer to a later message (2026-12-24: a
    second message sent while a song was being started got no reply)."""
    if not message_ids:
        return False
    newest = db.table("messages")\
        .select("timestamp")\
        .in_("id", list(message_ids))\
        .neq("content_type", "tool_result")\
        .order("timestamp", desc=True)\
        .limit(1)\
        .execute()
    if not newest.data:
        return False
    existing = db.table("messages")\
        .select("id")\
        .eq("conversation_id", conversation_id)\
        .eq("message_sender", "ASSISTANT")\
        .eq("content_type", "text")\
        .is_("cancelled", "null")\
        .neq("request_id", request_id)\
        .gte("timestamp", newest.data[0]["timestamp"])\
        .limit(1)\
        .execute()
    return bool(existing.data)


def reply_dropped_notice(request_id: str) -> Dict:
    """Tells the phone a request is finished and will get no reply, so it stops
    waiting. Same message as a confirmed cancel, which every app version handles."""
    return {"type": "cancelled", "cancelled_request_id": request_id, "request_id": request_id}
