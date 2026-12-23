"""The room MCP server: the tool surface directly, then the HTTP route with its per-chair gate."""
import json
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from unittest.mock import patch

from room import db, mcp, usage
from room import store as store_module
from room.server import make_server
from room.store import Store


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, "T_arc")

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def call(self, name, args, chair="c1"):
        r = mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": name, "arguments": args}})
        return r["result"]


class QualifiedAddresses(Base):
    def setUp(self):
        super().setUp()
        from room import config, roomconfig
        self.tag = config.ROOM_TAG
        cfg = roomconfig.RoomConfig(chairs={name: roomconfig.Chair("codex", roles=(role,), arc="T_arc")
                                           for name, role in (("c1", "ENG"), ("eng_cx2", "ENG"), ("oc", "OC"))})
        old = roomconfig.freeze(cfg)
        self.addCleanup(roomconfig.freeze, old)
        self.room.chairs = self.chairs
        for name in cfg.chairs:
            self.chairs.mint(name)
        hidden = patch.object(mcp.hidden_seats, "load", return_value=set())
        hidden.start()
        self.addCleanup(hidden.stop)

    def test_original_spelling_command_replay_and_direct_ask_authority(self):
        from room import bridge
        to = "ENG_cx2@" + self.tag
        args = {"to": [to, "eng_cx2@" + self.tag], "body": "hello", "command_id": "qualified"}
        first = self.call("say", args)["structuredContent"]
        replay = self.call("say", args)["structuredContent"]
        self.assertEqual((first["id"], replay["id"], replay["replayed"]), (first["id"], first["id"], True))
        ev = self.store.events[first["id"]]
        self.assertEqual(ev["to"], args["to"])
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "eng_cx2", bridge.NO_CUTOFF)], [first["id"]])
        ask = self.call("ask", {"to": to, "items": ["D1: decide"]})["structuredContent"]
        self.assertTrue(self.call("answer", {"ref": ask["id"], "disposition": "answered"})["isError"])
        self.assertFalse(self.call("answer", {"ref": ask["id"], "disposition": "answered"}, chair="eng_cx2")["isError"])

    def test_refused_destinations_never_reach_relay_or_log(self):
        for to in ("eng_cx2@foreign", "unknown@" + self.tag, "@ENG@" + self.tag,
                   "room@" + self.tag, "jake@" + self.tag, "all@" + self.tag, "phone@" + self.tag,
                   "huddle@" + self.tag, "eng_cx2.prev@" + self.tag):
            with self.subTest(to=to), patch.object(mcp.bridge, "relay_out") as relay:
                for tool, args in (("say", {"body": "x"}), ("ask", {"items": ["D1: x"]})):
                    self.assertTrue(self.call(tool, dict(args, to=to))["isError"])
                relay.assert_not_called()
        self.assertEqual(self.log.since(0), [])

    def test_local_destination_checks_precede_every_relay_plan_early_return(self):
        from room import config
        to = ["eng_cx2@" + self.tag]
        for enabled in (False, True):
            for root in (None, str(pathlib.Path(self._tmp.name) / "relay")):
                for removed, relay_seated in ((True, False), (False, True)):
                    with self.subTest(enabled=enabled, root=root, removed=removed, relay=relay_seated), \
                            patch.object(config, "BRIDGE_ENABLED", enabled), \
                            patch.object(mcp.hidden_seats, "load", return_value={"eng_cx2"} if removed else set()), \
                            patch.object(mcp.bridge, "relay_out") as relay:
                        self.room.relay_root = root
                        self.room.occupancy = types.SimpleNamespace(relay_seated=lambda chair: relay_seated,
                                                                    say_allowed=lambda *args: True)
                        self.assertTrue(self.call("say", {"to": to, "body": "x"})["isError"])
                        with self.assertRaises(mcp.ToolError):
                            self.room._relay_plan("c1", to, "say")
                        relay.assert_not_called()
        self.assertEqual(self.log.since(0), [])

    def test_qualified_huddle_is_reserved_even_when_a_chair_has_that_id(self):
        from room import roomconfig
        cfg = roomconfig.current()
        with patch.object(roomconfig, "current", return_value=roomconfig.RoomConfig(
                chairs={**cfg.chairs, "huddle": roomconfig.Chair("codex", roles=("ENG",), arc="T_arc")})), \
                patch.object(mcp.bridge, "relay_out") as relay:
            for tool, args in (("say", {"body": "x"}), ("ask", {"items": ["D1: x"]})):
                result = self.call(tool, dict(args, to="huddle@" + self.tag))
                self.assertTrue(result["isError"], result)
                self.assertIn("only a local chair or live guest", result["content"][0]["text"])
            relay.assert_not_called()
        self.assertEqual(self.log.since(0), [])

    def test_qualified_mail_invalidates_primed_wake_and_is_delivered_once(self):
        from room import bridge, batches
        calls = []
        waker = bridge.Waker(lambda chair, line: calls.append((chair, line)), clock=lambda: 10**12)
        self.assertIsNone(waker.pass_(self.store, self.log, "eng_cx2", "T_arc", True, bridge.NO_CUTOFF))
        sent = self.call("say", {"to": "ENG_cx2@" + self.tag, "body": "wake me"})["structuredContent"]
        waker.pass_(self.store, self.log, "eng_cx2", "T_arc", True, bridge.NO_CUTOFF)
        self.assertEqual(len(calls), 1)
        batch = batches.make(self.store, self.log, "eng_cx2", "T_arc", bridge.NO_CUTOFF, None, None, "nudge")
        self.assertIn(sent["id"], batch["ids"])
        bridge.deliver(self.store, self.log, "eng_cx2", "T_arc", [sent["id"]], "inbox")
        self.assertEqual(bridge.unread(self.store, "eng_cx2", bridge.NO_CUTOFF), [])
        waker.pass_(self.store, self.log, "eng_cx2", "T_arc", True, bridge.NO_CUTOFF)
        self.assertEqual(len(calls), 1)

    def test_native_order_watch_uses_the_same_qualified_direct_alias(self):
        from room import bridge, native_watch
        event = db.record(self.log, self.store, frm="c1", to=["ENG_cx2@" + self.tag], kind="order",
                          arc="T_arc", body="order")
        self.room.occupancy = types.SimpleNamespace(state=lambda chair: "busy")
        self.room.since_of = lambda chair: bridge.NO_CUTOFF
        now = bridge.epoch_of(event) + native_watch.ORDER_AGE_S + 1
        with patch.object(native_watch, "_busy_since", return_value=0):
            found = native_watch._stale_order(self.room, "eng_cx2", types.SimpleNamespace(generation=None), now, set())
        self.assertEqual(found[0]["id"], event["id"])
        bridge.deliver(self.store, self.log, "eng_cx2", "T_arc", [event["id"]], "inbox")
        with patch.object(native_watch, "_busy_since", return_value=0):
            self.assertIsNone(native_watch._stale_order(self.room, "eng_cx2", types.SimpleNamespace(generation=None), now, set()))


class Tools(Base):
    def setUp(self):
        super().setUp()
        for chair in ("oc", "c1"):          # P49-40: the release bridge is off, so mail goes only to chairs the room has
            self.chairs.mint(chair)
        self.room.chairs = self.chairs

    def test_trash_takes_only_the_source_and_the_callers_bound_roots_and_fails_closed(self):
        moved = {"source": "c:/p/a.txt", "destination": "c:/p/trash/a.txt.0"}
        with patch.object(mcp.trash, "move", return_value=moved) as move:                 # P45-1: no Delete tick, no move
            out = self.call("trash", {"source": "C:/p/a.txt"})
        self.assertIn("needs the Delete permission", json.dumps(out))
        move.assert_not_called()
        with patch.object(mcp.worktrees, "roots_of", return_value=[]), patch.object(mcp.role_table, "may_delete", return_value=True), \
                patch.object(mcp.trash, "move", return_value=moved) as move:             # a Delete holder lifts main's canon/ and room/
            out = self.call("trash", {"source": "C:/p/a.txt"})
        move.assert_called_once_with("C:/p/a.txt", bound=[], lifted=True)
        self.assertFalse(out.get("isError"), out)

    def test_trash_sends_a_temp_source_to_move_temp_with_the_rooms_held_sessions_and_only_to_a_ticked_seat(self):
        moved = {"source": "c:/t/val-0123abcd", "destination": "c:/p/trash/val-0123abcd.0", "files": 1, "bytes": 1}
        self.room.occupancy = types.SimpleNamespace(live_thread_ids=lambda: {"s1"})
        with patch.object(mcp.trash, "is_temp_source", return_value=True), patch.object(mcp.trash, "move") as move, \
                patch.object(mcp.trash, "move_temp", return_value=moved) as temp:
            self.assertIn("needs the Delete permission", json.dumps(self.call("trash", {"source": "C:/t/val-0123abcd"})))
            temp.assert_not_called()                                           # no Delete tick, no move of either kind
            with patch.object(mcp.role_table, "may_delete", return_value=True):
                out = self.call("trash", {"source": "C:/t/val-0123abcd"})
                self.room.occupancy = types.SimpleNamespace(live_thread_ids=lambda: 1 / 0)
                self.call("trash", {"source": "C:/t/val-0123abcd"})            # unreadable liveness reaches move_temp as None
        self.assertEqual([c.args for c in temp.call_args_list], [("C:/t/val-0123abcd",)] * 2)
        self.assertEqual([c.kwargs for c in temp.call_args_list], [{"held": {"s1"}}, {"held": None}])
        move.assert_not_called()
        self.assertFalse(out.get("isError"), out)

    def test_trash_delete_ops_split_the_desk_from_a_ticked_seat_and_refuse_the_unticked(self):
        cfg = types.SimpleNamespace(permissions_of=lambda chair: ("delete",), holders=lambda role, arc=None: ["dsk"],
                               arc_of=lambda chair: None)
        filed = {"id": "a" * 12, "ask": "room:1", "entries": 1, "bytes": 1, "refused": [], "phone": "sent"}
        self.room.deletes = types.SimpleNamespace(file=lambda chair, names: dict(filed, chair=chair, names=names))
        with patch.object(mcp.roomconfig, "current", return_value=cfg):
            out = self.call("trash", {"op": "request", "names": ["a"]})            # c1 is a ticked non-Desk seat: asks the Desk
            self.assertFalse(out.get("isError"), out)
            self.assertIn("dsk", json.dumps(out))
            for refused in ({"op": "empty", "names": "all"}, {"op": "request"}, {"op": "x", "names": "all"},
                            {"op": "request", "names": "all", "source": "C:/p/a"}):
                self.assertTrue(self.call("trash", refused)["isError"], refused)
        cfg.holders = lambda role, arc=None: ["c1"]                                # now c1 is the Desk
        with patch.object(mcp.roomconfig, "current", return_value=cfg):
            self.assertIn("a" * 12, json.dumps(self.call("trash", {"op": "empty", "names": "all"})))
            self.assertTrue(self.call("trash", {"op": "request", "names": "all"})["isError"])
        cfg.permissions_of = lambda chair: ()
        with patch.object(mcp.roomconfig, "current", return_value=cfg):
            for op in ("request", "empty"):
                self.assertIn("Delete permission", json.dumps(self.call("trash", {"op": op, "names": "all"})))

    def test_trash_rule_ops_the_desk_files_a_ticked_seat_revokes_and_the_rest_are_refused(self):
        cfg = types.SimpleNamespace(permissions_of=lambda chair: ("delete",), holders=lambda role, arc=None: ["c1"], arc_of=lambda chair: None)
        calls = []
        self.room.rules = types.SimpleNamespace(file=lambda chair, *rest: calls.append(("file", chair, rest)) or {"id": "x" * 12},
                                                revoke=lambda rule_id, chair: calls.append(("revoke", rule_id, chair)))
        rule = {"op": "rule", "folder": "logs", "days": 30, "glob": "*.log", "every_h": 24, "cap_files": 10, "cap_bytes": 1000}
        with patch.object(mcp.roomconfig, "current", return_value=cfg):
            self.assertIn("x" * 12, json.dumps(self.call("trash", rule)))             # c1 is the Desk
            self.assertEqual(calls[0], ("file", "c1", ("logs", 30, "*.log", 24, 10, 1000)))
            self.assertFalse(self.call("trash", {"op": "revoke", "id": "a" * 12}).get("isError"))
            self.assertEqual(calls[1], ("revoke", "a" * 12, "c1"))
            for refused in ({**rule, "extra": 1}, {"op": "rule"}, {"op": "revoke"}, {"op": "revoke", "id": "a", "folder": "x"}):
                self.assertTrue(self.call("trash", refused)["isError"], refused)
            cfg.holders = lambda role, arc=None: ["dsk"]                              # c1 is not the Desk: it cannot file a rule
            self.assertIn("only the Desk", json.dumps(self.call("trash", rule)))
            self.assertFalse(self.call("trash", {"op": "revoke", "id": "a" * 12}).get("isError"))   # but may revoke
        cfg.permissions_of = lambda chair: ()
        with patch.object(mcp.roomconfig, "current", return_value=cfg):
            for body in (rule, {"op": "revoke", "id": "a" * 12}):
                self.assertIn("Delete permission", json.dumps(self.call("trash", body)))

    def test_trash_prune_is_a_dry_run_for_any_chair_and_execute_needs_the_delete_permission(self):
        report = {"dry_run": True, "days": 30, "cutoff": 1.0, "candidates": {"files": 2, "bytes": 9}, "deleted": {"files": 0, "bytes": 0},
                  "kept_in_window": 0, "skipped": [], "errors": []}
        with patch.object(mcp.trash, "prune", return_value=report) as prune:
            out = self.call("trash", {"prune": True})
            self.assertFalse(out.get("isError"), out)
            prune.assert_called_once_with(execute=False)
            prune.reset_mock()
            for refused in ({"prune": True, "execute": True}, {"prune": True, "source": "C:/p/a.txt"}, {"execute": True},
                            {"prune": True, "execute": "yes"}, {"prune": False}):
                self.assertTrue(self.call("trash", refused)["isError"], refused)
            prune.assert_not_called()
            with patch.object(mcp.role_table, "may_delete", return_value=True):          # P45: not even a Delete holder executes
                out = self.call("trash", {"prune": True, "execute": True})
            self.assertIn("does not take ['execute']", json.dumps(out))          # out of the schema: refused by name before any handler
            with patch.object(mcp.role_table, "may_delete", return_value=True), self.assertRaises(mcp.ToolError) as caught:
                self.room._trash_prune("c1", {"prune": True, "execute": True})            # and the handler refuses it too
            self.assertIn("no seat deletes for good", str(caught.exception))
            prune.assert_not_called()
        with patch.object(mcp.trash, "prune", side_effect=mcp.trash.TrashError("trash/ is not a directory")):
            out = self.call("trash", {"prune": True})
        self.assertIn("not a directory", json.dumps(out))

    def test_status_exposes_gate_snapshot_without_writing_to_the_store(self):
        snapshot = {"passes": 2, "last_ms": 12.5,
                    "chairs": {"c1": {"skip": 3, "work": 1, "fail": 0, "changed": {"mail": 1}}}}
        self.room.occupancy = types.SimpleNamespace(bridge_gate_status=lambda: snapshot, ref=lambda chair, role="current": None)
        before = self.store.key_revision(("mail",), ("event", "spawn"))
        out = self.call("status", {})["structuredContent"]
        self.assertEqual(out["bridge_gate"], snapshot)
        self.assertEqual(self.store.key_revision(("mail",), ("event", "spawn")), before)

    def test_status_idle_is_opt_in_and_filters_cached_rows_to_visible_current_generations(self):
        import copy
        from unittest.mock import Mock
        cached = {"available": True, "rows": [
            {"chair": "c1", "generation": 2, "reason": "worktree"},
            {"chair": "hidden", "generation": 1, "reason": "approval"},
            {"chair": "gone", "generation": 1, "reason": "open_ask"},
            {"chair": "c1", "generation": 1, "reason": "old_generation"}]}
        self.store.set_roster([{"chair": "c1", "generation": 2},
                               {"chair": "hidden", "generation": 1, "hidden": True}])
        reader = Mock(side_effect=lambda: copy.deepcopy(cached))
        self.room.idle_reader = reader
        for args in ({}, {"idle": False}, {"idle": "yes"}):
            self.assertNotIn("idle", self.call("status", args)["structuredContent"])
        reader.assert_not_called()
        revision, head = self.store.seq, self.log.head()
        result = self.call("status", {"idle": True})
        self.assertFalse(result.get("isError"), result)
        snapshot = result["structuredContent"]["idle"]
        self.assertEqual(snapshot["rows"], [{"chair": "c1", "generation": 2, "reason": "worktree"}])
        reader.assert_called_once_with()
        snapshot["rows"][0]["reason"] = "changed by reader"
        self.assertEqual(cached["rows"][0]["reason"], "worktree")
        self.assertEqual((self.store.seq, self.log.head()), (revision, head))

    def test_status_idle_names_an_unwired_reader_as_unavailable(self):
        result = self.call("status", {"idle": True})
        self.assertFalse(result.get("isError"), result)
        self.assertFalse(result["structuredContent"]["idle"]["available"])
        self.assertEqual(result["structuredContent"]["idle"]["rows"], [])

    def test_status_measures_the_log_only_when_asked_and_names_a_scan_already_running(self):
        """orch#163 step 1: db=true adds the read-only measurement; a plain status never scans."""
        mcp.dbmeasure._cache.clear()
        self.addCleanup(mcp.dbmeasure._cache.clear)
        self.log.append(frm="room", to="room", kind="system", body="x", meta={"event": "delivered"})
        with patch.object(mcp.dbmeasure, "read") as read:
            self.assertNotIn("db", self.call("status", {})["structuredContent"])
        read.assert_not_called()
        out = self.call("status", {"db": True})["structuredContent"]["db"]
        self.assertTrue(out["complete"], out)
        self.assertGreaterEqual(out["totals"]["rows"], 1)
        with patch.object(mcp.dbmeasure, "read", side_effect=mcp.dbmeasure.Busy("a db measurement is already running")):
            busy = self.call("status", {"db": True})["structuredContent"]["db"]
        self.assertEqual(busy["complete"], False)
        self.assertIn("already running", busy["error"])
        self.assertNotIn("db", self.call("status", {"db": "yes"})["structuredContent"], "only the boolean true asks")

    def test_status_gives_a_chair_only_its_own_context_reading(self):
        """orch#130 G5: the roster view omits `context`; the caller sees its own row's figures. The row is picked by chair,
        room origin, arc and its current occupant's session, so a same-named relay, other-arc or predecessor row that comes
        FIRST is never taken (REV 623593): a wrong count is worse than None."""
        arc, shown = self.room._arc("c1"), ("used", "window", "pct", "seam", "limit", "source", "read_at")
        mine = {"used": 168181, "window": 1000000, "pct": 16.8, "seam": 300000, "limit": 400000, "source": "statusline",
                "read_at": "2026-10-23T18:24:21Z", "basis": "components", "rollout": "C:\\secret\\path"}
        row = lambda ctx, **kw: dict({"chair": "c1", "origin": "room", "arc": arc, "session_id": "s-now", "context": ctx}, **kw)
        wrong = [row({"used": 1}, origin="relay"), row({"used": 2}, arc="OTHER_arc"), row({"used": 3}, session_id="s-old"),
                 {"chair": "c2", "origin": "room", "arc": arc, "session_id": "s-now", "context": {"used": 4}}]
        self.room.occupancy = types.SimpleNamespace(ref=lambda chair, role="current": types.SimpleNamespace(session_id="s-now"),
                                                    bridge_gate_status=lambda: None)
        self.store.set_roster(wrong + [row(mine)])
        out = self.call("status", {})["structuredContent"]
        self.assertEqual(out["context"], {k: mine[k] for k in shown})
        self.assertNotIn("context", out["roster"][0] if out["roster"] else {}, "the roster view still omits it")
        self.store.set_roster(wrong + [row({"error": "no session: nothing to read", "seam": 350000})])
        self.assertEqual(self.call("status", {})["structuredContent"]["context"],
                         {"seam": 350000, "error": "no session: nothing to read"})
        self.store.set_roster(wrong)
        self.assertIsNone(self.call("status", {})["structuredContent"]["context"], "only wrong rows: None, never another's")
        self.store.set_roster(wrong + [row(mine)])
        self.room.occupancy = types.SimpleNamespace(ref=lambda chair, role="current": None, bridge_gate_status=lambda: None)
        self.assertIsNone(self.call("status", {})["structuredContent"]["context"], "no known session: None")

    def test_status_carries_the_stores_event_counts_and_this_process_private_bytes(self):
        self.assertGreater(mcp.shim.private_bytes(), 1 << 20)                  # the real call, on this process
        with patch.object(mcp.shim, "private_bytes", return_value=123):
            out = self.call("status", {})["structuredContent"]
        self.assertEqual(out["memory"], dict(self.store.memory(), private_bytes=123))
        with patch.object(mcp.shim, "private_bytes", side_effect=mcp.shim.ShimError("K32GetProcessMemoryInfo failed")):
            out = self.call("status", {})["structuredContent"]
        self.assertEqual((out["memory"]["private_bytes"], out["memory"]["private_bytes_error"]),
                         (None, "K32GetProcessMemoryInfo failed"))

    def test_status_sizes_memory_only_when_asked(self):
        self.assertNotIn("mem", self.call("status", {})["structuredContent"])
        with patch.object(mcp.shim, "private_bytes", return_value=10 ** 9):
            out = self.call("status", {"mem": True})["structuredContent"]
        self.assertEqual(out["mem"]["hot_events"], len(self.store.events))
        self.assertEqual(out["mem"]["unattributed_bytes"], 10 ** 9 - out["mem"]["counted_bytes"])

    def test_status_names_live_threads_only_when_asked_and_only_name_native_id_and_daemon(self):
        self.assertNotIn("threads", self.call("status", {})["structuredContent"])
        self.assertNotIn("threads", self.call("status", {"threads": "yes"})["structuredContent"], "only the boolean true asks")
        out = self.call("status", {"threads": True})["structuredContent"]["threads"]
        me = [row for row in out["rows"] if row["native_id"] == threading.get_native_id()]
        self.assertEqual(out["count"], len(out["rows"]))
        self.assertEqual(len(me), 1)
        self.assertEqual(set(me[0]), {"name", "native_id", "daemon"})
        done = threading.Event()
        worker = threading.Thread(target=done.wait, name="x" * 200, daemon=True)
        worker.start()
        try:
            rows = self.call("status", {"threads": True})["structuredContent"]["threads"]["rows"]
        finally:
            done.set()
        named = [row for row in rows if row["native_id"] == worker.native_id]
        self.assertEqual(named, [{"name": "x" * 60, "native_id": worker.native_id, "daemon": True}], "a long name is cut to 60")

    def test_status_desk_tally_is_asked_for_narrow_copied_and_never_zeroed_on_a_failed_count(self):
        self.store.desk_fold.update(compared=3, oracle_compared=1)
        self.store.desk_fold["readers"]["jake"] = 2
        self.store.set_error("desk_fold", "differs")
        self.store.set_error("elsewhere", "not mine")
        with patch.object(self.log, "desk_counts", wraps=self.log.desk_counts) as counts:
            for ask in ({}, {"desk": "yes"}, {"desk": 1}):
                self.assertNotIn("desk", self.call("status", ask)["structuredContent"])
            counts.assert_not_called()                                    # no SQL unless the boolean true asks
            out = self.call("status", {"desk": True})["structuredContent"]
            counts.assert_called_once_with("T_arc")                       # the daemon arc, as /api/state counts
        desk = out["desk"]
        self.assertEqual(set(desk), {"now", "cursor", "desk_fold", "desk_shadow", "errors", "counts_arc", "counts_error"})
        self.assertEqual((desk["cursor"], desk["counts_arc"], desk["counts_error"]), (self.store.seq, "T_arc", None))
        self.assertEqual(desk["desk_fold"], self.store.desk_fold)
        self.assertEqual(desk["desk_shadow"], dict(self.store.desk_shadow, jake_asks=0, answer_refs=0))
        self.assertEqual(set(desk["errors"]), {"desk_fold"}, "only the two named error lines")
        got = mcp._desk(self.store, self.log, "T_arc")                    # the returned copies never alias the live tallies
        got["desk_fold"]["readers"]["x"], got["desk_shadow"]["jake_asks"] = 1, 99
        got["errors"]["desk_fold"]["detail"] = "changed"
        self.assertEqual(self.store.desk_fold["readers"], {"jake": 2})
        self.assertNotIn("jake_asks", self.store.desk_shadow)
        self.assertEqual(self.store.errors["desk_fold"]["detail"], "differs")
        with patch.object(self.log, "desk_counts", side_effect=RuntimeError("boom")):
            bad = self.call("status", {"desk": True})["structuredContent"]["desk"]
        self.assertEqual(bad["counts_error"], "counts: RuntimeError: boom")
        self.assertNotIn("jake_asks", bad["desk_shadow"], "a failed count is named, never zero")
        self.assertEqual(bad["errors"]["desk_shadow"]["detail"], "counts: RuntimeError: boom")

    def test_status_exposes_both_vendors_windows_and_source_age(self):
        self.store.set_usage({"reporters": [
            {"id": "claude", "label": "Claude", "source": "cc1's statusline", "read_at": "2026-09-28T17:58:30+00:00",
             "plan": None, "windows": [usage.window("seven_day", 10080, 90, "2026-09-30T00:00:00+00:00")]},
            {"id": "codex", "label": "Codex", "source": "cxe6's rollout", "read_at": "2026-09-28T17:59:30+00:00",
             "plan": "plus", "windows": [usage.window("w300", 300, 42, "2026-09-28T20:00:00+00:00")]},
        ], "absent": {}})
        now = datetime.fromisoformat("2026-09-28T18:00:00+00:00").timestamp()
        with patch.object(mcp.time, "time", return_value=now):
            out = self.call("status", {})["structuredContent"]["usage"]
        self.assertEqual([(r["id"], r["age_s"]) for r in out["reporters"]], [("claude", 90), ("codex", 30)])
        self.assertEqual([(w["used_pct"], w["resets_at"]) for r in out["reporters"] for w in r["windows"]],
                         [(90.0, "2026-09-30T00:00:00+00:00"), (42.0, "2026-09-28T20:00:00+00:00")])
        self.assertEqual(out["absent"], {})

    def test_status_keeps_the_polled_source_reasons(self):
        self.store.set_usage(usage.build_usage())
        out = self.call("status", {})["structuredContent"]["usage"]
        self.assertEqual(out["reporters"], [])
        self.assertEqual(out["absent"], self.store.usage["absent"])
        self.assertTrue(all(out["absent"].get(s.id) for s in usage.SOURCES))

    def test_initialize_and_list(self):
        r = mcp.handle(self.room, "c1", {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                         "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(r["result"]["serverInfo"]["name"], "room")
        tools = mcp.handle(self.room, "c1", {"jsonrpc": "2.0", "id": 2,
                                             "method": "tools/list"})["result"]["tools"]
        names = [t["name"] for t in tools]
        description = next(t["description"] for t in tools if t["name"] == "change")
        for wording in ("op record wakes nobody", "op land mails one advisory summary to the arc OC holders after the join",
                        "A repeat may repeat the advisory", "a notice failure leaves the landing committed"):
            self.assertIn(wording, description)
        self.assertEqual(sorted(names), ["anchor", "answer", "ask", "board", "change", "claims", "cmds", "codeboard", "directive", "fable", "frame_click", "frame_key",
                                         "frame_screenshot", "frame_type", "frame_windows", "guest", "handoff", "hours", "inbox", "ledger_add", "ledger_history", "ledger_item",
                                         "ledger_open", "ledger_phase", "ledger_query", "ledger_unhomed", "ledger_update", "list", "log", "memory", "memory_roots",
                                         "mode", "note", "phase", "progress", "push", "receipts", "remote", "resource_watch", "review", "room_brief", "room_git", "room_lifecycle", "room_overrule", "room_overrule_preview", "room_push", "room_read", "room_remote", "room_say", "room_seat", "room_state", "room_stop_oc", "rooms", "rows", "runner", "say", "screen",
                                         "seat", "second_read", "status", "steward_recover", "steward_start", "team", "title", "trash", "tsartools", "vendor", "walk", "worktree", "wrap"])
        #          wrap: W1's lease; board: row 3; title: oc room:5029; review: oc#72; seat: oc#50; handoff: oc#45;
        #          note: oc#96; screen: oc#97; worktree: oc#148; list: oc#177; change, rows: oc#188; fable: oc#186; memory: oc#190;
        #          walk: walk390 (orch 594502); cmds: P23-80; steward_recover, steward_start: orch#138; codeboard: P52-10
        self.assertTrue(all("." not in n for n in names))       # MCP names carry no dot

    def test_notification_gets_no_response(self):
        self.assertIsNone(mcp.handle(self.room, "c1", {"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_say_lands_in_the_log_and_the_stream(self):
        r = self.call("say", {"to": "oc", "body": "hello"})
        self.assertFalse(r["isError"])
        out = r["structuredContent"]
        self.assertEqual(out["id"], "room:1")
        self.assertFalse(out["relayed"])                         # honest until the bridge exists
        self.assertEqual(self.log.since(0)[0]["from"], "c1")
        self.assertIn("room:1", self.store.events)

    def commands_rows(self):
        return self.log._conn.execute("SELECT COUNT(*) FROM commands").fetchone()[0]

    def test_a_room_local_say_is_a_command_and_a_command_id_replays_it(self):
        a = self.call("say", {"to": "oc", "body": "hello", "command_id": "k1"})["structuredContent"]
        b = self.call("say", {"to": "oc", "body": "hello", "command_id": "k1"})["structuredContent"]
        self.assertEqual((a["id"], b["id"], b.get("replayed")), ("room:1", "room:1", True))
        self.assertEqual((self.commands_rows(), len(self.log.since(0))), (1, 1))
        r = self.call("say", {"to": "oc", "body": "other", "command_id": "k1"})
        self.assertTrue(r["isError"])
        self.assertEqual(self.commands_rows(), 1)

    def test_an_empty_command_id_is_refused_by_name_not_treated_as_absent(self):
        r = self.call("say", {"to": "oc", "body": "x", "command_id": ""})
        self.assertTrue(r["isError"])
        self.assertIn("command_id", r["content"][0]["text"])
        self.assertEqual(self.log.since(0), [])

    def test_a_skipped_mirror_or_a_boot_ack_keeps_the_old_path(self):
        with patch.object(mcp.Room, "_relay_plan", return_value=("skip", "no inbox on T_arc")):
            self.call("say", {"to": "oc", "body": "skipped"})
            r = self.call("say", {"to": "oc", "body": "x", "command_id": "k2"})
        self.call("say", {"to": "room", "body": "booted tsar 6 abc"})
        self.assertEqual((self.commands_rows(), len(self.log.since(0))), (0, 3))     # mirror event, say, booted say
        self.assertTrue(r["isError"])                            # an id on a say that cannot be deduped is refused, not ignored
        r = self.call("say", {"to": "room", "body": "booted tsar 6 abc", "command_id": "k3"})
        self.assertTrue(r["isError"])
        self.assertEqual((self.commands_rows(), len(self.log.since(0))), (0, 3))

    def test_every_tool_refuses_unknown_arguments_by_name(self):
        for name in mcp.Room.TOOLS:
            r = self.call(name, {"bogus_arg": 1})
            self.assertTrue(r["isError"], name)
            self.assertTrue(r["content"][0]["text"].startswith("ERROR:"), name)
            self.assertIn("bogus_arg", r["content"][0]["text"], name)

    def test_only_the_anchor_tool_lists_a_result_size_meta(self):
        """orch#109: a full anchor is ~66 KB and Claude Code spills a result past its default to a file the OC cannot read.
        The anchor's entry asks for 200000 (measured inline and whole, room:620944); no other tool carries a _meta."""
        listed = {t["name"]: t for t in self.room.tools_list()}
        self.assertEqual(listed["anchor"]["_meta"], {"anthropic/maxResultSizeChars": 200000})
        self.assertEqual(sorted(n for n, t in listed.items() if "_meta" in t), ["anchor"])
        self.assertEqual(sorted(listed["anchor"]), ["_meta", "description", "inputSchema", "name"])

    def test_exactly_the_five_steward_read_tools_list_a_read_only_hint(self):
        """orch#174: a client runs a tool without the hint one at a time, so five briefs queued behind one slow room. Only the Steward's
        read tools carry it; room_git and every writer stay unmarked."""
        listed = {t["name"]: t for t in self.room.tools_list()}
        self.assertEqual(sorted(n for n, t in listed.items() if "annotations" in t),
                         ["room_brief", "room_read", "room_remote", "room_state", "rooms"])
        for name in mcp.READ_ONLY_TOOLS:
            self.assertEqual(listed[name]["annotations"], {"readOnlyHint": True}, name)

    def test_refusal_is_flagged_AND_prefixed(self):
        """The librarian trap, not repeated: a failure must say so in both places."""
        r = self.call("say", {"to": "oc", "body": "x" * 2001})
        self.assertTrue(r["isError"])
        self.assertTrue(r["content"][0]["text"].startswith("ERROR:"))
        self.assertEqual(self.log.since(0), [])                  # nothing written

    def test_oc141_an_oc_says_past_the_chair_cap_to_the_owner_and_nowhere_else(self):
        from room import config, roomconfig
        was = roomconfig.freeze(roomconfig.parse('[chairs.c1]\nvendor = "claude"\nroles = ["OC"]\n'
                                                 '[chairs.c2]\nvendor = "claude"\nroles = ["ENG"]\n'))
        self.addCleanup(roomconfig.freeze, was)
        big = "x" * 5000
        out = self.call("say", {"to": "jake", "body": big, "alert": True})      # P57-5: a routine say to jake is refused
        self.assertFalse(out["isError"])
        self.assertEqual(self.log.since(0)[0]["body"], big)                        # arrives whole
        for args, chair in (({"to": "jake", "body": big}, "c2"), ({"to": "c2", "body": big}, "c1"),
                            ({"to": ["jake", "c2"], "body": big}, "c1")):
            with self.subTest(to=args["to"], chair=chair):
                r = self.call("say", args, chair=chair)
                self.assertTrue(r["isError"])
                self.assertIn(f"over the {mcp.BODY_CAP}-byte cap", r["content"][0]["text"])
        r = self.call("say", {"to": "jake", "body": "x" * (config.JAKE_BODY_CAP + 1)})
        self.assertTrue(r["isError"])
        self.assertIn(f"over the {config.JAKE_BODY_CAP}-byte cap", r["content"][0]["text"])
        self.assertEqual(len(self.log.since(0)), 1)                                # only the one that passed

    def test_oc148_only_the_desk_binds_a_worktree_to_a_seated_chair(self):
        import subprocess
        from room import roomconfig
        was = roomconfig.freeze(roomconfig.parse('[chairs.c1]\nvendor = "claude"\nroles = ["DESK"]\n'
                                                 '[chairs.c2]\nvendor = "claude"\nroles = ["ENG"]\n'))
        self.addCleanup(roomconfig.freeze, was)
        tmp = pathlib.Path(self._tmp.name)
        repo, wt = tmp / "repo", tmp / "wt x"
        repo.mkdir()
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "first"],
                     ["worktree", "add", "-q", "--detach", str(wt)]):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True, capture_output=True)
        owners = tmp / "owners.json"
        root = mcp.worktrees.resolve.real(str(tmp))                                 # the room's worktrees root: `wt x` sits directly under it
        with patch.object(mcp.worktrees, "PATH", owners), patch.object(mcp.arcid, "project", return_value={"repo_root": str(repo)}), \
                patch.object(mcp.worktrees, "root", return_value=root):
            name = next(p for p in mcp.worktrees.projectmap.dirs(repo) if p.endswith("wt x"))
            self.assertEqual(self.call("worktree", {"op": "root"}, chair="c1")["structuredContent"], {"root": root})
            self.assertTrue(self.call("worktree", {"op": "root"}, chair="c2")["isError"])          # DESK only, like every op
            with patch.object(mcp.worktrees, "root", return_value=root + "/elsewhere"):
                off = self.call("worktree", {"op": "bind", "path": name, "chair": "c2"}, chair="c1")
            self.assertTrue(off["isError"])
            self.assertIn(f"not directly under this room's worktrees root {root}/elsewhere", off["content"][0]["text"])
            self.assertFalse(owners.exists())
            no = self.call("worktree", {"op": "bind", "path": name, "chair": "c2"}, chair="c2")
            self.assertTrue(no["isError"])
            self.assertIn("only the DESK holder", no["content"][0]["text"])
            self.assertFalse(owners.exists())                                     # nothing written
            ghost = self.call("worktree", {"op": "bind", "path": name, "chair": "ghost"}, chair="c1")
            self.assertTrue(ghost["isError"])
            self.assertIn("not a seated chair", ghost["content"][0]["text"])
            listed = self.call("worktree", {"op": "bind", "path": name, "chair": ["c2"]}, chair="c1")
            self.assertTrue(listed["isError"])                                     # a non-str chair is refused, not a TypeError
            self.assertIn("not a seated chair", listed["content"][0]["text"])
            gone = self.call("worktree", {"op": "bind", "path": "nowhere", "chair": "c2"}, chair="c1")
            self.assertTrue(gone["isError"])
            self.assertFalse(owners.exists())
            ok = self.call("worktree", {"op": "bind", "path": name, "chair": "c2"}, chair="c1")
            self.assertEqual(ok["structuredContent"], {"worktree": name, "chair": "c2", "by": "c1"})
            self.assertEqual(self.call("worktree", {"op": "list"}, chair="c1")["structuredContent"], {"bound": {name: "c2"}})
            self.assertTrue(self.call("worktree", {"op": "list"}, chair="c2")["isError"])
            self.assertEqual(self.call("worktree", {"op": "unbind", "path": name}, chair="c1")["structuredContent"],
                             {"worktree": name, "unbound": True})
            self.assertEqual(self.call("worktree", {"op": "list"}, chair="c1")["structuredContent"], {"bound": {}})

    def test_ask_grammar_and_answer_closes_it(self):
        bad = self.call("ask", {"to": "oc", "items": ["allow it?"]})
        self.assertTrue(bad["isError"])
        ask = self.call("ask", {"to": "oc", "items": ["D1: allow Write to X?"]})["structuredContent"]
        ans = self.call("answer", {"ref": ask["id"], "disposition": "approve"}, chair="oc")
        self.assertFalse(ans["isError"])
        self.assertEqual(ans["structuredContent"]["answers"], ask["id"])
        self.assertEqual(self.log.since(0)[-1]["to"], ["c1"])     # the answer goes to the asker

    def test_an_item_with_an_options_line_reaches_the_desk_as_those_options_in_order(self):
        """P46-15 part 2: the ask the room files is exactly what desk.parse_ask reads, so the Desk draws the buttons."""
        from room import desk
        items = ["D1: ship it?\n  options:  yes | no ", "D2: plain", "A1: do x\n  options: b | a | c"]
        out = self.call("ask", {"to": "oc", "items": items})
        self.assertFalse(out["isError"], out)
        parsed = desk.parse_ask(self.log.since(0)[-1]["body"])[0]
        self.assertEqual([(i["tag"], i["text"], i["options"]) for i in parsed],
                         [("D1", "ship it?", ["yes", "no"]), ("D2", "plain", []), ("A1", "do x", ["b", "a", "c"])])

    def test_a_malformed_options_line_is_refused_by_name_and_nothing_is_recorded(self):
        before = len(self.log.since(0))
        for item in ("D1: x\n  options: only", "D1: x\n  options:", "D1: x\n  options: a || b", "D1: x\n  options: a | a",
                     "D1: x\n  options: a | b\n  more", "D1: x\n  more text", "D1: x\n  Options: a | b", "D1: x\n options: a | b"):
            with self.subTest(item=item):
                refused = self.call("ask", {"to": "oc", "items": ["D2: fine", item]})
                self.assertTrue(refused["isError"])
                self.assertIn("ask: item D1", refused["content"][0]["text"])
        self.assertEqual(len(self.log.since(0)), before)

    def test_the_steward_summary_of_an_item_with_options_is_its_first_line(self):
        with patch.object(mcp.steward_emit, "emit") as emit:
            self.call("ask", {"to": "jake", "items": ["D1: git is stuck\n  options: retry | skip"], "steward_class": "git"})
        self.assertEqual(emit.call_args.args[4]["summary"], "D1: git is stuck")

    def test_an_ask_to_the_owner_with_a_mandate_class_tells_the_steward_and_nothing_else_does(self):
        item = "D1: git is stuck"
        with patch.object(mcp.steward_emit, "emit") as emit:
            told = self.call("ask", {"to": "jake", "items": [item], "steward_class": "git"})["structuredContent"]
            self.call("ask", {"to": "jake", "items": [item]})                           # unclassified stays the owner's alone
            self.call("ask", {"to": "oc", "items": [item], "steward_class": "git"})     # not an ask to the owner
        emit.assert_called_once()
        self.assertEqual(emit.call_args.args[3:], ("jake_ask", {"ask_ref": told["id"], "steward_class": "git", "chair": "c1", "summary": item}))

    def test_an_ask_with_a_class_outside_the_mandate_is_refused_before_it_is_recorded(self):
        before = len(self.log.since(0))
        with patch.object(mcp.steward_emit, "emit") as emit:
            refused = self.call("ask", {"to": "jake", "items": ["D1: x"], "steward_class": "money"})
        self.assertTrue(refused["isError"])
        emit.assert_not_called()
        self.assertEqual(len(self.log.since(0)), before)

    def test_phone_asks_are_refused_before_log_or_send_and_oc_say_still_works(self):
        from room import roomconfig
        was = roomconfig.freeze(roomconfig.parse('[chairs.c1]\nvendor = "claude"\nroles = ["OC"]\n'))
        self.addCleanup(roomconfig.freeze, was)
        sent = []
        self.room.phone = types.SimpleNamespace(send=lambda body, event: sent.append((body, event)))
        for to in ("phone", ["jake", "phone"]):
            refused = self.call("ask", {"to": to, "items": ["D1: choose?"]})
            self.assertTrue(refused["isError"])
            self.assertIn("use say to=phone", refused["content"][0]["text"])
            self.assertEqual(self.log.since(0), [])
            self.assertEqual(sent, [])
        said = self.call("say", {"to": "phone", "body": "hello"})
        self.assertFalse(said["isError"])
        self.assertEqual(sent, [("hello", said["structuredContent"]["id"])])

    def test_a_say_or_ask_to_cinder_is_refused_by_name_and_logs_nothing(self):
        """P56-1 S1 (D12): the address is not carried in this build; the refusal is the tool's own, alone or beside another address."""
        for tool, args in (("say", {"body": "wake"}), ("ask", {"items": ["D1: choose?"]})):
            for to in ("cinder", ["oc", "cinder"]):
                with self.subTest(tool=tool, to=to):
                    refused = self.call(tool, {"to": to, **args})
                    self.assertTrue(refused["isError"])
                    self.assertIn(f"{tool}: cinder is not available", refused["content"][0]["text"])
                    self.assertEqual(self.log.since(0), [])

    def test_only_whoever_was_asked_answers_and_anyone_may_withdraw(self):
        """QCA F1 (room:143298): a bystander's answer is refused, so it can't block the one asked."""
        ask = self.call("ask", {"to": "oc", "items": ["D1: allow Write to X?"]})["structuredContent"]
        stranger = self.call("answer", {"ref": ask["id"], "disposition": "approve"}, chair="c2")
        self.assertTrue(stranger["isError"])
        self.assertIn("not to you", stranger["content"][0]["text"])
        self.assertEqual([e["kind"] for e in self.log.since(0)], ["ask"])
        self.assertFalse(self.call("answer", {"ref": ask["id"], "disposition": "approve"}, chair="oc")["isError"])
        other = self.call("ask", {"to": "oc", "items": ["D1: y?"]})["structuredContent"]
        gone = self.call("answer", {"ref": other["id"], "disposition": "withdrawn", "body": "moot"}, chair="c2")
        self.assertFalse(gone["isError"])

    def test_answer_refuses_a_non_ask(self):
        say = self.call("say", {"to": "oc", "body": "hi"})["structuredContent"]
        r = self.call("answer", {"ref": say["id"], "disposition": "done"})
        self.assertTrue(r["isError"])

    def test_inbox_sees_mail_to_me_not_my_own(self):
        self.call("say", {"to": "c1", "body": "for c1"}, chair="oc")
        self.call("say", {"to": "oc", "body": "from c1"}, chair="c1")
        box = self.call("inbox", {})["structuredContent"]
        self.assertEqual([e["body"] for e in box["events"]], ["for c1"])
        again = self.call("inbox", {})["structuredContent"]                    # read once: never again
        self.assertEqual(again["events"], [])

    def test_log_cursor_carries_its_boot_and_a_stale_or_missing_boot_is_refused(self):
        """oc room:7357/7369: seq is per boot (store.py), so a `since` from another boot pages the wrong events (a
        restart put relay files from 9-14 at `since=7322`). The cursor now names its boot; paging needs it back."""
        self.call("say", {"to": "oc", "body": "one"})
        head = self.call("log", {"since": 0, "limit": 5})["structuredContent"]
        self.assertEqual(head["boot_id"], self.store.boot_id)
        self.call("say", {"to": "oc", "body": "two"})
        page = self.call("log", {"since": head["cursor"], "boot": head["boot_id"]})["structuredContent"]
        self.assertEqual([e["body"] for e in page["events"]], ["two"])
        for args, word in (({"since": head["cursor"]}, "boot"),
                           ({"since": head["cursor"], "boot": "0123456789ab"}, "cursor from boot 0123456789ab")):
            with self.subTest(args=args):
                r = self.call("log", args)
                self.assertTrue(r["isError"])
                self.assertIn(word, r["content"][0]["text"])
                self.assertIn(self.store.boot_id, r["content"][0]["text"], "names the boot the room is on now")
        self.assertFalse(self.call("log", {"since": 0})["isError"], "since 0 is the head, not a cursor: no boot needed")

    def test_inbox_refuses_since_by_name(self):
        """It serves UNREAD mail by id; a cursor would be a key accepted and dropped (§0.4)."""
        r = self.call("inbox", {"since": 3041})
        self.assertTrue(r["isError"])
        self.assertIn("since", r["content"][0]["text"])


class Pages(Base):
    """oc#111 item 4 (room:61049): a subject that repeats the body is sent once, and a page is whole events under
    READ_BYTES, never a cut body."""

    def mail(self, body, subject=""):
        db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", body=body, arc="T_arc", subject=subject)

    def bodies(self, out):
        return [e["body"][:2] for e in out["events"]], out["more"]

    def test_a_subject_that_repeats_the_first_line_is_left_out_and_a_label_kept(self):
        self.mail("# hello\nmore")
        self.mail("x" * 300)                              # stored as a 200-char prefix: still the body's own line
        self.mail("- D1: allow it?", subject="approval ask: Bash ls")
        box = self.call("inbox", {})["structuredContent"]["events"]
        self.assertEqual([e.get("subject") for e in box], [None, None, "approval ask: Bash ls"])
        self.assertNotIn("subject", box[0])

    def test_inbox_pages_by_bytes_and_leaves_the_rest_unread(self):
        for n in range(3):
            self.mail(f"m{n}\n" + "y" * (mcp.READ_BYTES // 2))
        pages = [self.bodies(self.call("inbox", {})["structuredContent"]) for _ in range(3)]
        self.assertEqual(pages, [(["m0"], True), (["m1"], True), (["m2"], False)])

    def test_one_event_over_the_cap_comes_whole(self):
        body = "z" * (mcp.READ_BYTES * 2)
        self.mail(body)
        box = self.call("inbox", {})["structuredContent"]
        self.assertEqual(([e["body"] for e in box["events"]], box["more"]), ([body], False))

    def test_the_log_cursor_resumes_after_a_byte_cut_with_no_gap_or_repeat(self):
        for n in range(3):
            self.mail(f"m{n}\n" + "y" * (mcp.READ_BYTES // 2))
        page = self.call("log", {"since": 0})["structuredContent"]
        pages = [self.bodies(page)]
        for _ in range(3):
            if not page["more"]:
                break
            page = self.call("log", {"since": page["cursor"], "boot": page["boot_id"]})["structuredContent"]
            pages.append(self.bodies(page))
        self.assertEqual(pages, [(["m0"], True), (["m1"], True), (["m2"], False)])

    def test_a_capped_log_scan_pages_a_sparse_filter_with_no_gap_or_repeat_and_copies_only_its_window(self):
        for n in range(30):
            self.mail(f"needle {n}" if n % 7 == 0 else f"hay {n}")
        want = [e["body"] for e in self.store.events_since(0, q="needle", limit=100)]
        self.assertEqual(len(want), 5)
        for limit in (1, 2, 50):
            with self.subTest(limit=limit), patch.object(store_module, "SCAN_BUDGET", 4), \
                    patch.object(self.store, "_snapshot", wraps=self.store._snapshot) as snap:
                page = self.call("log", {"since": 0, "q": "needle", "limit": limit})["structuredContent"]
                pages = [page]
                while page["more"]:
                    page = self.call("log", {"since": page["cursor"], "boot": page["boot_id"], "q": "needle",
                                             "limit": limit})["structuredContent"]
                    pages.append(page)
                self.assertEqual([e["body"] for p in pages for e in p["events"]], want)
                self.assertLessEqual(max(c.args[1] - c.args[0] for c in snap.call_args_list), 4)      # the spine copy is capped too
                if limit == 50:
                    self.assertTrue(any(p["events"] == [] and p["more"] for p in pages))                 # empty, and still more

    def test_a_partial_log_scan_with_no_match_is_empty_with_more_and_a_complete_one_ends_at_the_head(self):
        for n in range(10):
            self.mail(f"hay {n}")
        with patch.object(store_module, "SCAN_BUDGET", 4):
            part = self.call("log", {"since": 0, "q": "needle"})["structuredContent"]
        self.assertEqual((part["events"], part["more"], part["cursor"]), ([], True, 4))
        whole = self.call("log", {"since": 0, "q": "needle"})["structuredContent"]
        self.assertEqual((whole["events"], whole["more"], whole["cursor"]), ([], False, self.store.seq))

    def land_after(self, name, **fields):
        """Make store.<name> append one event just after its real walk returns (the interleaving F1 is about)."""
        real = getattr(self.store, name)

        def late(*a, **k):
            out = real(*a, **k)
            db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", **fields)
            return out
        return patch.object(self.store, name, late)

    def test_an_empty_log_page_does_not_skip_an_event_that_lands_during_the_walk(self):
        """orch#99 F1: the empty page's cursor is the head read BEFORE the walk, so the next page finds the late event."""
        self.mail("early")
        with self.land_after("events_scan", body="needle late", arc="T_arc"):
            empty = self.call("log", {"since": 0, "q": "needle"})["structuredContent"]
        self.assertEqual(empty["events"], [])
        nxt = self.call("log", {"since": empty["cursor"], "boot": empty["boot_id"], "q": "needle"})["structuredContent"]
        self.assertEqual([e["body"] for e in nxt["events"]], ["needle late"])

    def test_an_empty_guest_tail_does_not_skip_its_first_event(self):
        """orch#99 F1, _log_tail: a guest arc with no rows yet; the first event lands during the tail's walk."""
        self.mail("someone else's arc")
        with self.land_after("events_before", body="first in G", arc="G"):
            tail = mcp._log_tail(self.store, 5, arc="G")
        self.assertEqual(tail["events"], [])
        nxt = mcp.log_page(self.store, {"since": tail["cursor"], "boot": tail["boot_id"]}, arc="G")
        self.assertEqual([e["body"] for e in nxt["events"]], ["first in G"])

    def test_log_more_is_known_at_the_count_limit(self):
        for n in range(3):
            self.mail(f"s{n}")
        head = self.call("log", {"since": 0, "limit": 2})["structuredContent"]
        rest =self.call("log", {"since": head["cursor"], "boot": head["boot_id"], "limit": 2})["structuredContent"]
        self.assertEqual([self.bodies(head), self.bodies(rest)], [(["s0", "s1"], True), (["s2"], False)])

    def test_a_bare_log_is_the_newest_page_oldest_first_and_says_older_exists(self):
        """oc U7: no since/from/kind/q is "what just happened", not the whole replay; an explicit since=0 still replays."""
        for n in range(5):
            self.mail(f"t{n}")
        tail = self.call("log", {"limit": 3})["structuredContent"]
        self.assertEqual(([e["body"] for e in tail["events"]], tail["tail"], tail["older"]), (["t2", "t3", "t4"], True, True))
        self.assertEqual(tail["oldest_seq"], tail["events"][0]["seq"])
        self.mail("t5")
        fwd = self.call("log", {"since": tail["cursor"], "boot": tail["boot_id"]})["structuredContent"]
        self.assertEqual([e["body"] for e in fwd["events"]], ["t5"])                  # the cursor pages forward, no gap
        whole = self.call("log", {"limit": 50})["structuredContent"]
        self.assertEqual((whole["older"], len(whole["events"]) >= 6), (False, True))
        replay = self.call("log", {"since": 0, "limit": 2})["structuredContent"]
        self.assertEqual(([e["body"] for e in replay["events"]], replay["more"], "tail" in replay),
                         (["t0", "t1"], True, False))

    def test_a_filter_or_a_since_page_is_not_tail_mode(self):
        for n in range(3):
            self.mail(f"f{n}")
        for args in ({"q": "f"}, {"from": "oc"}, {"kind": "say"}):
            with self.subTest(args=args):
                page = self.call("log", args)["structuredContent"]
                self.assertNotIn("tail", page)
                self.assertEqual(page["events"][0]["body"], "f0")                       # oldest first from since=0, as before

    def alarm(self, snapshot, **meta):
        db.record(self.log, self.store, frm="room", to=["c1"], kind="say", body="engi5 generation 13: no submission witness", arc="T_arc",
                  meta={"event": "wake_not_submitted", "chair": "engi5", "generation": 13, "role": "current", "secret": "x",
                        **({"snapshot": snapshot} if snapshot is not None else {}), **meta})

    def test_the_log_serves_a_wake_alarms_allowlisted_snapshot_and_nothing_else_of_its_meta(self):
        snap = {"read": "ok", "reason": "retry_unwitnessed", "offset": 0, "inputs": 0, "prompt_seen": False, "first_input_ts": None,
                "taken_at": 12.5, "path": "C:/raw/path.jsonl", "partial_tail": True, "assistant": "3", "session": "s" * 201}
        self.alarm(snap)
        db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", body="other", arc="T_arc", meta={"event": "other", "secret": "y"})
        for args in ({}, {"since": 0}):
            with self.subTest(args=args):
                evs = self.call("log", args)["structuredContent"]["events"]
                alarm = next(e for e in evs if e["body"].startswith("engi5")).get("alarm")
                self.assertEqual(alarm, {"event": "wake_not_submitted", "chair": "engi5", "generation": 13, "role": "current",
                                         "snapshot": {"read": "ok", "reason": "retry_unwitnessed", "offset": 0, "inputs": 0,
                                                      "prompt_seen": False, "first_input_ts": None, "taken_at": 12.5}})
                self.assertNotIn("alarm", next(e for e in evs if e["body"] == "other"))

    def test_an_alarm_without_a_snapshot_or_with_a_failed_read_keeps_its_shape_and_the_inbox_never_serves_it(self):
        self.alarm(None)
        self.alarm({"read": "failed", "reason": "state_not_idle", "error": "OSError"})
        legacy, failed = [e["alarm"] for e in self.call("log", {})["structuredContent"]["events"] if "alarm" in e]
        self.assertNotIn("snapshot", legacy)
        self.assertEqual(failed["snapshot"], {"read": "failed", "reason": "state_not_idle", "error": "OSError"})
        box = self.call("inbox", {})["structuredContent"]["events"]
        self.assertTrue(box and all("alarm" not in e for e in box))

    def test_the_byte_cap_trims_the_old_end_of_the_tail_so_the_newest_survives(self):
        for n in range(3):
            self.mail(f"m{n}\n" + "y" * (mcp.READ_BYTES // 2))
        tail = self.call("log", {})["structuredContent"]
        self.assertEqual(([e["body"][:2] for e in tail["events"]], tail["older"]), (["m2"], True))     # two of these exceed the cap: one is kept, the newest


class Owners(Base):
    """mcpowners (oc room:6600 R3, room:6624): each rule mcp.py uses has one owner, and every caller calls it."""

    def test_f3_a_generations_keys_have_one_owner_that_revoke_and_the_receipt_share(self):
        self.assertEqual(mcp.Chairs._keys_of("c1", 1), ("c1.g1", "c1"))      # g1 also holds the bare chair key
        self.assertEqual(mcp.Chairs._keys_of("c1", 2), ("c1.g2",))
        self.chairs.mint("c1")
        self.chairs.mint("c1", 1)
        claim = self.chairs.claim_stop("c1", 1)
        self.assertEqual(set(self.chairs.claims()[claim]["keys"]), set(mcp.Chairs._keys_of("c1", 1)))
        self.assertTrue(self.chairs.usable_receipt(claim, "c1", 1))

    def test_f5_the_chair_of_an_address_has_one_owner(self):
        from room import spawn
        self.assertEqual([spawn.chair_of(a) for a in ("c1", "c1.prev", "cc5")], ["c1", "c1", "cc5"])
        src = pathlib.Path(mcp.__file__).read_text(encoding="utf-8")
        self.assertNotIn('split(".")[0]', src, "mcp.py derives a chair only through spawn.chair_of")

    def test_the_routing_siblings_call_the_owners(self):
        """oc room:6699: bridge's relay author and approve's @OC target are routing, so they call the owners too. Both are
        behaviour-neutral (test_carry and test_roles pin the behaviour), so the owner is pinned at the source."""
        import inspect
        from room import approve, bridge
        self.assertNotIn('split(".")[0]', inspect.getsource(bridge), "bridge derives a chair through spawn.chair_of")
        target = inspect.getsource(approve.Approvals._target)
        self.assertNotIn("h != chair", target, "approve asks resolved() who @OC reaches, as the say route does")
        self.assertIn("resolved(", target)

    def test_f4_a_role_is_refused_exactly_when_it_resolves_to_nobody(self):
        from room import roomconfig
        was = roomconfig.freeze(roomconfig.parse('[chairs.c1]\nvendor = "claude"\nroles = ["OC"]\n'
                                                 '[chairs.c2]\nvendor = "claude"\nroles = ["DESK"]\n'))
        self.addCleanup(roomconfig.freeze, was)
        for to, sender in ((["@OC"], "c1"), (["@OC"], "c2"), (["@DESK"], "c1"), (["@QC"], "c1")):
            with self.subTest(to=to, sender=sender):
                reaches = bool(mcp.resolved(to, sender)[to[0]])
                try:
                    mcp._addresses(to, "say", sender)
                    accepted = True
                except mcp.ToolError:
                    accepted = False
                self.assertEqual(accepted, reaches)

    def test_f1_the_say_description_says_what_the_code_does_with_a_role(self):
        say = next(t for t in mcp.Room.TOOLS.items() if t[0] == "say")[1]["description"]
        self.assertNotIn("refused until roles exist", say)
        self.assertIn("@ROLE", say)

    def test_f2_a_board_field_or_op_of_the_wrong_type_is_the_documented_refusal(self):
        # An optional field of the wrong type was silently DROPPED and the item recorded without it: refused by name now.
        for args, named in (({"op": "add", "lede": "l", "summary": "s", "reason": 5}, "reason"),
                            ({"op": "add", "lede": 5, "summary": "s"}, "lede"),
                            ({"op": 3, "lede": "l", "summary": "s"}, "op")):
            with self.subTest(args=args):
                r = self.call("board", args)
                self.assertTrue(r["isError"])
                self.assertIn(named, r["content"][0]["text"])
        self.assertTrue(self.call("title", {"title": 7})["isError"])        # the callee's own check, as ERROR


class Screen(Base):
    """oc#97: an OC holder reads one generation's screen as text, so a hung successor is visible to the seat that must
    decide. Anyone else is refused; a generation the chair does not hold is refused by name."""

    def setUp(self):
        super().setUp()
        from room import roomconfig, shim
        from room.tests.test_feed_routes import FakePty, Ref, RoleOcc
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.parse(
            '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\n[chairs.cc1]\nvendor = "claude"\nroles = ["ENG"]\n')))
        own = tempfile.TemporaryDirectory()                  # cleanups run last-first: the Feed closes before this goes
        self.addCleanup(own.cleanup)
        pane = pathlib.Path(own.name) / "g2"
        pane.mkdir()
        f = shim.Feed(pane, FakePty())
        self.addCleanup(f.close)
        f.write(b"\x1b[2J\x1b[1;1HDo you trust the files in this folder?")
        self.room.occupancy = RoleOcc({"oc": {"current": Ref({"generation": 1, "dir": str(pane.parent)}),
                                              "candidate": Ref({"generation": 2, "dir": str(pane)})},
                                       "cc1": {"current": Ref({"generation": 4, "dir": str(pane)})}})

    def test_an_oc_holder_reads_the_candidate_s_words(self):
        r = self.call("screen", {"chair": "oc", "generation": 2}, chair="oc")
        self.assertFalse(r["isError"], r)
        self.assertEqual(r["structuredContent"]["generation"], 2)
        self.assertIn("Do you trust the files in this folder?", r["structuredContent"]["text"])
        self.assertNotIn("\x1b", r["structuredContent"]["text"])

    def test_a_chair_that_holds_no_oc_role_is_refused(self):
        r = self.call("screen", {"chair": "oc", "generation": 2}, chair="cc1")
        self.assertTrue(r["isError"])
        self.assertIn("OC", r["content"][0]["text"])

    def test_a_working_chair_s_current_pane_is_refused_even_to_oc(self):
        """occ room:43866, oc g61 43873: the fault is a successor that never booted. A working chair's terminal (the
        Desk's included) is broader than that, so OC reads a candidate or predecessor only. The owner's browser reads any."""
        r = self.call("screen", {"chair": "cc1", "generation": 4}, chair="oc")
        self.assertTrue(r["isError"])
        self.assertIn("current occupant", r["content"][0]["text"])
        self.assertNotIn("Do you trust", json.dumps(r))                  # the pane has a feed; none of it came back

    def test_a_generation_the_chair_does_not_hold_is_refused_naming_both(self):
        r = self.call("screen", {"chair": "oc", "generation": 9}, chair="oc")
        self.assertTrue(r["isError"])
        self.assertIn("generation 9", r["content"][0]["text"])
        self.assertIn("candidate 2", r["content"][0]["text"])


class Http(Base):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs)
        self.port = self.srv.server_address[1]
        self.srv.origin = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.tok = self.chairs.mint("c1")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def post(self, body, chair="c1", token=None, origin=None):
        headers = {"Content-Type": "application/json", "X-Room-Chair": chair,
                   "Authorization": f"Bearer {self.tok if token is None else token}"}
        if origin:
            headers["Origin"] = origin
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/mcp", data=json.dumps(body).encode(),
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_tool_call_over_http(self):
        status, body = self.post({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                  "params": {"name": "status", "arguments": {}}})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["structuredContent"]["you"], "c1")

    def test_notification_is_202(self):
        self.assertEqual(self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})[0], 202)

    def test_bad_token_bad_chair_bad_origin_are_403(self):
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self.post(ping, token="wrong")[0], 403)
        self.assertEqual(self.post(ping, chair="c2")[0], 403)     # c1's token does not open c2
        self.assertEqual(self.post(ping, origin="http://evil.example")[0], 403)

    def test_tokens_survive_a_restart(self):
        again = mcp.Chairs(self.chairs.path)
        self.assertTrue(again.verify("c1", self.tok))


if __name__ == "__main__":
    unittest.main()
