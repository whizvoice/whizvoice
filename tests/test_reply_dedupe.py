import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import reply_dedupe


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    """Just enough of the Supabase query builder to run the checks against rows in memory."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.columns = None

    def select(self, columns):
        self.columns = [c.strip() for c in columns.split(",")]
        return self

    def _keep(self, predicate):
        self.rows = [r for r in self.rows if predicate(r)]
        return self

    def eq(self, field, value):
        return self._keep(lambda r: r.get(field) == value)

    def neq(self, field, value):
        return self._keep(lambda r: r.get(field) != value)

    def in_(self, field, values):
        return self._keep(lambda r: r.get(field) in values)

    def is_(self, field, value):
        assert value == "null"
        return self._keep(lambda r: r.get(field) is None)

    def gte(self, field, value):
        return self._keep(lambda r: r.get(field) >= value)

    def order(self, field, desc=False):
        self.rows.sort(key=lambda r: r.get(field), reverse=desc)
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    def execute(self):
        return _Result([{c: r.get(c) for c in self.columns} for r in self.rows])


class FakeDb:
    def __init__(self, rows):
        self.rows = rows

    def table(self, name):
        assert name == "messages"
        return _Query(self.rows)


def row(id, sender, content_type, timestamp, request_id, cancelled=None, conversation_id=7):
    return {"id": id, "message_sender": sender, "content_type": content_type,
            "timestamp": timestamp, "request_id": request_id, "cancelled": cancelled,
            "conversation_id": conversation_id}


class TestAnotherRequestAlreadyReplied(unittest.TestCase):
    def already_replied(self, rows, request_id, message_ids):
        return reply_dedupe.another_request_already_replied(FakeDb(rows), 7, request_id, message_ids)

    def test_reply_to_an_earlier_message_does_not_count(self):
        # 2026-12-24: "play Golden" was still running its tool when a second message arrived.
        # The second request tracked the play request's tool result as well as its own text.
        # The play reply is stamped 1ms after that tool result, as every reply is.
        rows = [
            row(1, "USER", "text", "2026-12-24T17:57:40.000", "play"),
            row(2, "ASSISTANT", "tool_use", "2026-12-24T17:57:40.002", "play"),
            row(3, "USER", "text", "2026-12-24T17:57:46.500", "second"),
            row(4, "USER", "tool_result", "2026-12-24T17:57:40.003", "play"),
            row(5, "ASSISTANT", "text", "2026-12-24T17:57:40.004", "play"),
        ]
        self.assertFalse(self.already_replied(rows, "second", [4, 3]))

    def test_reply_to_the_same_latest_message_counts(self):
        # Two requests answering the same user message: the second reply is a duplicate.
        rows = [
            row(1, "USER", "text", "2026-12-24T17:57:40.000", "first"),
            row(2, "ASSISTANT", "text", "2026-12-24T17:57:40.001", "first"),
        ]
        self.assertTrue(self.already_replied(rows, "retry", [1]))

    def test_own_reply_does_not_count(self):
        rows = [
            row(1, "USER", "text", "2026-12-24T17:57:40.000", "first"),
            row(2, "ASSISTANT", "text", "2026-12-24T17:57:40.001", "first"),
        ]
        self.assertFalse(self.already_replied(rows, "first", [1]))

    def test_cancelled_reply_does_not_count(self):
        rows = [
            row(1, "USER", "text", "2026-12-24T17:57:40.000", "first"),
            row(2, "ASSISTANT", "text", "2026-12-24T17:57:40.001", "first",
                cancelled="2026-12-24T17:57:41.000"),
        ]
        self.assertFalse(self.already_replied(rows, "retry", [1]))

    def test_reply_in_another_conversation_does_not_count(self):
        rows = [
            row(1, "USER", "text", "2026-12-24T17:57:40.000", "first"),
            row(2, "ASSISTANT", "text", "2026-12-24T17:57:40.001", "other", conversation_id=8),
        ]
        self.assertFalse(self.already_replied(rows, "first", [1]))

    def test_only_tool_results_tracked_never_counts(self):
        rows = [
            row(4, "USER", "tool_result", "2026-12-24T17:57:40.003", "play"),
            row(5, "ASSISTANT", "text", "2026-12-24T17:57:40.004", "play"),
        ]
        self.assertFalse(self.already_replied(rows, "second", [4]))

    def test_nothing_tracked_never_counts(self):
        self.assertFalse(self.already_replied([], "second", []))


class TestReplyDroppedNotice(unittest.TestCase):
    def test_notice_is_the_cancelled_message_the_app_already_handles(self):
        self.assertEqual(reply_dedupe.reply_dropped_notice("req_1"),
                         {"type": "cancelled", "cancelled_request_id": "req_1", "request_id": "req_1"})


if __name__ == "__main__":
    unittest.main()
