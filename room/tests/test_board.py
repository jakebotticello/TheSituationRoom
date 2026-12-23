"""The board from the ROOM LOG (Phase 4 row 3): a chair's `room.board`, a relay seat's imported board file, and the
fold the panel reads. Real store, log and MCP room; a temp boards dir.

    python -m unittest discover -s room/tests -t .
"""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from room import board, db, guest_room, mcp, resolve, roomconfig
from room.store import Store
from room.tests.outside_topology import outside_topology

ARC = "T_arc"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self.boards = tmp / "boards"
        self.boards.mkdir()
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def call(self, args, chair="c1"):
        return mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": "board", "arguments": args}})["result"]

    def seat_file(self, items, hid="hid-cc9"):
        (self.boards / f"{hid}.json").write_text(json.dumps(
            {"harness_id": hid, "instance": "cc9", "arc": ARC, "items": items}), encoding="utf-8")

    def board(self):
        return board.build_board(board.events(self.store), self.store.roster)

    def items(self):
        return {it["key"]: it for b in self.board()["boards"] for it in b["items"]}


class Show(Base):
    """oc room:6961, owner room:6951/6957: a chair can READ the board it writes. `op: show` projects the one fold the
    cockpit draws (build_board) for the caller's arc; it never folds the events a second time and never writes."""

    def setUp(self):
        super().setUp()
        k = [self.call({"op": "add", "lede": f"item {n}"})["structuredContent"]["key"] for n in range(4)]
        self.call({"op": "done", "key": k[0]})
        self.call({"op": "defer", "key": k[1], "home": "cc6", "trigger": "a live misroute"})
        self.call({"op": "skip", "key": k[2], "home": "board", "trigger": "never"})
        self.call({"op": "add", "lede": "theirs"}, chair="c2")
        board.record(self.log, self.store, "c1", "OTHER_arc", "add", "c1#99", {"lede": "another arc"})
        self.keys = k

    def show(self, **args):
        return self.call(dict(op="show", **args))["structuredContent"]

    def test_the_arcs_board_by_section_compactly(self):
        s = self.show()
        self.assertEqual(s["arc"], ARC)
        self.assertEqual(s["tobuild"], [f"{self.keys[3]} · c1 · item 3", "c2#1 · c2 · theirs"])
        self.assertEqual(s["deferred"], [f"{self.keys[1]} · c1 · item 1 · home cc6 · trigger a live misroute"])
        self.assertEqual(s["skipped"], [f"{self.keys[2]} · c1 · item 2 · home board · trigger never"])
        self.assertEqual(s["built"], {"counts": {"c1": 1}, "last": []})
        self.assertNotIn("another arc", json.dumps(s), "only the caller's arc")

    def test_an_owner_filter_and_the_last_built(self):
        s = self.show(owner="c2", last=5)
        self.assertEqual((s["tobuild"], s["deferred"], s["built"]["counts"]), (["c2#1 · c2 · theirs"], [], {}))
        self.assertEqual(self.show(last=5)["built"]["last"], [f"{self.keys[0]} · c1 · item 0"])

    def test_it_is_the_cockpits_fold_and_writes_nothing(self):
        before = len(self.log.since(0))
        s = self.show()
        self.assertEqual(len(self.log.since(0)), before)
        shown = {line.split(" · ")[0] for sec in ("tobuild", "deferred", "skipped") for line in s[sec]}
        folded = {it["key"] for b in board.build_board(board.events(self.store), self.store.roster)["boards"] if b["arc"] == ARC
                  for it in b["items"] if it["section"] != "built"}
        self.assertEqual(shown, folded)

    def test_a_bad_filter_is_the_documented_refusal(self):
        for args in ({"owner": 5}, {"last": "3"}, {"last": -1}):
            with self.subTest(args=args):
                self.assertTrue(self.call(dict(op="show", **args))["isError"])


class TheRoomTool(Base):
    def test_unknown_key_is_refused_without_a_board_event(self):
        before = len(self.log.since(0))
        for op, fields in (("done", {}), ("defer", {"home": "h", "trigger": "t"}),
                           ("skip", {"home": "h", "trigger": "t"}), ("claim", {}), ("verify", {})):
            result = self.call({"op": op, "key": "missing#1", **fields})
            self.assertTrue(result["isError"])
            self.assertIn("unknown board key 'missing#1'", result["content"][0]["text"])
        self.assertEqual(len(self.log.since(0)), before)

    def test_add_then_done_is_one_item_folded_from_two_events(self):
        key = self.call({"op": "add", "lede": "cockpit Desk from the log", "summary": "row 3"})["structuredContent"]["key"]
        self.assertEqual(key, "c1#1")
        self.call({"op": "done", "key": key})
        it = self.items()[key]
        self.assertEqual((it["section"], it["owner"], it["lede"], it["source"]), ("built", "c1", "cockpit Desk from the log", "room"))
        evs = [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == "board"]
        self.assertEqual([(e["meta"]["op"], e["from"]) for e in evs], [("add", "c1"), ("done", "c1")])
        # cc5#8: the row carries its own add and done events, so the detail can cite them
        self.assertEqual(it["events"], [{"op": e["meta"]["op"], "id": e["id"], "by": "c1"} for e in evs])

    def test_a_deferral_without_a_home_and_a_trigger_is_refused_by_name(self):
        key = self.call({"op": "add", "lede": "x"})["structuredContent"]["key"]
        for op in ("defer", "skip"):
            r = self.call({"op": op, "key": key, "home": "cc2"})
            self.assertTrue(r["isError"], r)
            self.assertIn(f"{op} needs a home and a trigger", r["content"][0]["text"])
        self.call({"op": "defer", "key": key, "home": "cc2", "trigger": "a chair asks for it"})
        self.assertEqual(self.items()[key]["section"], "deferred")

    def test_the_other_refusals_are_named(self):
        for args, word in (({"op": "add"}, "add needs a lede"), ({"op": "done"}, "done needs the item's key"),
                           ({"op": "add", "lede": "x", "key": "c1#9"}, "the room names its key"),
                           ({"op": "shred", "key": "c1#1"}, "op must be one of")):
            r = self.call(args)
            with self.subTest(args=args):
                self.assertTrue(r["isError"])
                self.assertIn(word, r["content"][0]["text"])

    def test_another_arcs_key_is_unknown_here_and_its_item_is_untouched(self):
        """P37-3 F4: a key from another project's board passed the existence check, and the write moved that item."""
        board.record(self.log, self.store, "zz", "OTHER_arc", "add", "zz#1", {"lede": "another project's item"}, owner="zz")
        before = len(self.log.since(0))
        for op, fields in (("done", {}), ("defer", {"home": "h", "trigger": "t"}), ("skip", {"home": "h", "trigger": "t"}),
                           ("claim", {}), ("verify", {})):
            r = self.call({"op": op, "key": "zz#1", **fields})
            with self.subTest(op=op):
                self.assertTrue(r["isError"])
                self.assertIn("unknown board key 'zz#1'", r["content"][0]["text"])
        self.assertEqual(len(self.log.since(0)), before, "a refused write records nothing")
        self.assertEqual(self.items()["zz#1"]["section"], "tobuild")

    def test_a_local_move_an_old_write_left_on_a_foreign_key_does_not_make_it_ours(self):
        """revw 856668: before this fix a chair could already have written a done on another arc's key, and that local event stays in
        the log. The item is still the other project's (its first event), so the next local write is refused and adds no event."""
        board.record(self.log, self.store, "zz", "OTHER_arc", "add", "zz#1", {"lede": "another project's item"}, owner="zz")
        board.record(self.log, self.store, "c1", ARC, "done", "zz#1", {}, owner="c1")         # the old write, already in the log
        before = len(self.log.since(0))
        for op, fields in (("done", {}), ("claim", {}), ("defer", {"home": "h", "trigger": "t"})):
            r = self.call({"op": op, "key": "zz#1", **fields})
            with self.subTest(op=op):
                self.assertTrue(r["isError"])
                self.assertIn("unknown board key 'zz#1'", r["content"][0]["text"])
        self.assertEqual(len(self.log.since(0)), before, "a refused write adds no event")

    def test_an_authoritative_import_moves_the_item_and_the_guard_follows_the_fold(self):
        """revw 856962: the item's arc is the fold's. First added in A, then an authoritative import declares it B: A's chair is
        refused and B's may act."""
        board.record(self.log, self.store, "zz", "OTHER_arc", "add", "zz#1", {"lede": "moves arcs"}, owner="zz")
        with self.assertRaisesRegex(mcp.ToolError, "unknown board key 'zz#1'"):
            self.call_arc("done", "zz#1", "B_arc")
        board.record(self.log, self.store, "zz", ARC, "add", "zz#1", {"lede": "moves arcs"}, owner="zz", source_file="zz.json")
        self.assertEqual(self.items()["zz#1"]["project"], ARC, "the import moved the folded item to this arc")
        with self.assertRaisesRegex(mcp.ToolError, "unknown board key 'zz#1'"):
            self.call_arc("done", "zz#1", "OTHER_arc")              # the arc it left is refused now
        self.assertEqual(self.call({"op": "done", "key": "zz#1"})["structuredContent"]["key"], "zz#1")      # and this arc may act

    def call_arc(self, op, key, arc):
        return mcp.board_write(self.log, self.store, "c9", arc, {"op": op, "key": key})

    def test_two_adds_in_flight_from_one_chair_never_share_a_key(self):
        """P37-3 F5: the key was counted, then appended, with nothing between, and the server threads requests. The pause lands
        after a thread has chosen its key and before it records, so the interleaving is forced, not hoped for. The control swaps
        the lock for nothing and the same run must collide: it proves the pin sees the defect."""
        import contextlib, threading
        from unittest import mock
        real = board.next_key

        def run(lock, who):
            keys, chosen, both = [], threading.Event(), threading.Event()

            def slow(store, who):
                key = real(store, who)
                (both if chosen.is_set() else chosen).set()      # the first thread to choose, then the second
                both.wait(0.4)                                   # under the real lock the second never gets here in time
                return key
            def add():
                keys.append(mcp.board_write(self.log, self.store, who, ARC, {"op": "add", "lede": "x"})["key"])
            with mock.patch.object(board, "next_key", slow), mock.patch.object(mcp, "_BOARD_ADD", lock):
                threads = [threading.Thread(target=add) for _ in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(5)
            return sorted(keys)

        self.assertEqual(run(contextlib.nullcontext(), "c1"), ["c1#1", "c1#1"], "without the lock the forced race collides")
        self.assertEqual(run(threading.Lock(), "c2"), ["c2#1", "c2#2"])      # another chair, so its numbering starts at 1 too
        self.assertEqual(sorted(k for k in self.items() if k.startswith("c2#")), ["c2#1", "c2#2"], "both items persist")

    def test_claim_and_verify(self):
        key = self.call({"op": "add", "lede": "x"})["structuredContent"]["key"]
        self.chairs.mint("c2")
        self.call({"op": "claim", "key": key}, chair="c2")
        self.call({"op": "verify", "key": key}, chair="c1")
        it = self.items()[key]
        self.assertEqual((it["owner"], it["provenance"]), ("c2", "verified by c1"))


class OneBoardPerArc(Base):
    def test_an_owner_on_two_arcs_gets_two_boards_each_with_its_own_arc(self):
        """oc room:5445: an owner whose oldest item came from another arc's relay board had ALL its items labelled with
        that arc, and the page's per-arc filter hid them. Today's oc on HARNESS_tsar under a 9-23 Spare_Arc import."""
        (self.boards / "hid-oc.json").write_text(json.dumps(
            {"harness_id": "hid-oc", "instance": "oc", "arc": "Spare_Arc",
             "items": [{"id": 1, "section": "built", "lede": "old spare work"}]}), encoding="utf-8")
        board.import_files(self.store, self.log, self.boards)                   # first: the oldest oc item is Spare_Arc's
        self.chairs.mint("oc")
        keys = [self.call({"op": "add", "lede": f"today {n}"}, chair="oc")["structuredContent"]["key"] for n in (1, 2)]
        by_arc = {(b["instance"], b["arc"]): [it["key"] for it in b["items"]] for b in self.board()["boards"]}
        self.assertEqual(by_arc, {("oc", "Spare_Arc"): ["hid-oc#1"], ("oc", ARC): keys})
        shown = [b for b in self.board()["boards"] if b["arc"] == ARC]           # the page's filter (board.js:19)
        self.assertEqual([it["key"] for b in shown for it in b["items"]], keys)


class TheRelayFiles(Base):
    def test_a_seats_file_is_imported_once_per_change(self):
        self.seat_file([{"id": 1, "section": "tobuild", "lede": "a"}, {"id": 2, "section": "built", "lede": "b"}])
        made, problems = board.import_files(self.store, self.log, self.boards)
        self.assertEqual([(e["meta"]["op"], e["meta"]["key"]) for e in made], [("add", "hid-cc9#1"), ("done", "hid-cc9#2")])
        self.assertEqual((problems, board.import_files(self.store, self.log, self.boards)[0]), ([], []))
        self.seat_file([{"id": 1, "section": "built", "lede": "a"}, {"id": 2, "section": "built", "lede": "b"}])
        made, _ = board.import_files(self.store, self.log, self.boards)
        self.assertEqual([(e["meta"]["op"], e["meta"]["key"]) for e in made], [("done", "hid-cc9#1")])
        b = self.board()["boards"][0]
        self.assertEqual((b["instance"], b["counts"]["built"], b["items"][0]["source"]), ("cc9", 2, "relay"))

    def test_a_seats_deferral_without_a_trigger_is_mirrored_and_flagged_not_hidden(self):
        """65 of 389 items on the box on 9-23: refusing them would take them off the owner's board."""
        self.seat_file([{"id": 1, "section": "deferred", "lede": "old", "home": None, "trigger": None}])
        made, problems = board.import_files(self.store, self.log, self.boards)
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0]["meta"]["no_home_or_trigger"])
        self.assertEqual(problems, [])
        self.assertEqual(self.items()["hid-cc9#1"]["section"], "deferred")
        board.import_files(self.store, self.log, self.boards)                    # a later pass imports nothing...
        self.assertEqual(self.board()["error"], "1 item(s) deferred or skipped without a home and a trigger")  # ...and still says it

    def restart(self):
        """A fresh store replayed from the same log: what the daemon folds after a restart."""
        self.store = Store()
        for e in self.log.since(0):
            self.store.upsert_event(e)

    def test_an_imported_item_keeps_its_declared_owner_after_restart(self):
        """oc#26 (phases.json P6): a file made before its seat declared (instance and arc null) held 82 of cxu's items
        under the id "01a0d3db". The declaration by harness_id names the owner and arc; a file already imported under
        the id is re-owned by ONE corrective event, and the owner survives a restart."""
        (self.boards / "hid-cx9.json").write_text(json.dumps(
            {"harness_id": "hid-cx9", "instance": None, "arc": None,
             "items": [{"id": 1, "section": "built", "lede": "done work",
                        "moved_utc": "2026-01-01T00:00:00Z"}]}), encoding="utf-8")
        board.import_files(self.store, self.log, self.boards)                   # no declaration yet: the id
        self.assertEqual(self.items()["hid-cx9#1"]["owner"], "hid-cx9"[:8])
        decls = {"hid-cx9": {"instance": "cxu", "arc": ARC}}
        made, _ = board.import_files(self.store, self.log, self.boards, decls=decls)
        self.assertEqual([(e["meta"]["op"], e["meta"]["owner"]) for e in made], [("done", "cxu")])
        self.assertEqual(board.import_files(self.store, self.log, self.boards, decls=decls)[0], [])   # once
        self.restart()
        it = self.items()["hid-cx9#1"]
        self.assertEqual((it["owner"], it["project"], it["section"]), ("cxu", ARC, "built"))

    def test_the_newest_change_to_a_key_wins_after_re_import(self):
        """oc#26: a room chair's `done` after the relay's `add` stands against the unchanged, older file, on every
        re-import and after a restart; a relay move stamped after it wins."""
        self.seat_file([{"id": 1, "section": "tobuild", "lede": "a", "moved_utc": "2026-01-01T00:00:00Z"}])
        board.import_files(self.store, self.log, self.boards)
        board.record(self.log, self.store, "c1", ARC, "done", "hid-cc9#1", {})
        self.assertEqual(board.import_files(self.store, self.log, self.boards)[0], [])
        self.restart()
        self.assertEqual(board.import_files(self.store, self.log, self.boards)[0], [])
        self.assertEqual(self.items()["hid-cc9#1"]["section"], "built")
        self.seat_file([{"id": 1, "section": "deferred", "lede": "a", "home": "cc9", "trigger": "t",
                         "moved_utc": "2099-01-01T00:00:00Z"}])
        board.import_files(self.store, self.log, self.boards)
        self.assertEqual(self.items()["hid-cc9#1"]["section"], "deferred")

    def test_another_chairs_done_takes_a_relay_item(self):
        self.seat_file([{"id": 1, "section": "tobuild", "lede": "a", "moved_utc": "2026-01-01T00:00:00Z"}])
        board.import_files(self.store, self.log, self.boards)
        board.record(self.log, self.store, "oc", ARC, "done", "hid-cc9#1", {})
        key = self.call({"op": "add", "lede": "room item"})["structuredContent"]["key"]
        board.record(self.log, self.store, "oc", ARC, "done", key, {})
        items = self.items()
        self.assertEqual((items["hid-cc9#1"]["owner"], items[key]["owner"]), ("oc", "c1"))

    def test_a_room_chairs_move_through_the_tool_takes_the_relay_item(self):
        self.seat_file([{"id": 1, "section": "tobuild", "lede": "a", "moved_utc": "2026-01-01T00:00:00Z"}])
        board.import_files(self.store, self.log, self.boards)
        mine = self.call({"op": "add", "lede": "room item"})["structuredContent"]["key"]
        self.chairs.mint("c2")
        for op, extra in (("done", {}), ("defer", {"home": "h", "trigger": "t"}), ("skip", {"home": "h", "trigger": "t"}),
                          ("verify", {})):
            for key in ("hid-cc9#1", mine):
                self.call({"op": op, "key": key, **extra}, chair="c2")
            with self.subTest(op=op):
                items = self.items()
                self.assertEqual((items["hid-cc9#1"]["owner"], items[mine]["owner"]), ("c2", "c1"))
        self.assertEqual(board.import_files(self.store, self.log, self.boards)[0], [], "no import wins the owner back")
        self.restart()
        self.assertEqual(self.items()["hid-cc9#1"]["owner"], "c2")

    def test_a_file_that_is_not_a_board_is_named(self):
        (self.boards / "junk.json").write_text("{", encoding="utf-8")
        (self.boards / "list.json").write_text("[]", encoding="utf-8")
        _, problems = board.import_files(self.store, self.log, self.boards)
        self.assertEqual(len(problems), 2, problems)
        self.assertEqual(board.import_files(self.store, self.log, self.boards / "missing")[1][0][:22], "boards dir not found: ")


class OutsideTempPath(Base):
    """P23-269 S3a: an outside temp path an item owns keeps its close refused until the room finds the path absent. Every
    close reads the STORED row, a blocker is the verified OC's alone, and the relay importer meets the same check."""

    def setUp(self):
        super().setUp()
        outside_topology(self)
        cfg = roomconfig.RoomConfig(chairs={"oc": roomconfig.Chair("claude", roles=("OC",), arc=ARC)})
        patch = mock.patch.object(roomconfig, "current", return_value=cfg)
        patch.start()
        self.addCleanup(patch.stop)
        for chair in ("c2", "oc"):
            self.chairs.mint(chair)
        self.dir = pathlib.Path(self._tmp.name) / "outside"
        self.dir.mkdir()
        (self.dir / "left.txt").write_text("x", encoding="utf-8")
        self.path = str(self.dir)

    def ok(self, args, chair="c1"):
        r = self.call(args, chair=chair)
        self.assertFalse(r.get("isError"), r)
        return r["structuredContent"]

    def refused(self, args, word, chair="c1"):
        before = len(self.log.since(0))
        r = self.call(args, chair=chair)
        self.assertTrue(r["isError"], r)
        self.assertIn(word, r["content"][0]["text"])
        self.assertEqual(len(self.log.since(0)), before, "a refusal records nothing")

    def add(self, **fields):
        return self.ok({"op": "add", "lede": "build with outside work", "temp_path": self.path, **fields})["key"]

    def test_a_close_is_refused_while_the_path_exists_and_passes_with_a_receipt_once_it_is_gone(self):
        key, other = self.add(), self.add()
        for op, extra in (("done", {}), ("skip", {"home": "h", "trigger": "t"})):
            self.refused({"op": op, "key": key, **extra}, "still exists")
        self.assertEqual(self.items()[key]["section"], "tobuild")
        shutil.rmtree(self.dir)
        got = self.ok({"op": "done", "key": key})
        receipt = {"path": self.path, "absent": True, "basis": "path absent at close"}
        self.assertEqual(got["temp_receipt"], receipt)
        close = [e for e in self.log.since(0) if (e["meta"] or {}).get("op") == "done"][-1]
        self.assertEqual(close["meta"]["temp_receipt"], receipt, "the room stamps it; the request never carried one")
        self.assertEqual(self.ok({"op": "skip", "key": other, "home": "h", "trigger": "t"})["temp_receipt"], receipt)

    def test_a_close_that_cannot_verify_is_no_receipt(self):
        key = self.add()
        shutil.rmtree(self.dir)

        class Denied:                      # board's own `os`, so the fence's realpath above it is untouched
            @staticmethod
            def lstat(p):
                raise PermissionError(13, "denied")

            def __getattr__(self, name):
                return getattr(os, name)
        with mock.patch.object(board, "os", Denied()):
            self.refused({"op": "done", "key": key}, "cannot be verified absent")

    def test_the_close_reads_the_stored_row_not_the_request(self):
        key = self.add()
        self.refused({"op": "done", "key": key, "temp_path": str(self.dir / "elsewhere")}, "register them before the close")
        self.refused({"op": "done", "key": key, "temp_blocker": "later"}, "register them before the close")
        plain = self.ok({"op": "add", "lede": "no outside work"})["key"]
        self.assertNotIn("temp_receipt", self.ok({"op": "done", "key": plain}), "an item with no path closes as before")

    def test_one_path_per_item_set_once_by_the_owner_of_an_open_item(self):
        key = self.ok({"op": "add", "lede": "x"})["key"]
        self.refused({"op": "verify", "key": key, "temp_path": self.path}, "set once, by the owner", chair="c2")
        self.ok({"op": "verify", "key": key, "temp_path": self.path})
        self.ok({"op": "verify", "key": key, "temp_path": self.path})              # the same path again: nothing changes
        self.refused({"op": "verify", "key": key, "temp_path": str(self.dir / "two")}, "one outside path per item")
        closed = self.ok({"op": "add", "lede": "closed"})["key"]
        self.ok({"op": "done", "key": closed})
        self.refused({"op": "verify", "key": closed, "temp_path": self.path}, "set once, by the owner")
        self.assertIsNone(self.items()[closed].get("temp_path"), "a claim or verify never attaches a path to a closed row")

    def test_only_the_verified_oc_records_a_blocker_and_it_never_forges_a_receipt(self):
        key = self.add()
        self.refused({"op": "verify", "key": key, "temp_blocker": "held"}, "temp_blocker is the OC's")
        bare = self.ok({"op": "add", "lede": "no path"})["key"]
        self.refused({"op": "verify", "key": bare, "temp_blocker": "held"}, "needs the item's temp_path first", chair="oc")
        self.ok({"op": "verify", "key": key, "temp_blocker": "the owner keeps this build output"}, chair="oc")
        self.refused({"op": "done", "key": key}, "still exists")                    # outstanding, never done
        self.ok({"op": "defer", "key": key, "home": "oc", "trigger": "the owner lets it go"})
        line = [l for l in self.ok({"op": "show"})["deferred"] if key in l][0]
        self.assertIn(f"temp {self.path} OC-HELD: the owner keeps this build output", line)
        shutil.rmtree(self.dir)
        self.assertEqual(self.ok({"op": "done", "key": key})["temp_receipt"]["absent"], True,
                         "once the same path is gone the room's receipt closes it, blocker or not")

    def test_the_show_line_says_open_until_the_item_is_built(self):
        key = self.add()
        self.assertIn(f"temp {self.path} OPEN", [l for l in self.ok({"op": "show"})["tobuild"] if key in l][0])
        shutil.rmtree(self.dir)
        self.ok({"op": "done", "key": key})
        self.assertNotIn(" OPEN", json.dumps(self.ok({"op": "show", "last": 5})))

    def test_a_path_that_is_not_a_literal_local_drive_path_is_refused(self):
        for bad in ("relative\\dir", "\\\\host\\share\\x", "\\\\?\\C:\\x", "C:\\a\\..\\b", "C:\\a:stream", "C:\\" + "x" * 300, "C:\\w*ld"):
            with self.subTest(path=bad):
                self.refused({"op": "add", "lede": "x", "temp_path": bad}, "literal local drive path")

    def test_the_resolver_fence_judges_the_path_before_registration_and_before_every_probe(self):
        secret = self.dir / "secret"
        secret.mkdir()
        with mock.patch.object(resolve, "secret_roots", return_value=(resolve.real(str(secret)),)):
            self.refused({"op": "add", "lede": "x", "temp_path": str(secret / "out")}, "protected root")
            self.refused({"op": "add", "lede": "x", "temp_path": str(secret)}, "protected root")
        key = self.add()
        shutil.rmtree(self.dir)
        with mock.patch.object(resolve, "Roots", side_effect=RuntimeError("registry unreadable")):
            self.refused({"op": "done", "key": key}, "the path fence could not judge it")
            self.refused({"op": "add", "lede": "x", "temp_path": self.path}, "the path fence could not judge it")
        self.assertIn("temp_receipt", self.ok({"op": "done", "key": key}), "the fence runs clean: now the receipt")

    def test_a_junction_into_a_protected_root_is_refused(self):
        secret, link = self.dir / "secret", self.dir / "link"
        secret.mkdir()
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(secret)], capture_output=True)
        if made.returncode:
            self.skipTest("a junction could not be made here")
        with mock.patch.object(resolve, "secret_roots", return_value=(resolve.real(str(secret)),)):
            self.refused({"op": "add", "lede": "x", "temp_path": str(link / "out")}, "protected root")

    def test_a_guest_cannot_set_the_fields_and_the_room_tool_names_them(self):
        guest = guest_room.GuestRoom(self.room, None)          # the guest's schema is FIELDS only: mcp._only refuses before any guest lookup
        for field in board.TEMP_FIELDS:
            with self.assertRaises(mcp.ToolError) as r:
                guest.call("g1", "board", {"op": "add", "lede": "x", field: self.path})
            self.assertIn(field, str(r.exception))
        self.assertTrue(set(board.TEMP_FIELDS) <= set(mcp.Room.TOOLS["board"]["properties"]))

    def import_after(self, *steps):
        self.seat_file([{"id": 1, "section": "tobuild", "lede": "relay work", "moved_utc": "2026-01-01T00:00:00Z"}])
        board.import_files(self.store, self.log, self.boards)
        key = "hid-cc9#1"
        board.record(self.log, self.store, "cc9", ARC, "verify", key, {"temp_path": self.path}, owner="cc9")
        for step in steps:
            step(key)
        return key

    def relay_close(self):
        self.seat_file([{"id": 1, "section": "built", "lede": "relay work", "moved_utc": "2099-01-01T00:00:00Z"}])
        return board.import_files(self.store, self.log, self.boards)

    def test_a_relay_close_of_a_registered_row_meets_the_same_check_after_events_that_omit_the_path_and_a_restart(self):
        key = self.import_after(lambda k: self.ok({"op": "claim", "key": k}),
                                lambda k: self.ok({"op": "defer", "key": k, "home": "h", "trigger": "t"}))
        TheRelayFiles.restart(self)                                              # replay: the path comes from the log, not memory
        made, problems = self.relay_close()
        self.assertEqual(made, [])
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("still exists", problems[0])
        self.assertEqual(self.items()[key]["section"], "deferred", "the row did not close")
        shutil.rmtree(self.dir)
        made, problems = self.relay_close()
        self.assertEqual((problems, [e["meta"]["op"] for e in made]), ([], ["done"]))
        self.assertEqual(made[0]["meta"]["temp_receipt"]["basis"], "path absent at close")
        self.assertEqual(self.items()[key]["section"], "built")

    def test_a_relay_file_cannot_set_the_fields_and_a_relay_row_without_a_path_closes_as_before(self):
        self.seat_file([{"id": 1, "section": "tobuild", "lede": "relay work", "temp_path": self.path, "temp_blocker": "x"}])
        board.import_files(self.store, self.log, self.boards)
        it = self.items()["hid-cc9#1"]
        self.assertEqual((it.get("temp_path"), it.get("temp_blocker")), (None, None))
        made, problems = self.relay_close()
        self.assertEqual((problems, [e["meta"]["op"] for e in made]), ([], ["done"]))
        self.assertNotIn("temp_receipt", made[0]["meta"])


if __name__ == "__main__":
    unittest.main()
