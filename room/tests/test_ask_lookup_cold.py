"""P55-8 stage 1a: the six ask-by-id lookups read through Store.get, so an ask whose dict was evicted (hot dict gone, the
spine and SQLite still hold it) is still an ask, and a SQLite error is an error, never "the ask is absent". Eviction of an ask
is simulated by dropping its hot dict; no rule evicts a desk ask today (stage 1c is held).

    python -m unittest room.tests.test_ask_lookup_cold
"""
import pathlib
import sqlite3
import tempfile
import unittest
from unittest import mock

from room import db, writes
from room.store import Store
from room.tests.test_mcp import Base

ARC = "T_arc"


def evict(store, eid):
    """Drop the hot dict as `_trim` does (the spine, seq and SQLite row stay); fail if there was nothing to drop."""
    del store.events[eid]
    assert store.known(eid) and eid not in store.events


class AnswerTool(Base):
    def setUp(self):
        super().setUp()
        self.store.cold = self.log
        self.ask = self.call("ask", {"to": "oc", "items": ["D1: allow Write to X?"]})["structuredContent"]["id"]

    def test_an_evicted_ask_is_still_answered_by_the_answer_tool(self):
        evict(self.store, self.ask)
        r = self.call("answer", {"ref": self.ask, "disposition": "approve"}, chair="oc")
        self.assertFalse(r["isError"], r)
        self.assertEqual(r["structuredContent"]["answers"], self.ask)

    def test_a_sqlite_error_on_the_cold_read_propagates_not_an_absent_ask(self):
        evict(self.store, self.ask)
        with mock.patch.object(self.log, "get", side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaises(sqlite3.OperationalError):          # mcp.handle names only ToolError and LogError; this is neither
                self.call("answer", {"ref": self.ask, "disposition": "approve"}, chair="oc")
        self.assertEqual([e["kind"] for e in self.log.since(0)], ["ask"])                  # nothing recorded

    def test_an_unknown_id_is_still_not_an_ask(self):
        r = self.call("answer", {"ref": "room:99999", "disposition": "approve"}, chair="oc")
        self.assertTrue(r["isError"])
        self.assertIn("not an ask in the room log", r["content"][0]["text"])


class DeskAnswer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store.cold = self.log
        self.ask = db.record(self.log, self.store, frm="desk", to=["jake"], kind="ask", arc=ARC, meta={"ask_type": "decision"},
                             body="- A1: ship it?\n  options: Yes | No")["id"]
        self.payload = {"ask": self.ask, "answers": [{"tag": "A1", "disposition": "answered", "text": "Yes"}]}

    def test_an_evicted_ask_is_answered_through_the_desk_route(self):
        evict(self.store, self.ask)
        out = writes.desk_answer(self.payload, self.store, self.log)
        self.assertTrue(out)
        self.assertEqual([a["refs"] for a in self.log.answers_of(self.ask)], [[self.ask]])

    def test_a_sqlite_error_on_the_cold_read_propagates_and_records_nothing(self):
        evict(self.store, self.ask)
        with mock.patch.object(self.log, "get", side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaises(sqlite3.OperationalError):
                writes.desk_answer(self.payload, self.store, self.log)
        self.assertEqual(self.log.answers_of(self.ask), [])

    def test_an_unknown_ask_is_a_404_not_an_error(self):
        with self.assertRaises(writes.RoomError) as cm:
            writes.desk_answer({"ask": "room:99999", "answers": self.payload["answers"]}, self.store, self.log)
        self.assertEqual(cm.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
