"""Pre-execution duplicate guard for mutating tools.

Concurrent requests in one conversation run independent agent loops, so two
models can independently decide to perform the same mutation before either
result exists in shared context (see the 2026-08-10 duplicate Asana task
incidents). Context propagation cannot fix that — at decision time the
information does not exist yet. This module closes the gap at execution time
instead: successful mutating calls are recorded in Redis with a short TTL, and
a later similar call is answered with a synthetic "are you sure?" tool result
rather than being executed.

The guard asks rather than blocks. A wrong match costs one extra model turn; a
wrong block would silently drop a task the user asked for. That asymmetry is
why the matching below is deliberately loose.
"""

import json
import logging
import time
from difflib import SequenceMatcher
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_redis_client = None

WINDOW_SECONDS = 60
SIMILARITY_THRESHOLD = 0.6
_MAX_ENTRIES_SCANNED = 20


def init_redis_client(client):
    """Set the Redis client used to share recent-call state across workers."""
    global _redis_client
    _redis_client = client


def _normalize(text: str) -> str:
    """Lowercase and strip non-alphanumerics so punctuation and hyphenation
    differences ('doctor finder' vs 'doctor-finding') do not defeat matching."""
    return "".join(ch for ch in (text or "").lower() if ch.isalnum() or ch == " ").strip()


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, _normalize(a), _normalize(b)).ratio()


def _match_asana_create(new_args: Dict, old_args: Dict) -> bool:
    """Same parent and a roughly similar title. Parent must match exactly:
    the same title under a different parent is a deliberate, different task."""
    if (new_args.get("parent_task_gid") or None) != (old_args.get("parent_task_gid") or None):
        return False
    return _similar(new_args.get("name", ""), old_args.get("name", "")) >= SIMILARITY_THRESHOLD


def _summarize_asana_create(result: Any) -> Any:
    if isinstance(result, dict):
        return {"gid": result.get("gid"), "name": result.get("name")}
    return result


def _summarize_status(result: Any) -> Any:
    """Screen-agent results are small status dicts; keep the shape, drop bulk."""
    if isinstance(result, dict):
        return {k: v for k, v in result.items() if k in ("status", "success", "action", "message")}
    return result


def _digits(text: Any) -> str:
    return "".join(ch for ch in str(text or "") if ch.isdigit())


def _same(new_args: Dict, old_args: Dict, *fields: str) -> bool:
    """Exact equality on each field, compared as normalized strings so that
    139 and "139" (or a missing field and None) are the same value."""
    return all(str(new_args.get(f) if new_args.get(f) is not None else "").strip().lower()
               == str(old_args.get(f) if old_args.get(f) is not None else "").strip().lower()
               for f in fields)


def _text_similar(field: str):
    def matcher(new_args: Dict, old_args: Dict) -> bool:
        return _similar(new_args.get(field, ""), old_args.get(field, "")) >= SIMILARITY_THRESHOLD
    return matcher


def _match_send_message(new_args: Dict, old_args: Dict) -> bool:
    """Same app and roughly the same text. A different app is a different
    recipient channel, which is a deliberate second send."""
    return _same(new_args, old_args, "app") and _text_similar("message")(new_args, old_args)


def _match_health_log(new_args: Dict, old_args: Dict) -> bool:
    return _same(new_args, old_args, "data_type", "value", "date")


def _match_alarm(new_args: Dict, old_args: Dict) -> bool:
    return _same(new_args, old_args, "hour", "minute")


def _match_timer(new_args: Dict, old_args: Dict) -> bool:
    return _same(new_args, old_args, "seconds")


def _match_dial(new_args: Dict, old_args: Dict) -> bool:
    return _digits(new_args.get("phone_number")) == _digits(old_args.get("phone_number"))


def _match_any(new_args: Dict, old_args: Dict) -> bool:
    """Pressing call twice within the window is always the same call."""
    return True


def _match_calendar_save(new_args: Dict, old_args: Dict) -> bool:
    """Only a save is irreversible; drafts are previews and may repeat freely.
    A save that follows a draft is the normal flow, not a duplicate.
    An edit repeats only when it targets the same occurrence of the same event
    (every occurrence of a series shares its event_id), with the same scope,
    and asks for exactly the same changes."""
    if new_args.get("action") == "edit" and old_args.get("action") == "edit":
        return _same(new_args, old_args, "event_id", "occurrence_start", "scope",
                     "title", "begin_time", "end_time",
                     "description", "location", "attendees", "remove_attendees")
    if new_args.get("action") != "save" or old_args.get("action") != "save":
        return False
    return (_same(new_args, old_args, "begin_time")
            and _text_similar("title")(new_args, old_args))


def _match_music_queue(new_args: Dict, old_args: Dict) -> bool:
    """Queueing stacks the same track twice. Play is a retry (the prompt tells
    the model to retry once) and play_next twice is a deliberate repeat."""
    if new_args.get("action") != "queue" or old_args.get("action") != "queue":
        return False
    return _text_similar("query")(new_args, old_args)


def _match_import_contact(new_args: Dict, old_args: Dict) -> bool:
    return _same(new_args, old_args, "candidate_id")


def _same_text(new_args: Dict, old_args: Dict, *fields: str) -> bool:
    """The same words, ignoring case and punctuation. Not fuzzy: a corrected
    spelling or an edited draft is one character away from the original and
    must still run ('268 Bing Avenue' then '268 Byng Avenue')."""
    return all(_normalize(str(new_args.get(f) or "")) == _normalize(str(old_args.get(f) or ""))
               for f in fields)


def _match_maps_directions(new_args: Dict, old_args: Dict) -> bool:
    """Same destination picked the same way with the same travel mode. A
    repeat exits the navigation already running and starts it again."""
    return (_same_text(new_args, old_args, "search", "fragment")
            and _same(new_args, old_args, "mode", "position"))


def _match_maps_location_search(new_args: Dict, old_args: Dict) -> bool:
    return _same_text(new_args, old_args, "address_keyword")


def _match_maps_phrase_search(new_args: Dict, old_args: Dict) -> bool:
    return _same_text(new_args, old_args, "search_phrase")


def _match_maps_select(new_args: Dict, old_args: Dict) -> bool:
    return _same(new_args, old_args, "position") and _same_text(new_args, old_args, "fragment")


def _match_draft(new_args: Dict, old_args: Dict) -> bool:
    """Exactly the same draft for the same chat. An edit (different message,
    or a previous_text to track changes against) is a new draft."""
    return (_same(new_args, old_args, "app", "contact_name")
            and _same_text(new_args, old_args, "message", "previous_text"))


def _match_delete_alarm(new_args: Dict, old_args: Dict) -> bool:
    return _same(new_args, old_args, "hour", "minute")


# Tools guarded by this module, and how to compare two calls to them.
# Add an entry here to extend the guard to another mutating tool. Tools whose
# repeat is visible to someone else or leaves a duplicate record belong here,
# and so do the Maps, draft and delete-alarm screen actions, whose repeat
# redoes work the user watches (2026-12-24: two requests each started the same
# navigation). Those match on exact arguments only. Screen actions the model
# repeats on purpose (launch, click, scroll, back, play) must stay out.
#   matcher:    (new_args, old_args) -> bool
#   summarizer: result -> compact result to show the model
#   noun/verb:  wording of the warning, "A very similar {noun} was already {verb}"
GUARDS = {
    "get_new_asana_task_id": {
        "matcher": _match_asana_create,
        "summarizer": _summarize_asana_create,
        "noun": "task",
        "verb": "created",
    },
    "agent_send_message": {
        "matcher": _match_send_message,
        "summarizer": _summarize_status,
        "noun": "message",
        "verb": "sent",
    },
    "agent_submit_bug_report": {
        "matcher": _text_similar("message"),
        "summarizer": _summarize_status,
        "noun": "bug report",
        "verb": "submitted",
    },
    "agent_log_health_data": {
        "matcher": _match_health_log,
        "summarizer": _summarize_status,
        "noun": "health entry",
        "verb": "logged",
    },
    "agent_set_alarm": {
        "matcher": _match_alarm,
        "summarizer": _summarize_status,
        "noun": "alarm",
        "verb": "set",
    },
    "agent_set_timer": {
        "matcher": _match_timer,
        "summarizer": _summarize_status,
        "noun": "timer",
        "verb": "set",
    },
    "agent_dial_phone_number": {
        "matcher": _match_dial,
        "summarizer": _summarize_status,
        "noun": "number",
        "verb": "dialed",
    },
    "agent_press_call_button": {
        "matcher": _match_any,
        "summarizer": _summarize_status,
        "noun": "call",
        "verb": "placed",
    },
    "agent_calendar_event": {
        "matcher": _match_calendar_save,
        "summarizer": _summarize_status,
        "noun": "calendar event",
        "verb": "saved",
    },
    "agent_youtube_music": {
        "matcher": _match_music_queue,
        "summarizer": _summarize_status,
        "noun": "track",
        "verb": "queued",
    },
    "import_contact": {
        "matcher": _match_import_contact,
        "summarizer": _summarize_status,
        "noun": "contact",
        "verb": "imported",
    },
    "add_contact_preference": {
        "matcher": _text_similar("real_name"),
        "summarizer": _summarize_status,
        "noun": "contact",
        "verb": "added",
    },
    "agent_get_google_maps_directions": {
        "matcher": _match_maps_directions,
        "summarizer": _summarize_status,
        "noun": "directions request",
        "verb": "run",
    },
    "agent_search_google_maps_location": {
        "matcher": _match_maps_location_search,
        "summarizer": _summarize_status,
        "noun": "Maps location search",
        "verb": "run",
    },
    "agent_search_google_maps_phrase": {
        "matcher": _match_maps_phrase_search,
        "summarizer": _summarize_status,
        "noun": "Maps search",
        "verb": "run",
    },
    "agent_select_location_from_list": {
        "matcher": _match_maps_select,
        "summarizer": _summarize_status,
        "noun": "Maps list selection",
        "verb": "made",
    },
    "agent_draft_message": {
        "matcher": _match_draft,
        "summarizer": _summarize_status,
        "noun": "draft",
        "verb": "shown",
    },
    "agent_delete_alarm": {
        "matcher": _match_delete_alarm,
        "summarizer": _summarize_status,
        "noun": "alarm",
        "verb": "deleted",
    },
}

CONFIRM_DUPLICATE_PROPERTY = {
    "type": "boolean",
    "description": (
        "Leave this out on a normal call. Only set it to true after a previous call "
        "returned duplicate_warning and you are confident the user genuinely wants "
        "this as a separate, additional action on top of the one already done."
    ),
}


def advertise_confirm_duplicate(tool_list):
    """Add the confirm_duplicate flag to the advertised schema of every guarded
    tool so the model can act on build_duplicate_warning's how_to_proceed.
    Mutates and returns the list; idempotent."""
    for tool in tool_list:
        if tool.get("name") in GUARDS:
            props = tool.setdefault("input_schema", {}).setdefault("properties", {})
            props.setdefault("confirm_duplicate", dict(CONFIRM_DUPLICATE_PROPERTY))
    return tool_list


def is_guarded(tool_name: str) -> bool:
    return tool_name in GUARDS


def _key(tool_name: str, user_id: str) -> str:
    return f"recent_tool_calls:{user_id}:{tool_name}"


def is_device_timeout(result: Any) -> bool:
    """The server stopped waiting for the phone. Not a failure: the phone may
    still complete the action (see record_unconfirmed)."""
    return isinstance(result, dict) and str(result.get("status", "")).lower() == "timeout"


def _succeeded(result: Any) -> bool:
    """Only successful calls are recorded as done. Recording a failure would let
    the guard talk a later request out of a mutation that never happened. A
    device timeout is neither; it goes through record_unconfirmed instead."""
    if isinstance(result, dict):
        # Screen-agent tools report failure as {"status": "error"} without an
        # "error" key (e.g. a device timeout), so check both shapes.
        return "error" not in result and str(result.get("status", "")).lower() != "error"
    if isinstance(result, str):
        return not result.startswith("Error")
    return result is not None


async def record_call(tool_name: str, tool_args: Dict, user_id: str,
                      result: Any, request_id: Optional[str],
                      confirmed: bool = False) -> None:
    """Record a successful guarded call. `confirmed` marks one that ran with
    confirm_duplicate, which only changes the wording of a later warning.
    Never raises."""
    if not is_guarded(tool_name) or not user_id or _redis_client is None:
        return
    if not _succeeded(result):
        return
    try:
        now = time.time()
        entry = json.dumps({
            "args": tool_args,
            "result_summary": GUARDS[tool_name]["summarizer"](result),
            "ts": now,
            "request_id": request_id,
            "confirmed": bool(confirmed),
        })
        key = _key(tool_name, user_id)
        await _redis_client.zadd(key, {entry: now})
        await _redis_client.zremrangebyscore(key, 0, now - WINDOW_SECONDS)
        await _redis_client.expire(key, WINDOW_SECONDS * 2)
    except Exception as e:
        logger.warning(f"tool_dedupe.record_call failed for {tool_name}: {e}")


async def record_unconfirmed(tool_name: str, tool_args: Dict, user_id: str,
                             request_id: Optional[str],
                             device_request_id: Optional[str]) -> None:
    """Record a guarded call whose device result never arrived in time.

    The phone keeps working after the server gives up, so the action may still
    happen (2026-12-13: a send timed out, was retried, and both went out). Until
    the late result settles it (resolve_unconfirmed) the entry blocks a similar
    call just like a successful one, with a warning that says the outcome is
    unknown. Never raises."""
    if not is_guarded(tool_name) or not user_id or _redis_client is None:
        return
    try:
        now = time.time()
        entry = json.dumps({
            "args": tool_args,
            "result_summary": {"status": "timeout"},
            "ts": now,
            "request_id": request_id,
            "outcome": "unknown",
            "device_request_id": device_request_id,
            # build_unknown_outcome tells the model about this one directly.
            "shown": True,
        })
        key = _key(tool_name, user_id)
        await _redis_client.zadd(key, {entry: now})
        await _redis_client.zremrangebyscore(key, 0, now - WINDOW_SECONDS)
        await _redis_client.expire(key, WINDOW_SECONDS * 2)
    except Exception as e:
        logger.warning(f"tool_dedupe.record_unconfirmed failed for {tool_name}: {e}")


async def resolve_unconfirmed(tool_name: str, user_id: str,
                              device_request_id: Optional[str], result: Any) -> None:
    """Settle an unconfirmed entry once the device's late result arrives: a
    success becomes an ordinary recorded call, anything else is dropped so a
    retry runs freely. Never raises."""
    if not is_guarded(tool_name) or not user_id or not device_request_id or _redis_client is None:
        return
    try:
        now = time.time()
        key = _key(tool_name, user_id)
        for item in await _redis_client.zrangebyscore(key, now - WINDOW_SECONDS, now):
            entry = json.loads(item)
            if entry.get("outcome") != "unknown" or entry.get("device_request_id") != device_request_id:
                continue
            await _redis_client.zrem(key, item)
            if _succeeded(result) and not is_device_timeout(result):
                await record_call(tool_name, entry.get("args", {}), user_id,
                                  result, entry.get("request_id"))
            return
    except Exception as e:
        logger.warning(f"tool_dedupe.resolve_unconfirmed failed for {tool_name}: {e}")


def build_unknown_outcome(tool_name: str, timeout_seconds: Any) -> Dict:
    """The tool result for a guarded call that timed out, in place of the bare
    timeout (which the model treats as a failure and retries)."""
    noun = GUARDS[tool_name]["noun"]
    verb = GUARDS[tool_name].get("verb", "created")
    return {
        "status": "timeout",
        "outcome_unknown": True,
        "timeout_seconds": timeout_seconds,
        "message": (
            f"OUTCOME UNKNOWN. The phone did not confirm in time, but it may still have "
            f"finished: the {noun} may or may not have been {verb}. This is not a failure."
        ),
        "how_to_proceed": (
            f"Do not call {tool_name} again on your own: a retry could leave a duplicate "
            f"{noun}. Tell the user in a few words that you could not confirm it and that "
            f"they should check. If the phone reports back, this result is replaced with "
            f"the real outcome. Only if the user then asks you to try again, call "
            f"{tool_name} with confirm_duplicate=true."
        ),
    }


async def find_recent_similar(tool_name: str, tool_args: Dict,
                              user_id: str, confirmed: bool = False) -> Optional[Dict]:
    """Return the most recent similar call within the window that succeeded or
    whose outcome is still unknown (device timeout), or None.

    Every match returned here is about to be shown to a model in a warning, so
    it is marked "shown". A call carrying confirm_duplicate (confirmed=True) is
    held only by matches nobody has been shown yet: the flag answers the
    warnings already given, not a call that landed since. That is what stops
    two concurrent requests each confirming the same repeat (2026-12-15: two
    identical Asana tasks two seconds apart, both through the bypass) while
    still letting a deliberate third copy through — the held request has now
    seen the second one and can confirm again.
    Never raises — on any failure the caller proceeds with normal execution."""
    if not is_guarded(tool_name) or not user_id or _redis_client is None:
        return None
    try:
        now = time.time()
        key = _key(tool_name, user_id)
        raw = await _redis_client.zrangebyscore(key, now - WINDOW_SECONDS, now)
        matcher = GUARDS[tool_name]["matcher"]
        matches = []
        for item in reversed(raw[-_MAX_ENTRIES_SCANNED:]):
            entry = json.loads(item)
            if confirmed and entry.get("shown"):
                continue
            if matcher(tool_args, entry.get("args", {})):
                matches.append((item, entry))
        if not matches:
            return None
    except Exception as e:
        logger.warning(f"tool_dedupe.find_recent_similar failed for {tool_name}: {e}")
        return None
    await _mark_shown(key, matches)
    return matches[0][1]


async def _mark_shown(key: str, matches) -> None:
    """Flag entries as having been shown in a warning. Never raises: an entry
    left unmarked only costs a later confirmed call one extra warning."""
    for item, entry in matches:
        if entry.get("shown"):
            continue
        try:
            await _redis_client.zrem(key, item)
            await _redis_client.zadd(key, {json.dumps({**entry, "shown": True}): entry.get("ts", time.time())})
        except Exception as e:
            logger.warning(f"tool_dedupe._mark_shown failed for {key}: {e}")


def build_duplicate_warning(tool_name: str, entry: Dict, now: float) -> Dict:
    """The synthetic tool result returned instead of executing."""
    noun = GUARDS[tool_name]["noun"]
    verb = GUARDS[tool_name].get("verb", "created")
    seconds_ago = max(0, int(now - entry.get("ts", now)))
    if entry.get("outcome") == "unknown":
        return {
            "duplicate_warning": True,
            "executed": False,
            "message": (
                f"NOT EXECUTED. A very similar {noun} was attempted {seconds_ago} seconds "
                f"ago and the phone did not confirm in time. It may still have been {verb}, "
                f"so doing it again now could leave a duplicate."
            ),
            "seconds_ago": seconds_ago,
            "existing_call": {
                "args": entry.get("args"),
                "result": entry.get("result_summary"),
            },
            "how_to_proceed": (
                f"Tell the user you could not confirm the {noun} and that they should check. "
                f"Only if the user asks you to try again, call {tool_name} with "
                f"confirm_duplicate=true and it will run."
            ),
        }
    if entry.get("confirmed"):
        # The repeat was already confirmed and done once, most likely by a
        # concurrent request acting on the same user message.
        return {
            "duplicate_warning": True,
            "executed": False,
            "message": (
                f"NOT EXECUTED. This {noun} was already {verb} again {seconds_ago} seconds "
                f"ago with confirm_duplicate=true, shown below. Another request in this "
                f"conversation handled the same repeat while you were working, so the "
                f"{noun} the user asked for already exists."
            ),
            "seconds_ago": seconds_ago,
            "existing_call": {
                "args": entry.get("args"),
                "result": entry.get("result_summary"),
            },
            "how_to_proceed": (
                f"Almost always: do not call {tool_name} again. Tell the user the {noun} "
                f"was {verb}, referring to the existing one above. Only if the user "
                f"explicitly wants yet another {noun} on top of that one, call "
                f"{tool_name} again with confirm_duplicate=true and it will run."
            ),
        }
    return {
        "duplicate_warning": True,
        "executed": False,
        "message": (
            f"NOT EXECUTED. A very similar {noun} was already {verb} successfully "
            f"{seconds_ago} seconds ago, shown below. This usually means the user's "
            f"request was processed twice (for example they repeated themselves while "
            f"the first request was still running), and doing it again would leave a "
            f"duplicate. Assume it is the same {noun} unless you have a concrete reason "
            f"to think otherwise."
        ),
        "seconds_ago": seconds_ago,
        "existing_call": {
            "args": entry.get("args"),
            "result": entry.get("result_summary"),
        },
        "how_to_proceed": (
            f"If this really is a separate {noun} the user wants in addition to the one "
            f"above, call {tool_name} again with confirm_duplicate=true and it will run. "
            f"Otherwise do not call it again — tell the user the {noun} was already {verb}, "
            f"referring to the existing one above."
        ),
    }
