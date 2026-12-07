"""The two writes, against a temporary relay root. Never the live tree.

    python -m unittest discover -s room/tests -t .
"""
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import config, db, writes
from room.store import Store


def _write(path, text="---\nrelay-origin: x\nrelay-kind: report\n---\nbody\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class RelayRoot(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self._saved, self._saved_bridge = config.RELAY_ROOT, config.BRIDGE_ENABLED
        config.RELAY_ROOT, config.BRIDGE_ENABLED = self.root, True      # P49-13: the bridge is off by default, and these write relay files
        self.arc = self.root / "T_arc"
        (self.arc / "inbox").mkdir(parents=True)
        (self.arc / "read").mkdir()

    def tearDown(self):
        config.RELAY_ROOT, config.BRIDGE_ENABLED = self._saved, self._saved_bridge
        self._tmp.cleanup()


class SupersedeTarget(RelayRoot):
    def test_desk_answer_newer_than_broadcast_is_not_the_target(self):
        """oc's ruling: a broadcast never retires a Desk answer, even a newer one."""
        _write(self.arc / "read" / "from_jake_to_all_004.md")
        _write(self.arc / "inbox" / "from_jake_to_ccx_009.md")      # a Desk answer, newer
        self.assertEqual(writes.supersede_target(str(self.arc)), "from_jake_to_all_004.md")

    def test_only_desk_answers_means_nothing_to_supersede(self):
        _write(self.arc / "inbox" / "from_jake_to_ccx_003.md")
        self.assertIsNone(writes.supersede_target(str(self.arc)))
        with self.assertRaises(writes.RoomError) as e:
            writes.broadcast({"arc": "T_arc", "target": "all", "body": "x", "supersedes": True})
        self.assertEqual(e.exception.status, 400)
        self.assertIn("nothing to supersede", e.exception.detail)
        self.assertEqual(len(os.listdir(self.arc / "inbox")), 1)   # nothing written

    def test_broadcast_header_names_the_broadcast(self):
        _write(self.arc / "read" / "from_jake_to_all_002.md")
        _write(self.arc / "inbox" / "from_jake_to_ccx_005.md")
        r = writes.broadcast({"arc": "T_arc", "target": "all", "body": "retire it", "supersedes": True})
        self.assertEqual(r["supersedes"], "from_jake_to_all_002.md")
        self.assertEqual(r["filename"], "from_jake_to_all_006.md")   # numbered past every from_jake_
        text = (self.arc / "inbox" / r["filename"]).read_text(encoding="utf-8")
        self.assertIn("relay-supersedes: from_jake_to_all_002.md\n", text)

    def test_directed_supersede_retires_only_that_seats_newest(self):
        """oc, on occ's review: a directed supersede retires the owner's newest file to THAT seat, never a
        broadcast and never another seat's, even when those are newer."""
        _write(self.arc / "read" / "from_jake_to_occ_002.md")
        _write(self.arc / "read" / "from_jake_to_occ_004.md")
        _write(self.arc / "inbox" / "from_jake_to_all_007.md")       # newer broadcast
        _write(self.arc / "inbox" / "from_jake_to_cc1_008.md")       # newer, another seat
        self.assertEqual(writes.supersede_target(str(self.arc), "occ"), "from_jake_to_occ_004.md")
        r = writes.broadcast({"arc": "T_arc", "target": "occ", "body": "retire it", "supersedes": True})
        self.assertEqual(r["supersedes"], "from_jake_to_occ_004.md")
        self.assertIn("relay-supersedes: from_jake_to_occ_004.md\n", (self.arc / "inbox" / r["filename"]).read_text(encoding="utf-8"))

    def test_directed_supersede_with_nothing_to_that_seat_refuses(self):
        _write(self.arc / "read" / "from_jake_to_all_002.md")
        with self.assertRaises(writes.RoomError) as e:
            writes.broadcast({"arc": "T_arc", "target": "occ", "body": "x", "supersedes": True})
        self.assertEqual(e.exception.status, 400)
        self.assertIn("from_jake_to_occ_", e.exception.detail)

    def test_a_seat_named_like_a_prefix_is_not_confused(self):
        _write(self.arc / "read" / "from_jake_to_oc_003.md")
        _write(self.arc / "read" / "from_jake_to_oc_out_009.md")     # a different seat, `oc_out`
        self.assertEqual(writes.supersede_target(str(self.arc), "oc"), "from_jake_to_oc_003.md")
        self.assertEqual(writes.supersede_target(str(self.arc), "oc_out"), "from_jake_to_oc_out_009.md")

    def test_the_preview_reads_each_arc_once_per_pass(self):
        _write(self.arc / "read" / "from_jake_to_all_002.md")
        _write(self.arc / "read" / "from_jake_to_occ_005.md")
        real, calls = writes.jake_files, []
        writes.jake_files = lambda d: calls.append(d) or real(d)
        try:
            writes.annotate_arcs([{"arc": "T_arc", "writable": True}], self.root)
        finally:
            writes.jake_files = real
        self.assertEqual(len(calls), 1)

    def test_the_preview_map_agrees_with_the_write_per_recipient(self):
        _write(self.arc / "read" / "from_jake_to_all_002.md")
        _write(self.arc / "read" / "from_jake_to_occ_005.md")
        rows = writes.annotate_arcs([{"arc": "T_arc", "writable": True}], self.root)
        self.assertEqual(rows[0]["supersede_targets"], {"all": "from_jake_to_all_002.md", "occ": "from_jake_to_occ_005.md"})
        wrote = writes.broadcast({"arc": "T_arc", "target": "occ", "body": "x", "supersedes": True})
        self.assertEqual(wrote["supersedes"], rows[0]["supersede_targets"]["occ"])


class Broadcast(RelayRoot):
    def test_unknown_key_refused_by_name(self):
        with self.assertRaises(writes.RoomError) as e:
            writes.broadcast({"arc": "T_arc", "body": "x", "superceeds": True})
        self.assertIn("superceeds", e.exception.detail)

    def test_collision_skips_to_the_next_number(self):
        _write(self.arc / "read" / "from_jake_to_oc_3.md")          # unpadded, another recipient
        _write(self.arc / "inbox" / "from_jake_to_all_002.md")
        r = writes.broadcast({"arc": "T_arc", "target": "all", "body": "x"})
        self.assertEqual(r["filename"], "from_jake_to_all_004.md")
        self.assertIsNone(r["supersedes"])

    # The BOM case moved with the Desk to the log: test_desk.TheDeskIsTheLog.test_a_bom_before_the_fence_does_not_hide_the_ask.
    pass


class BroadcastTarget(RelayRoot):
    """P37-4 #1 (R28): a broadcast to a name nobody on the arc holds was a 200 that reached no one (Project Canon 0.4). The
    live route always hands in `seating`; None skips the check and is for the file-only tests above."""
    seating = types.SimpleNamespace(chairs=("c1",), configured=lambda c: c == "c1")

    def setUp(self):
        super().setUp()
        saved = (config.ROOM_ARC, config.BRIDGE_ENABLED)
        config.ROOM_ARC, config.BRIDGE_ENABLED = "T_arc", True
        self.addCleanup(lambda: (setattr(config, "ROOM_ARC", saved[0]), setattr(config, "BRIDGE_ENABLED", saved[1])))
        self.relay = {"h1": {"instance": "cc9", "arc": "T_arc"}, "h2": {"instance": "far", "arc": "B_arc"}}
        patcher = mock.patch.object(writes.roster, "load_declarations", side_effect=lambda: self.relay)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, target, guests=None, bridge=True):
        config.BRIDGE_ENABLED = bridge
        return writes.broadcast({"arc": "T_arc", "target": target, "body": "x"}, guests=guests, seating=self.seating)

    def refused(self, target, **kw):
        before = sorted(os.listdir(self.arc / "inbox"))
        with self.assertRaises(writes.RoomError) as e:
            self.send(target, **kw)
        self.assertEqual(e.exception.status, 400)
        self.assertEqual(sorted(os.listdir(self.arc / "inbox")), before)     # refused before any file
        return e.exception.detail

    def test_a_name_nobody_holds_is_refused_by_name_and_writes_nothing(self):
        self.assertIn("'ghost' is not a seat on T_arc", self.refused("ghost"))
        self.assertIn("'far' is not a seat", self.refused("far"))           # declared, but on another arc

    def test_a_configured_chair_a_declared_relay_instance_and_a_live_guest_pass(self):
        guests = types.SimpleNamespace(names=lambda: {"gx", "gone"}, live=lambda n: n == "gx",
                                       fan_out=lambda *a: {"sent": [], "failed": []})
        for target in ("c1", "cc9", "gx"):
            with self.subTest(target=target):
                self.assertTrue(self.send(target, guests=guests)["filename"].startswith(f"from_jake_to_{target}_"))
        self.assertIn("'gone' is not a seat", self.refused("gone", guests=guests))      # a revoked guest is not a recipient

    def test_all_needs_a_recipient_and_a_guest_or_relay_instance_counts(self):
        empty = types.SimpleNamespace(chairs=(), configured=lambda c: False)
        self.relay = {}
        with self.assertRaises(writes.RoomError) as e:
            writes.broadcast({"arc": "T_arc", "target": "all", "body": "x"}, seating=empty)
        self.assertIn("nobody on T_arc can receive", e.exception.detail)
        guests = types.SimpleNamespace(names=lambda: {"gx"}, live=lambda n: True, fan_out=lambda *a: {"sent": ["gx"], "failed": []})
        self.assertIn("filename", writes.broadcast({"arc": "T_arc", "target": "all", "body": "x"}, guests=guests, seating=empty))
        self.relay = {"h1": {"instance": "cc9", "arc": "T_arc"}}
        self.assertIn("filename", writes.broadcast({"arc": "T_arc", "target": "all", "body": "x"}, seating=empty))

    def test_unreadable_declarations_leave_the_relay_set_empty_and_say_so(self):
        with mock.patch.object(writes.roster, "load_declarations", side_effect=ValueError("bad")):
            self.assertIn("relay declarations will not read", self.refused("cc9"))

    def test_the_bridge_off_branch_refuses_before_it_records_an_event(self):
        config.BRIDGE_ENABLED = False
        store, log = Store(), db.Log(self.root / "room.db")
        try:
            with self.assertRaises(writes.RoomError) as e:
                writes.broadcast({"arc": "T_arc", "target": "ghost", "body": "x"}, store, log, seating=self.seating)
            self.assertEqual(e.exception.status, 400)
            self.assertEqual(log.since(0), [])
        finally:
            log.close()                                                      # before tearDown removes the temp dir

if __name__ == "__main__":
    unittest.main()
