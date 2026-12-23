"""The Desk from the ROOM LOG (Phase 4 row 3): a chair's ask, a relay seat's imported ask, the owner's cockpit answer, and
the relay files that stay beside them (row 6). Real store, log, relay scanner and MCP room over a temp relay root.

    python -m unittest discover -s room/tests -t .
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from room import approve, bridge, config, db, desk, mcp, occupancy, roomconfig, writes
from room.tests import ny_clock
from room.desk import APPROVAL, answered_view, build_answered, build_desk, import_dirty_relay, import_relay
from room.relay import RelayScanner
from room.server import make_server
from room.store import Store

ARC = "T_arc"
SEATED = 1.0     # a real seating time before every event here; 0 means unseated, and hands a chair nothing


def relay_file(arc_dir, name, kind, body, extra="", folder="inbox", bom=False):
    p = arc_dir / folder / name
    text = (f"---\nrelay-origin: x\nrelay-written-at: 2026-09-23 15:00:00 ET   [WH clock]\nrelay-kind: {kind}\n{extra}---\n\n"
            f"{body}\n")
    p.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    return p


def setUpModule():
    ny_clock.pin()          # the relay-written-at fixtures are New York stamps (P49-23)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self.root = tmp / "relay"
        self.arc = self.root / ARC
        (self.arc / "inbox").mkdir(parents=True)
        (self.arc / "read").mkdir()
        self._saved, config.RELAY_ROOT = config.RELAY_ROOT, self.root
        self._saved_bridge, config.BRIDGE_ENABLED = config.BRIDGE_ENABLED, True      # P49-40: the release bridge is off; these test the relay mirror
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.chairs.mint("c1")
        self.scanner = RelayScanner(self.store, root=self.root)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.root)

    def tearDown(self):
        config.RELAY_ROOT, config.BRIDGE_ENABLED = self._saved, self._saved_bridge
        self.log.close()
        self._tmp.cleanup()

    def call(self, name, args, chair="c1"):
        return mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}})["result"]

    def sync(self):
        """One daemon pass: scan the relay, import the Desk files, build the Desk from the log."""
        self.scanner.scan()
        made, diags = import_relay(self.store, self.log, ARC)
        desk, more = build_desk(list(self.store.events.values()))
        return made, diags + more, desk

    def kinds(self):
        return [(e["kind"], e["from"]) for e in self.log.since(0) if e["kind"] in ("ask", "answer")]


class MissingRelayMirror(Base):
    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "beng": roomconfig.Chair("claude", roles=("ENG",), arc="B_arc")}))
        self.addCleanup(roomconfig.freeze, was)

    def test_the_owner_ask_records_for_desk_without_a_b_relay_inbox(self):
        out = self.room.call("beng", "ask", {"to": "jake", "items": ["D1: decide B"]})
        self.assertEqual((out["relay_skipped"], out["relayed"]), ("no inbox on B_arc", []))
        ask = self.store.events[out["id"]]
        self.assertEqual((ask["arc"], ask["to"], ask["meta"]["relay_skipped"]),
                         ("B_arc", ["jake"], "no inbox on B_arc"))
        self.assertIn(out["id"], [row["ask"] for row in build_desk(list(self.store.events.values()))[0]])
        self.assertEqual(len(self.store.bucket(("event", "relay_mirror_skipped"))), 1)

    def test_mixed_the_owner_and_relay_only_send_refuses_without_recording(self):
        with self.assertRaisesRegex(mcp.ToolError, "B_arc has no inbox"):
            self.room.call("beng", "say", {"to": ["jake", "relay1"], "body": "B needs both", "alert": True})
        self.assertEqual(self.log.since(0), [])


class DirtyRelayImports(Base):
    def test_first_pass_imports_existing_files_then_unchanged_pass_skips(self):
        relay_file(self.arc, "from_cc9_to_jake_4.md", "ask", "- D1: ship it?")
        self.scanner.scan()
        self.assertEqual(self.scanner.dirty_arcs, {ARC})
        self.assertEqual(import_dirty_relay(self.store, self.log, self.scanner.dirty_arcs), [])
        self.assertEqual(self.kinds(), [("ask", "cc9")])
        self.assertEqual(self.scanner.dirty_arcs, set())
        self.scanner.scan()
        with patch("room.desk.import_relay", side_effect=AssertionError("unchanged arc imported")):
            self.assertEqual(import_dirty_relay(self.store, self.log, self.scanner.dirty_arcs), [])

    def test_only_changed_arc_is_imported(self):
        other = self.root / "Other_arc"
        (other / "inbox").mkdir(parents=True)
        self.scanner.scan()
        self.assertEqual(self.scanner.dirty_arcs, {ARC, "Other_arc"})
        import_dirty_relay(self.store, self.log, self.scanner.dirty_arcs)
        relay_file(self.arc, "from_cc9_to_jake_4.md", "ask", "- D1: ship it?")
        self.scanner.scan()
        self.assertEqual(self.scanner.dirty_arcs, {ARC})
        with patch("room.desk.import_relay", wraps=import_relay) as importer:
            self.assertEqual(import_dirty_relay(self.store, self.log, self.scanner.dirty_arcs), [])
        importer.assert_called_once_with(self.store, self.log, ARC)
        self.assertEqual(self.kinds(), [("ask", "cc9")])
        self.assertEqual(self.scanner.dirty_arcs, set())
        (self.arc / "inbox" / "from_cc9_to_jake_4.md.cc9.read").write_text("", encoding="utf-8")
        self.scanner.scan()
        self.assertEqual(self.scanner.dirty_arcs, {ARC}, "a changed read marker dirties its arc")
        self.assertEqual(import_dirty_relay(self.store, self.log, self.scanner.dirty_arcs), [])

    def test_diagnostics_and_exception_keep_arc_dirty_until_success(self):
        bad = relay_file(self.arc, "from_cc9_to_jake_4.md", "report", "hello",
                         extra=f"relay-closes: {ARC}/from_cc9_to_jake_1.md#D1 resolved\n")
        self.scanner.scan()
        self.assertTrue(import_dirty_relay(self.store, self.log, self.scanner.dirty_arcs))
        self.assertEqual(self.scanner.dirty_arcs, {ARC})
        with patch("room.desk.import_relay", side_effect=RuntimeError("try again")):
            with self.assertRaisesRegex(RuntimeError, "try again"):
                import_dirty_relay(self.store, self.log, self.scanner.dirty_arcs)
        self.assertEqual(self.scanner.dirty_arcs, {ARC})
        bad.write_text("---\nrelay-kind: report\n---\n\nhello\n", encoding="utf-8")
        self.scanner.scan()
        self.assertEqual(import_dirty_relay(self.store, self.log, self.scanner.dirty_arcs), [])
        self.assertEqual(self.scanner.dirty_arcs, set())


class TheDeskIsTheLog(Base):
    def test_a_chairs_ask_is_on_the_desk_and_its_mirror_is_not_imported_twice(self):
        out = self.call("ask", {"to": "jake", "items": ["D1: which port?", "A1: restart it"]})["structuredContent"]
        self.assertTrue(out["relayed"], "the bridge mirrors a chair's ask to jake as a relay file")
        made, _, desk = self.sync()
        self.assertEqual(made, [], "the mirror stands behind the chair's own ask event")
        self.assertEqual([(d["ask"], d["from"], d["source"], d["open"]) for d in desk], [(out["id"], "c1", "room", 2)])
        self.assertEqual(self.sync()[0], [])                                   # and never on a later pass

    def test_a_relay_seats_ask_is_imported_once(self):
        relay_file(self.arc, "from_cc9_to_jake_4.md", "ask", "## Decisions\n- D1: ship it?")
        made, _, desk = self.sync()
        self.assertEqual([(e["kind"], e["from"], e["meta"]["source_file"]) for e in made],
                         [("ask", "cc9", f"{ARC}/from_cc9_to_jake_4.md")])
        self.assertEqual([(d["from"], d["source"], d["file"]) for d in desk], [("cc9", "relay", "from_cc9_to_jake_4.md")])
        self.assertEqual(self.sync()[0], [])

    def test_a_bom_before_the_fence_does_not_hide_the_ask(self):
        relay_file(self.arc, "from_ccx_to_jake_1.md", "ask", "- D1: pick", bom=True)
        self.assertEqual([d["from"] for d in self.sync()[2]], ["ccx"])

    def test_an_ask_to_oc_is_not_the_desks(self):
        self.call("ask", {"to": "oc", "items": ["D1: may I?"]})
        self.assertEqual(self.sync()[2], [])


class OwnerAnswers(Base):
    def test_a_chairs_ask_answered_in_the_cockpit_round_trips_through_the_log(self):
        ask = self.call("ask", {"to": "jake", "items": ["D1: which port?", "A1: restart it"]})["structuredContent"]["id"]
        self.sync()
        r = writes.desk_answer({"ask": ask, "answers": [{"tag": "D1", "disposition": "done", "text": "8787"}]},
                               self.store, self.log)
        [ev] = [self.store.events[i] for i in r["answered"]]
        self.assertEqual((ev["kind"], ev["from"], ev["to"], ev["refs"], ev["meta"]["tag"]), ("answer", "jake", ["c1"], [ask], "D1"))
        self.assertTrue(r["relay_file"], "a chair's mirrored ask still gets its relay answer file (row 6)")
        self.assertEqual(ev["meta"]["relay_file"], r["relay_file"])
        desk = self.sync()[2]
        self.assertEqual([(it["tag"], it["state"]) for it in desk[0]["items"]], [("D1", "closed"), ("A1", "open")])
        # the chair's inbox serves the answer event, and the bridge does not hand it the relay copy as well
        bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)
        mine = [e for e in bridge.unread(self.store, "c1", SEATED)]
        self.assertEqual([(e["kind"], e["id"]) for e in mine], [("answer", ev["id"])])

    def test_a_relay_seats_ask_answered_in_the_cockpit_writes_its_relay_file_too(self):
        relay_file(self.arc, "from_cc9_to_jake_4.md", "ask", "- D1: ship it?")
        ask = self.sync()[2][0]["ask"]
        r = writes.desk_answer({"ask": ask, "answers": [{"tag": "D1", "disposition": "done"}]}, self.store, self.log)
        self.assertTrue(r["filename"].startswith("from_jake_to_cc9_"))
        text = (self.arc / "inbox" / r["filename"]).read_text(encoding="utf-8")
        self.assertIn(f"relay-answers: {ARC}/from_cc9_to_jake_4.md#D1", text)
        made, _, desk = self.sync()
        self.assertEqual((made, desk), ([], []), "its relay copy is not imported back; the ask is closed")

    def test_a_from_the_owner_file_is_not_the_owners_answer_and_raises_no_diagnostic(self):
        """R1, P46-36: a relay file's author is its filename, so a from_jake answer file closes nothing. Ignoring it is not a
        failure, so it adds nothing to the diagnostics (the desk_import error and its cockpit banner), on any pass."""
        relay_file(self.arc, "from_cc9_to_jake_4.md", "ask", "- D1: ship it?\n- D2: now?")
        self.sync()
        relay_file(self.arc, "from_jake_to_cc9_7.md", "answer",
                   f"## {ARC}/from_cc9_to_jake_4.md#D2 · deferred\n> D2: now?\n\nnext week",
                   extra=f"relay-answers: {ARC}/from_cc9_to_jake_4.md#D2\n")
        for _ in range(2):
            made, diags, rows = self.sync()
            self.assertEqual((made, diags), ([], []))
            self.assertEqual([(it["tag"], it["state"]) for it in rows[0]["items"]], [("D1", "open"), ("D2", "open")])

    def test_a_real_import_failure_still_reaches_the_diagnostics_beside_an_ignored_from_the_owner_file(self):
        """P46-36: dropping the from_jake line must not silence the channel: a relay-closes on a file that cannot close anything
        is still named, on every pass, and the from_jake file beside it is not."""
        relay_file(self.arc, "from_jake_to_cc9_7.md", "answer", "next week")
        relay_file(self.arc, "from_cc9_to_all_8.md", "report", "x", extra=f"relay-closes: {ARC}/from_cc9_to_jake_4.md#D1 resolved\n")
        for _ in range(2):
            diags = self.sync()[1]
            self.assertEqual(len(diags), 1, diags)
            self.assertIn("from_cc9_to_all_8.md: relay-closes ignored on relay-kind 'report'", diags[0])

    def test_a_cockpit_broadcasts_twin_file_is_carried_and_raises_no_diagnostic(self):
        """G102: writes.broadcast records the owner's say with the file as meta.relay_files; the Desk import must not flag that file."""
        relay_file(self.arc, "from_jake_to_all_90.md", "report", "TESTING BROADCAST")
        db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc=ARC, body="TESTING BROADCAST",
                  meta={"relay_files": ["from_jake_to_all_90.md"]})
        self.assertEqual(self.sync()[1], [])

    def test_a_from_the_owner_file_to_a_room_chair_is_not_delivered_as_the_owners_words(self):
        """R1: the bridge reads the file for the chair and hands it nothing, naming the refusal; the Desk item stays open."""
        ask = self.call("ask", {"to": "jake", "items": ["D1: which port?"]})["structuredContent"]
        self.sync()
        mirror = ask["relayed"][0]
        relay_file(self.arc, "from_jake_to_c1_3.md", "answer", f"## {ARC}/{mirror}#D1 · done\n> D1: which port?\n\n8787",
                   extra=f"relay-answers: {ARC}/{mirror}#D1\n")
        self.scanner.scan()
        with self.assertRaises(bridge.BridgeError) as cm:
            bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)
        self.assertIn("from_jake_to_c1_3.md", str(cm.exception))
        self.assertEqual(bridge.unread(self.store, "c1", SEATED), [])
        made, _, rows = self.sync()
        self.assertEqual(made, [])
        self.assertEqual([it["state"] for it in rows[0]["items"]], ["open"])

    def test_a_chair_answers_one_item_at_a_time(self):
        self.chairs.mint("c2")
        ask = self.call("ask", {"to": "c2", "items": ["D1: a", "D2: b"]})["structuredContent"]["id"]
        ok = lambda tag: self.call("answer", {"ref": ask, "disposition": "approve", "tag": tag}, chair="c2")
        self.assertFalse(ok("D1").get("isError"))
        self.assertFalse(ok("D2").get("isError"))
        again = ok("D1")
        self.assertTrue(again["isError"])
        self.assertIn(f"{ask}#D1 already answered", again["content"][0]["text"])
        whole = self.call("answer", {"ref": ask, "disposition": "approve"}, chair="c2")
        self.assertTrue(whole["isError"], "an item answer blocks a whole-ask answer after it")
        self.assertIn("no item 'D9'", ok("D9")["content"][0]["text"])

    def test_the_asker_closing_its_own_item_counts_and_a_stranger_does_not(self):
        relay_file(self.arc, "from_cc9_to_jake_4.md", "ask", "- D1: ship it?\n- D2: now?")
        self.sync()
        relay_file(self.arc, "from_cc9_to_jake_5.md", "closes", "",
                   extra=f"relay-closes: {ARC}/from_cc9_to_jake_4.md#D1 withdrawn\n")
        relay_file(self.arc, "from_cc8_to_jake_1.md", "closes", "",
                   extra=f"relay-closes: {ARC}/from_cc9_to_jake_4.md#D2 resolved\n")
        made, diags, desk = self.sync()
        self.assertEqual([(e["from"], e["meta"]["tag"]) for e in made], [("cc9", "D1")])
        self.assertTrue(any("closure by cc8 ignored" in d for d in diags), diags)
        self.assertEqual([(it["tag"], it["state"]) for it in desk[0]["items"]], [("D1", "closed"), ("D2", "open")])

    def test_a_relay_closure_for_an_item_whose_answer_the_store_no_longer_holds_imports_nothing(self):
        relay_file(self.arc, "from_cc9_to_jake_4.md", "ask", "- D1: ship it?")
        ask = self.sync()[2][0]["ask"]
        answered = db.record(self.log, self.store, frm="jake", to=["cc9"], kind="answer", arc=ARC, body="yes", refs=[ask],
                             meta={"disposition": "done", "tag": "D1"})
        relay_file(self.arc, "from_cc9_to_jake_5.md", "closes", "",
                   extra=f"relay-closes: {ARC}/from_cc9_to_jake_4.md#D1 resolved\n")
        del self.store.events[answered["id"]]                       # the hot set has lost the owner's answer; the log still has it
        made, diags, _ = self.sync()
        self.assertEqual((made, diags), ([], []))
        self.assertEqual([e["id"] for e in self.log.answers_of(ask)], [answered["id"]], "no second answer was written")

    def test_an_answer_is_refused_by_name_when_it_cannot_be_right(self):
        ask = self.call("ask", {"to": "jake", "items": ["D1: which port?"]})["structuredContent"]["id"]
        self.sync()
        ok = {"ask": ask, "answers": [{"tag": "D1", "disposition": "done"}]}
        for payload, status in (({"ask": "room:999", "answers": ok["answers"]}, 404),
                                ({"ask": ask, "answers": [{"tag": "D9", "disposition": "done"}]}, 400),
                                ({"ask": ask, "answers": [{"tag": "D1", "disposition": "maybe"}]}, 400),
                                (dict(ok, arc=ARC), 400)):
            with self.subTest(payload=payload), self.assertRaises(writes.RoomError) as c:
                writes.desk_answer(payload, self.store, self.log)
            self.assertEqual(c.exception.status, status)
        writes.desk_answer(ok, self.store, self.log)
        with self.assertRaises(writes.RoomError) as c:
            writes.desk_answer(ok, self.store, self.log)
        self.assertEqual(c.exception.status, 409)

    def test_a_whole_ask_answer_closes_every_item(self):
        relay_file(self.arc, "from_cc9_to_jake_4.md", "ask", "- D1: a\n- D2: b")
        ask = self.sync()[2][0]["ask"]
        db.record(self.log, self.store, frm="jake", to=["cc9"], kind="answer", arc=ARC, body="both, done", refs=[ask],
                  meta={"disposition": "done"})
        self.assertEqual(self.sync()[2], [])


class AdminClose(Base):
    """oc#55 (cxc2 room:21881, oc g35 room:21916): a current OC or DESK holder closes a DECISION ask to jake on the owner's behalf,
    with a reason, its own included; never an approval ask, and never with approve/deny. Any other chair's answer to a
    ask to the owner is refused by name, and one that reaches the log anyway hides nothing on the Desk."""

    def setUp(self):
        super().setUp()
        self._was = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",), arc=ARC),
            "cc1": roomconfig.Chair("claude", roles=("ENG", "DESK"), arc=ARC),
            "c1": roomconfig.Chair("claude", roles=("ENG",), arc=ARC),
            "c2": roomconfig.Chair("claude", roles=("ENG",), arc=ARC)}))
        self.addCleanup(roomconfig.freeze, self._was)
        for c in ("oc", "cc1", "c2"):
            self.chairs.mint(c)

    def ask(self, chair="c1", items=("D1: which port?",)):
        return self.call("ask", {"to": "jake", "items": list(items)}, chair=chair)["structuredContent"]["id"]

    def close(self, ask, chair, disposition="done", **kw):
        return self.call("answer", dict({"ref": ask, "disposition": disposition}, **kw), chair=chair)

    def refused(self, r, words):
        self.assertTrue(r.get("isError"), r)
        self.assertIn(words, r["content"][0]["text"])

    def test_the_desk_closes_its_own_decision_for_the_owner(self):
        ask = self.ask(chair="cc1")
        self.assertFalse(self.close(ask, "cc1", body="done in the room: 88b397b").get("isError"))
        ev = self.log.since(0)[-1]
        self.assertEqual((ev["from"], ev["meta"]["disposition"], ev["meta"]["administrative"], ev["meta"]["closed_by"],
                          ev["meta"]["role"]), ("cc1", "done", True, "cc1", ["DESK"]))
        self.assertEqual(self.sync()[2], [])

    def test_oc_closes_one_item_and_the_rest_stays_open(self):
        ask = self.ask(items=("D1: a", "A1: b"))
        self.assertFalse(self.close(ask, "oc", "deferred", tag="D1", body="after the reset").get("isError"))
        self.assertEqual([(it["tag"], it["state"]) for it in self.sync()[2][0]["items"]], [("D1", "closed"), ("A1", "open")])

    def test_what_it_refuses_by_name(self):
        ask = self.ask()
        self.refused(self.close(ask, "c2", body="x"), "is the owner's to answer")               # an ENG holds neither role
        self.refused(self.close(ask, "oc"), "needs the reason as body")
        for word in ("approve", "deny"):
            self.refused(self.close(ask, "oc", word, body="x"), "not '" + word + "'")
        prev = self.room._answer                                                              # a predecessor is not current
        with self.assertRaises(mcp.ToolError) as c:
            prev(occupancy.Principal("cc1", 3, "prev"), {"ref": ask, "disposition": "done", "body": "x"})
        self.assertIn("is the owner's to answer", str(c.exception))
        self.assertEqual(len(self.sync()[2]), 1, "nothing refused closed the row")

    def test_an_approval_ask_is_never_closed_and_stays_on_the_desk(self):
        ladder = self.room._ask("c1", {"to": "jake", "items": ["D1: allow Bash \"rm x\"? no rule covers Bash"]},
                                subject="approval ask: c1 wants Bash (the exact call is in the body)", ask_type=APPROVAL)["id"]
        legacy = db.record(self.log, self.store, frm="c2", to=["jake"], kind="ask", arc=ARC,
                           body="- D1: allow Write \"x\"? ROOM: asking")["id"]            # before oc#55: no stamp
        for ask in (ladder, legacy):
            self.refused(self.close(ask, "oc", body="x"), "is an approval ask")
        self.assertEqual({d["ask"] for d in self.sync()[2]}, {ladder, legacy})

    def test_a_strangers_answer_in_the_log_hides_nothing(self):
        ask = self.ask()
        db.record(self.log, self.store, frm="c2", to=["c1"], kind="answer", arc=ARC, body="done", refs=[ask],
                  meta={"disposition": "done"})
        self.assertEqual([d["ask"] for d in self.sync()[2]], [ask])

    def stranger(self, ask, tag="D1"):
        """An answer by a chair the ask never reached, already in the log (room:3173's shape: occ's `done`)."""
        return db.record(self.log, self.store, frm="c2", to=["c1"], kind="answer", arc=ARC, body="done", refs=[ask],
                         meta={"disposition": "done", "tag": tag})

    def test_a_strangers_answer_does_not_block_the_admin_close(self):
        """oc#87, live on R6: room:3089 reopened on the Desk and every close was refused "already answered by occ"."""
        ask = self.ask()
        self.stranger(ask)
        self.assertFalse(self.close(ask, "cc1", tag="D1", body="rehearsal, not for the owner").get("isError"))
        self.assertEqual(self.sync()[2], [])

    def test_a_strangers_answer_does_not_block_the_owners_cockpit(self):
        ask = self.ask()
        self.stranger(ask)
        r = writes.desk_answer({"ask": ask, "answers": [{"tag": "D1", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual(len(r["answered"]), 1)
        self.assertEqual(self.sync()[2], [])

    def test_off_the_desk_the_first_answer_still_blocks_as_before(self):
        ask = self.call("ask", {"to": "oc", "items": ["D1: may I?"]})["structuredContent"]["id"]
        self.stranger(ask)
        self.refused(self.close(ask, "oc", "approve", tag="D1"), "already answered by c2")

    def test_the_ladder_never_reads_an_administrative_close_as_a_ruling(self):
        ask = self.room._ask("c1", {"to": "jake", "items": ["D1: allow Bash \"x\"? no rule"]}, ask_type=APPROVAL)["id"]
        db.record(self.log, self.store, frm="jake", to=["c1"], kind="answer", arc=ARC, body="x", refs=[ask],
                  meta={"disposition": "done", "administrative": True})
        self.assertIsNone(approve.Approvals(self.room)._answer(ask, "jake", "c1"))


class AnyoneWithdraws(Base):
    """oc _934, owner room:4980/5009: any chair or the owner closes an open ask as `withdrawn`, never without a reason; oc is
    told of every one, and a withdrawn ask stays closed."""

    def withdraw(self, ask, chair="c1", **kw):
        return self.call("answer", dict({"ref": ask, "disposition": "withdrawn"}, **kw), chair=chair)

    def test_the_asker_withdraws_its_ask_off_the_desk_with_a_reason_and_oc_is_told(self):
        ask = self.call("ask", {"to": "jake", "items": ["D1: which port?", "A1: restart it"]})["structuredContent"]["id"]
        self.assertEqual(len(self.sync()[2]), 1)
        r = self.withdraw(ask, body="settled in the room")
        self.assertFalse(r.get("isError"), r)
        ev = self.log.since(0)[-1]
        self.assertEqual((ev["kind"], ev["from"], ev["to"], ev["refs"], ev["body"], ev["meta"]["disposition"]),
                         ("answer", "c1", ["jake", "c1", "oc"], [ask], "settled in the room", "withdrawn"))
        made, _, desk = self.sync()
        self.assertEqual((made, desk), ([], []), "off the Desk, and its relay mirror imports nothing")

    def test_any_chair_withdraws_any_ask_and_only_with_a_reason(self):
        self.chairs.mint("c2")
        for chair in ("c2", "oc"):
            with self.subTest(chair=chair):
                ask = self.call("ask", {"to": "jake", "items": ["D1: may I?"]})["structuredContent"]["id"]
                for kw in ({}, {"body": "   "}):
                    r = self.withdraw(ask, chair=chair, **kw)
                    self.assertTrue(r["isError"])
                    self.assertIn("needs the reason", r["content"][0]["text"])
                self.assertFalse(self.withdraw(ask, chair=chair, body=f"{chair}: moot").get("isError"))
                ev = self.log.since(0)[-1]
                self.assertEqual((ev["from"], ev["body"], ev["to"]), (chair, f"{chair}: moot", ["jake", "c1", "oc"]),
                                 "the log names who removed it and why; asker, asked and oc are told once each")
        self.assertEqual(self.sync()[2], [])
        own = self.call("answer", {"ref": self.call("ask", {"to": "oc", "items": ["D1: x"]})["structuredContent"]["id"],
                                   "disposition": "approve", "body": "yes"})
        self.assertTrue(own["isError"], "the asker still never approves its own ask")
        self.assertIn("only withdraw", own["content"][0]["text"])

    def test_the_owners_desk_withdrawal_tells_oc_too(self):
        ask = self.call("ask", {"to": "jake", "items": ["D1: which port?"]})["structuredContent"]["id"]
        self.sync()
        r = writes.desk_answer({"ask": ask, "answers": [{"tag": "D1", "disposition": "withdrawn", "text": "stale"}]},
                               self.store, self.log)
        [ev] = [self.store.events[i] for i in r["answered"]]
        self.assertEqual((ev["from"], ev["to"], ev["meta"]["disposition"]), ("jake", ["c1", "oc"], "withdrawn"))
        done = writes.desk_answer({"ask": self.call("ask", {"to": "jake", "items": ["D1: y"]})["structuredContent"]["id"],
                                   "answers": [{"tag": "D1", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual(self.store.events[done["answered"][0]]["to"], ["c1"], "an answer is still only the asker's")

    def test_the_answer_body_carries_the_item_tag_and_title_beside_the_reply(self):
        title = "which port should the long-titled cockpit listen on after the restart " * 4
        ask = self.call("ask", {"to": "jake", "items": [f"D1: {title.strip()}", "D2: second?", "D3: third?"]})["structuredContent"]["id"]
        self.sync()
        r = writes.desk_answer({"ask": ask, "answers": [
            {"tag": "D1", "disposition": "done", "text": "8787\nnot 8788"},
            {"tag": "D2", "disposition": "done", "text": "  "},
            {"tag": "D3", "disposition": "withdrawn", "text": ""}]}, self.store, self.log)
        d1, d2, d3 = [self.store.events[i]["body"] for i in r["answered"]]
        self.assertEqual(d1, f"D1: {title.strip()}\n> 8787\n> not 8788", "full title, every reply line quoted")
        self.assertEqual(d2, "D2: second?\n> done", "an empty reply falls back to the disposition")
        self.assertEqual(d3, "D3: third?\n> withdrawn")
        self.assertEqual([self.store.events[i]["meta"]["reply"] for i in r["answered"]], ["8787\nnot 8788", "done", "withdrawn"],
                         "meta.reply is the bare reply, the disposition when blank")

    def test_a_withdrawn_ask_cannot_be_answered_later(self):
        ask = self.call("ask", {"to": "jake", "items": ["D1: which port?"]})["structuredContent"]
        self.sync()
        self.assertFalse(self.withdraw(ask["id"], body="moot").get("isError"))
        later = self.call("answer", {"ref": ask["id"], "disposition": "done"}, chair="jake")
        self.assertTrue(later["isError"])
        self.assertIn("already answered", later["content"][0]["text"])
        with self.assertRaises(writes.RoomError) as c:
            writes.desk_answer({"ask": ask["id"], "answers": [{"tag": "D1", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual(c.exception.status, 409)
        # the old console's answer file to the mirror, after the withdrawal: not imported (a whole-ask answer closes all)
        mirror = ask["relayed"][0]
        relay_file(self.arc, "from_jake_to_c1_3.md", "answer", f"## {ARC}/{mirror}#D1 · done\n> D1: which port?\n\n8787",
                   extra=f"relay-answers: {ARC}/{mirror}#D1\n")
        made, _, desk = self.sync()
        self.assertEqual((made, desk), ([], []))

    def test_the_asker_withdraws_one_item_and_the_rest_stays_open(self):
        ask = self.call("ask", {"to": "jake", "items": ["D1: a", "D2: b"]})["structuredContent"]["id"]
        self.assertFalse(self.withdraw(ask, tag="D1", body="dropped").get("isError"))
        desk = self.sync()[2]
        self.assertEqual([(it["tag"], it["state"]) for it in desk[0]["items"]], [("D1", "closed"), ("D2", "open")])
        self.assertEqual(desk[0]["items"][0]["answer"]["disposition"], "withdrawn")


class AnsweredView(Base):
    """Phase 14 (oc room:124717): the Desk's answered view reads the same `answered` as the Desk, so a fully closed ask
    is listed, a partly open one lists only its closed items, a stranger's answer lists nothing, and the route is
    bounded to one arc."""

    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "c1": roomconfig.Chair("claude", roles=("ENG",), arc=ARC),
            "c2": roomconfig.Chair("claude", roles=("ENG",), arc=ARC)}))
        self.addCleanup(roomconfig.freeze, was)
        self.chairs.mint("c2")

    def ask(self, *items):
        return self.call("ask", {"to": "jake", "items": list(items)})["structuredContent"]["id"]

    def answer(self, ask, tag, text, disposition="done"):
        writes.desk_answer({"ask": ask, "answers": [{"tag": tag, "disposition": disposition, "text": text}]},
                           self.store, self.log)

    def view(self, arc=ARC, limit=50):
        """The Store's answered view, asserted EQUAL to the log's (answered_view: rows, order and total) on every call."""
        old = build_answered(list(self.store.events.values()), arc, limit)
        new = answered_view(self.log, arc, limit)
        strip = lambda rows: [{k: v for k, v in r.items() if k != "age_s"} for r in rows]
        self.assertEqual((strip(new[0]), new[1]), (strip(old[0]), old[1]))
        return old

    def test_closed_items_are_listed_with_who_answered_and_what_they_said(self):
        whole = self.ask("D1: which port?")
        part = self.ask("D1: a", "D2: b")
        self.answer(whole, "D1", "8787")
        self.answer(part, "D2", "later", "deferred")
        rows, total = self.view()
        self.assertEqual(total, 2)
        self.assertEqual([(r["ask"], r["item"]["tag"], r["item"]["answer"]["by"], r["item"]["answer"]["disposition"],
                           r["item"]["answer"]["text"]) for r in rows],
                         [(part, "D2", "jake", "deferred", "later"), (whole, "D1", "jake", "done", "8787")])
        self.assertEqual((rows[0]["from"], rows[0]["arc"], "items" in rows[0]), ("c1", ARC, False))
        self.assertEqual([d["ask"] for d in build_desk(list(self.store.events.values()))[0]], [part],
                         "the open Desk still lists only the partly open ask")

    def test_the_view_shows_the_bare_reply_and_falls_back_to_body_without_meta_reply(self):
        ask = self.ask("D1: which port?", "D2: b")
        self.answer(ask, "D1", "8787")
        self.assertIn("D1: which port?\n> 8787", [e["body"] for e in self.store.events.values() if e["kind"] == "answer"],
                      "the asker's contextual body")
        db.record(self.log, self.store, frm="jake", to=["c1"], kind="answer", arc=ARC, body="legacy text", refs=[ask],
                  meta={"disposition": "done", "tag": "D2"})
        rows, _ = self.view()
        self.assertEqual(sorted((r["item"]["tag"], r["item"]["answer"]["text"]) for r in rows),
                         [("D1", "8787"), ("D2", "legacy text")], "bare reply in the view; a row without meta.reply shows its body")

    def test_a_strangers_answer_lists_nothing_and_other_arcs_stay_out(self):
        ask = self.ask("D1: which port?")
        db.record(self.log, self.store, frm="c2", to=["c1"], kind="answer", arc=ARC, body="done", refs=[ask],
                  meta={"disposition": "done", "tag": "D1"})
        other = db.record(self.log, self.store, frm="cx", to=["jake"], kind="ask", arc="Other_arc", body="- D1: x")["id"]
        db.record(self.log, self.store, frm="jake", to=["cx"], kind="answer", arc="Other_arc", body="y", refs=[other],
                  meta={"disposition": "done", "tag": "D1"})
        self.assertEqual(self.view(), ([], 0))
        self.assertEqual([r["ask"] for r in self.view("Other_arc")[0]], [other])

    def test_limit_keeps_the_newest_and_total_counts_them_all(self):
        asks = [self.ask(f"D1: q{n}") for n in range(3)]
        for n, ask in enumerate(asks):
            self.answer(ask, f"D{n + 1}", f"a{n}")      # the Desk numbers each ask above the open ones: D1, D2, D3
        rows, total = self.view(limit=2)
        self.assertEqual(([r["item"]["answer"]["text"] for r in rows], total), (["a2", "a1"], 3))

    def test_a_chair_answer_on_an_ask_to_the_owner_and_that_chair_counts_by_the_live_role_judgment(self):
        ask = db.record(self.log, self.store, frm="c1", to=["jake", "c2"], kind="ask", arc=ARC, body="- D1: x\n- D2: y")["id"]
        db.record(self.log, self.store, frm="c2", to=["c1"], kind="answer", arc=ARC, body="ok", refs=[ask],
                  meta={"disposition": "done", "tag": "D1"})
        db.record(self.log, self.store, frm="c1", to=["c1"], kind="answer", arc=ARC, body="why", refs=[ask],
                  meta={"disposition": "withdrawn", "tag": "D2"})
        rows, total = self.view()
        self.assertEqual((total, sorted(r["item"]["tag"] for r in rows)), (2, ["D1", "D2"]))

    def test_the_route_serves_the_log_and_touches_no_shadow_count(self):
        self.answer(self.ask("D1: which port?"), "D1", "8787")
        before = dict(self.store.desk_shadow)
        rows, total = desk.served_answered(self.store, self.log, ARC, 50)
        self.assertEqual((total, rows[0]["item"]["answer"]["text"]), (1, "8787"))
        self.assertEqual(self.store.desk_shadow, before)
        self.assertEqual(desk.served_answered(self.store, None, ARC, 50)[1], 1, "no log: the Store's events are the whole view")

    def test_an_ask_the_store_no_longer_holds_is_still_served_from_the_log(self):
        self.answer(self.ask("D1: which port?"), "D1", "8787")
        self.store.all_events = lambda: []                               # the hot set has lost the ask and its answer
        rows, total = desk.served_answered(self.store, self.log, ARC, 50)
        self.assertEqual((total, rows[0]["item"]["answer"]["text"]), (1, "8787"))
        self.assertEqual(desk.served_answered(self.store, None, ARC, 50), ([], 0), "only the log-less path reads the hot set")

    def test_a_failed_log_read_fails_the_route_and_is_never_an_empty_view(self):
        self.answer(self.ask("D1: which port?"), "D1", "8787")

        def boom(arc):
            raise RuntimeError("log read failed")
        self.log.jake_asks = boom
        with self.assertRaisesRegex(RuntimeError, "log read failed"):
            desk.served_answered(self.store, self.log, ARC, 50)

    def test_the_route_answers_and_refuses_by_name(self):
        self.answer(self.ask("D1: which port?"), "D1", "8787")
        srv = make_server(self.store, "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def get(query):
            try:
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/desk/answered?{query}", headers={"X-Room-Token": "t"}),
                                            timeout=10) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        status, out = get(f"arc={ARC}")
        self.assertEqual((status, out["total"], out["answered"][0]["item"]["answer"]["text"]), (200, 1, "8787"))
        for query, named in (("", "arc is required"), (f"arc={ARC}&since=1", "since"), (f"arc={ARC}&limit=201", "limit"),
                             (f"arc={ARC}&limit=x", "limit")):
            with self.subTest(query):
                status, out = get(query)
                self.assertEqual(status, 400)
                self.assertIn(named, out["detail"])


if __name__ == "__main__":
    unittest.main()
