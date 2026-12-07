"""mcp `status` shows the roster the cockpit draws (cc1 room:8373, oc room:8543 item 2): a row seats.py hides is not a
chair in `status` either, and each hidden row is still named with its reason.

    python -m unittest room.tests.test_status_hidden
"""
import pathlib
import tempfile
import unittest

from room import db, mcp
from room.store import Store

ARC = "T_arc"


class StatusHidden(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=tmp / "relay")

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def test_a_hidden_row_is_not_a_chair_but_is_named(self):
        self.store.set_roster([
            {"chair": "cc1", "arc": ARC, "status": "idle", "unread": 0, "declared": True, "hidden": False},
            {"chair": "cxw", "arc": None, "status": None, "unread": None, "declared": True, "hidden": True,
             "hidden_why": "not declared on this arc, and quiet 30 min"},
            {"chair": "c1", "arc": ARC, "status": "idle", "hidden": True, "hidden_why": "a test chair"},
        ])
        out = self.room.call("c1", "status", {})
        self.assertEqual([r["chair"] for r in out["roster"]], ["cc1"])
        self.assertEqual(out["hidden"], [{"chair": "cxw", "why": "not declared on this arc, and quiet 30 min"},
                                         {"chair": "c1", "why": "a test chair"}])

    def test_a_row_with_no_hidden_field_is_shown(self):
        self.store.set_roster([{"chair": "oc", "arc": ARC, "status": "idle"}])
        out = self.room.call("c1", "status", {})
        self.assertEqual(([r["chair"] for r in out["roster"]], out["hidden"]), (["oc"], []))


if __name__ == "__main__":
    unittest.main()
