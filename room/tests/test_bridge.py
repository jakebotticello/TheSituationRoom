"""The file bridge against a REAL room.db and a REAL relay tree, both in a temp dir.
Covers nudge_contract.md v2 §5: enqueue, pending/nudge/ack, the inbox ack, the route, the hook,
plus the bridge's OUT and the idle-only WAKE.

    python -m unittest discover -s room/tests -t .
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from unittest import mock

from room import batches, bridge, clock, config, db, hook_posttooluse, mcp, roomconfig
from room.tests import ny_clock
from room.relay import RelayScanner
from room.server import make_server
from room.store import Store
from room.tests import hook_room

ARC = "T_arc"
# The chair sat down at 2026-09-22 12:00 UTC: older mail is history, newer is delivery.
SEATED = datetime(2026, 9, 22, 12, 0, tzinfo=timezone.utc).timestamp()


def relay_file(arc_dir, folder, name, kind="report", body="hello", extra="", written="2026-09-23 06:50:00 ET   [WH clock]"):
    """A relay file. `written` decides whether it is before or after the chair sat down (SEATED)."""
    p = arc_dir / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\nrelay-origin: x\nrelay-written-at: {written}\nrelay-kind: {kind}\n{extra}---\n\n{body}\n", encoding="utf-8")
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
        was = config.BRIDGE_ENABLED
        config.BRIDGE_ENABLED = True          # P49-40: the release bridge is off; these test the bridge itself
        self.addCleanup(setattr, config, "BRIDGE_ENABLED", was)
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.chairs.mint("c1")
        self.scanner = RelayScanner(self.store, root=self.root)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.root)

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def call(self, name, args, chair="c1"):
        return mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}})["result"]

    def room_events(self, chair="c1"):
        return [e for e in self.log.since(0) if chair in e["to"] and e["kind"] != "system"]

    def incumbent(self, store=None):
        with mock.patch("room.db.utc_now", return_value="2026-09-22T12:00:00Z"):
            db.record(self.log, self.store if store is None else store, frm="room", to=["c1"], kind="system", arc=ARC,
                      body="accepted spawn", meta={"event": "spawn", "chair": "c1", "session_id": "incumbent"})

    def order_for_c1(self, body="switch now"):
        return db.record(self.log, self.store, frm="oc", to=["c1"], kind="order", arc=ARC, body=body)

    def post_acked(self, chair="c1"):
        """A PostToolUse carrying the previous hook's `emitted` stamp: the batch it printed is acked, so only NEW mail follows."""
        held = batches._open(self.store, chair, None, None)
        return self.room.posttool(chair, emitted=held["id"] if held else None)


class Bridge(Base):
    # ---------------- OUT ----------------
    def test_say_to_a_relay_seat_writes_a_numbered_relay_file(self):
        relay_file(self.arc, "read", "from_c1_to_zz_4.md")                # a planted collision: next is 5
        out = self.call("say", {"to": ["oc", "room"], "body": "done with the endpoint"})["structuredContent"]
        self.assertEqual(out["relayed"], ["from_c1_to_oc_5.md"])
        text = (self.arc / "inbox" / "from_c1_to_oc_5.md").read_text(encoding="utf-8")
        self.assertIn("relay-origin: c1\n", text)
        self.assertIn("relay-kind: report\n", text)
        self.assertIn("done with the endpoint", text)
        self.assertEqual(self.log.since(0)[-1]["meta"], {"relay_files": ["from_c1_to_oc_5.md"]})

    def test_a_label_names_a_room_chair_so_it_writes_no_relay_file_and_the_event_keeps_the_address(self):
        """oc#185 (cxqc room:137859), oc#200: say(to=ENG_cc9) resolves to the room chair eng_cc9, which has no relay
        mailbox, and the event keeps the address as sent."""
        self.chairs.mint("eng_cc9")                  # a seated room chair holds a token
        now = roomconfig.current()
        cfg = roomconfig.RoomConfig(chairs={**now.chairs, "eng_cc9": roomconfig.Chair("claude", roles=("ENG",))})
        with mock.patch.object(roomconfig, "current", return_value=cfg):
            out = self.call("say", {"to": ["ENG_cc9"], "body": "x"})["structuredContent"]
        self.assertEqual(out["relayed"], [])
        self.assertEqual(self.log.since(0)[-1]["to"], ["ENG_cc9"])

    def commands_rows(self):
        return self.log._conn.execute("SELECT COUNT(*) FROM commands").fetchone()[0]

    def test_a_rejected_explicit_id_say_runs_no_relay_effect(self):
        """Step 2 P1: classification and the id's lookup precede every relay effect, against the real relay tree."""
        out = self.call("say", {"to": "oc", "body": "x", "command_id": "k1"})
        self.assertTrue(out["isError"])
        self.assertEqual((os.listdir(self.arc / "inbox"), self.log.since(0), self.commands_rows()), ([], [], 0))
        self.chairs.mint("c2")
        first = self.call("say", {"to": "c2", "body": "x", "command_id": "k2"})["structuredContent"]
        for args in ({"to": "oc", "body": "x"}, {"to": ["c2", "oc"], "body": "x"}, {"to": "c2", "body": "other"}):
            r = self.call("say", dict(args, command_id="k2"))          # a changed-routing replay and a conflict
            self.assertTrue(r["isError"], args)
        self.assertEqual((os.listdir(self.arc / "inbox"), [e["id"] for e in self.log.since(0)], self.commands_rows()),
                         ([], [first["id"]], 1))

    def test_a_rejected_explicit_id_to_the_owner_records_no_skipped_mirror(self):
        (self.arc / "inbox").rmdir()                                    # no inbox: a legacy say records a skipped mirror
        r = self.call("say", {"to": "jake", "body": "x", "command_id": "k3", "alert": True})      # alert: a routine say to jake is refused first (P57-5)
        self.assertTrue(r["isError"])
        self.assertEqual(self.log.since(0), [])
        legacy = self.call("say", {"to": "jake", "body": "x", "alert": True})["structuredContent"]
        self.assertEqual(legacy["relay_skipped"], f"no inbox on {ARC}")  # the no-id path keeps its behavior
        self.assertEqual(self.commands_rows(), 0)

    def test_ask_to_the_owner_lands_as_a_desk_ask(self):
        out = self.call("ask", {"to": "jake", "items": ["D1: which name?"]})["structuredContent"]
        text = (self.arc / "inbox" / out["relayed"][0]).read_text(encoding="utf-8")
        self.assertIn("relay-kind: ask\n", text)
        self.assertIn("- D1: which name?", text)

    def test_room_recipients_write_no_file(self):
        self.chairs.mint("c2")
        out = self.call("say", {"to": ["room", "c2"], "body": "x"})["structuredContent"]
        self.assertEqual(out["relayed"], [])
        self.assertEqual(os.listdir(self.arc / "inbox"), [])

    def test_bridge_off_touches_no_relay_tree(self):
        self.room.relay_root = None
        config.BRIDGE_ENABLED = False         # the release: the daemon's bridge-off pair, no root and the switch off
        self.assertEqual(self.call("say", {"to": "room", "body": "x"})["structuredContent"]["relayed"], [])
        refused = self.call("say", {"to": "oc", "body": "x"})        # oc is not in this room: refused by name, never a relay file
        self.assertTrue(refused["isError"])
        self.assertIn("the relay bridge is off", refused["content"][0]["text"])
        self.assertEqual(os.listdir(self.arc / "inbox"), [])

    def test_an_arc_that_escapes_the_relay_root_is_refused_and_writes_nothing(self):
        """The arc is room config, never chair input, but `..` or an absolute arc must not leave the tree."""
        outside = pathlib.Path(self._tmp.name) / "outside"
        (outside / "inbox").mkdir(parents=True)
        for arc in ("../outside", str(outside), ""):
            with self.assertRaises(bridge.BridgeError, msg=arc):
                bridge.relay_out(self.root, arc, "c1", ["oc"], "say", "x")
        self.assertEqual(os.listdir(outside / "inbox"), [])

    def test_no_inbox_refuses_and_records_nothing(self):
        (self.arc / "inbox").rmdir()
        r = self.call("say", {"to": "oc", "body": "x"})
        self.assertTrue(r["isError"])
        self.assertIn("no inbox", r["content"][0]["text"])
        self.assertEqual(self.log.since(0), [])

    # ---------------- ENQUEUE (contract §1) ----------------
    def test_directed_priority_becomes_one_order_and_the_file_moves_to_read(self):
        relay_file(self.arc, "inbox", "from_oc_to_c1_7.md", kind="priority", body="# Stop\nswitch now")
        self.scanner.scan()
        made = bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)
        self.assertEqual(len(made), 1)
        ev = made[0]
        self.assertEqual((ev["from"], ev["to"], ev["kind"], ev["refs"]), ("oc", ["c1"], "order", []))
        self.assertEqual(ev["meta"], {"source_file": f"{ARC}/from_oc_to_c1_7.md"})
        self.assertEqual(ev["subject"], "Stop")
        self.assertTrue((self.arc / "read" / "from_oc_to_c1_7.md").exists())
        self.assertFalse((self.arc / "inbox" / "from_oc_to_c1_7.md").exists())

    def test_kind_mapping(self):
        for n, (rk, want) in enumerate((("priority", "order"), ("correction", "correction"), ("spec", "say"), ("report", "say")), 1):
            relay_file(self.arc, "inbox", f"from_oc_to_c1_{n}.md", kind=rk)
        self.scanner.scan()
        got = {e["meta"]["source_file"].split("/")[1]: e["kind"] for e in bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)}
        self.assertEqual(got, {"from_oc_to_c1_1.md": "order", "from_oc_to_c1_2.md": "correction",
                               "from_oc_to_c1_3.md": "say", "from_oc_to_c1_4.md": "say"})

    def test_broadcast_is_enqueued_and_marked_never_moved(self):
        self.incumbent()
        p = relay_file(self.arc, "inbox", "from_oc_to_all_009.md", body="to everyone")
        self.scanner.scan()
        self.assertEqual(len(bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)), 1)
        self.assertTrue(p.exists(), "a broadcast must never move: it would vanish for every other seat")
        self.assertTrue((self.arc / "inbox" / "from_oc_to_all_009.md.c1.read").exists())

    def test_broadcast_sent_before_a_new_occupant_is_history_after_replay(self):
        """A vacancy floor admits directed gap mail, but cannot turn an old broadcast into a new order on boot."""
        before = relay_file(self.arc, "inbox", "from_oc_to_all_009.md", kind="priority", body="old order")
        old_sent = datetime(2026, 9, 23, 10, 50, tzinfo=timezone.utc).timestamp()
        os.utime(before, (old_sent, old_sent))
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body="durable room event")
        fresh = Store()
        self.assertEqual(db.replay(self.log, fresh), 1)
        self.assertEqual(list(fresh.bucket(("relay", ARC))), [])
        self.incumbent(fresh)
        scanner = RelayScanner(fresh, root=self.root)
        scanner.scan()
        arrived = datetime(2026, 9, 23, 11, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(bridge.enqueue(fresh, self.log, "c1", ARC, self.root,
                                        seated_at=SEATED, occupant_at=arrived), [])
        self.assertTrue(before.exists())
        self.assertTrue((self.arc / "inbox" / "from_oc_to_all_009.md.c1.read").exists())
        self.assertEqual([e for e in self.log.since(0) if e["kind"] == "order"], [])
        typed = []
        bridge.Waker(lambda chair, message: typed.append(message) or {}).pass_(
            fresh, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed, [])

        after = relay_file(self.arc, "inbox", "from_oc_to_all_010.md", kind="priority",
                           body="new order", written="2026-09-23 07:10:00 ET   [WH clock]")
        new_sent = datetime(2026, 9, 23, 11, 10, tzinfo=timezone.utc).timestamp()
        os.utime(after, (new_sent, new_sent))
        scanner.scan()
        made = bridge.enqueue(fresh, self.log, "c1", ARC, self.root,
                              seated_at=SEATED, occupant_at=arrived)
        self.assertEqual([(e["kind"], e["body"]) for e in made], [("order", "new order\n")])

    def test_broadcast_reaches_an_occupant_seated_when_it_was_sent(self):
        self.incumbent()
        p = relay_file(self.arc, "inbox", "from_oc_to_all_009.md", kind="priority", body="current order")
        sent = datetime(2026, 9, 23, 10, 50, tzinfo=timezone.utc).timestamp()
        os.utime(p, (sent, sent))
        self.scanner.scan()
        arrived = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc).timestamp()
        made = bridge.enqueue(self.store, self.log, "c1", ARC, self.root,
                              seated_at=SEATED, occupant_at=arrived)
        self.assertEqual([(e["kind"], e["body"]) for e in made], [("order", "current order\n")])

    def test_one_file_is_one_event_even_when_the_scanner_lags(self):
        self.incumbent()
        relay_file(self.arc, "inbox", "from_oc_to_all_010.md")
        self.scanner.scan()
        bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)
        bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)          # the store still shows it unread
        self.scanner.scan()
        bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)
        self.assertEqual(len(self.room_events()), 1)

    def test_own_mail_another_seats_mail_and_another_arc_are_not_enqueued(self):
        relay_file(self.arc, "inbox", "from_c1_to_oc_1.md")
        relay_file(self.arc, "inbox", "from_oc_to_cc1_2.md")
        relay_file(self.root / "Other_arc", "inbox", "from_oc_to_c1_3.md")
        self.scanner.scan()
        self.assertEqual(bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED), [])
        self.assertTrue((self.arc / "inbox" / "from_oc_to_cc1_2.md").exists(), "another seat's mail was touched")

    # ---------------- F1: nothing outside the relay root is ever touched ----------------
    def test_a_replayed_event_with_a_path_outside_the_root_is_refused_and_nothing_moves(self):
        outside = pathlib.Path(self._tmp.name) / "elsewhere" / "Live_arc" / "inbox"
        outside.mkdir(parents=True)
        live = relay_file(outside.parent, "inbox", "from_oc_to_c1_9.md")
        self.store.upsert_event({"id": "relay:T_arc/from_oc_to_c1_9.md", "arc": ARC, "from": "oc", "to": ["c1"],
                                 "kind": "report", "relay_kind": "report", "subject": "s", "body": "b", "read_by": [],
                                 "source": {"type": "relay_file", "path": str(live), "folder": "inbox"}})
        with self.assertRaises(bridge.BridgeError) as c:
            bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)
        self.assertIn("not under the relay root", str(c.exception))
        self.assertTrue(live.exists(), "a file outside the root was moved")
        self.assertFalse((outside.parent / "read").exists())
        self.assertEqual(self.room_events(), [], "an event outside the root was enqueued")

    def test_no_root_means_no_file_operation_at_all(self):
        p = relay_file(self.arc, "inbox", "from_oc_to_c1_3.md")
        self.scanner.scan()
        self.assertEqual(bridge.enqueue(self.store, self.log, "c1", ARC, None), [])
        self.assertTrue(p.exists())
        with self.assertRaises(bridge.BridgeError):
            bridge.mark_read(next(iter(bridge.unread_relay(self.store, "c1", ARC))), "c1", pathlib.Path(self._tmp.name) / "other_root")
        self.assertTrue(p.exists())

    # ---------------- F2: a partial send names what landed ----------------
    def test_a_later_publish_failure_names_the_files_that_landed(self):
        real = bridge.writes.publish
        calls = []

        def publish(d, r, data, author):
            calls.append(r)
            if len(calls) == 2:
                raise bridge.writes.RoomError(409, "could not claim a number")
            return real(d, r, data, author=author)
        bridge.writes.publish = publish
        try:
            with self.assertRaises(bridge.BridgeError) as c:
                bridge.relay_out(self.root, ARC, "c1", ["oc", "occ"], "say", "x")
        finally:
            bridge.writes.publish = real
        self.assertIn("to occ", str(c.exception))
        self.assertIn("already delivered: ['from_c1_to_oc_1.md']", str(c.exception))

    # ---------------- THE SEATING CUTOFF: history is not an instruction (oc _138) ----------------
    def test_mail_older_than_the_chair_is_read_but_never_delivered(self):
        """The walk's defect: a chair four seconds old was handed days of backlog, four of them orders."""
        old = relay_file(self.arc, "inbox", "from_oc_to_all_114.md", kind="priority", body="STOP WORK",
                         written="2026-09-21 08:14:00 ET   [WH clock]")
        relay_file(self.arc, "inbox", "from_oc_to_c1_9.md", kind="priority", body="also old",
                   written="2026-09-21 09:00:00 ET   [WH clock]")
        self.scanner.scan()
        self.assertEqual(bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED), [])
        self.assertEqual(self.room_events(), [], "history arrived as live messages")
        self.assertIsNone(self.room.posttool("c1")["nudge"], "a stale order nudged a new chair")
        self.assertTrue((self.arc / "inbox" / (old.name + ".c1.read")).exists(), "history was not read for the chair")
        self.assertTrue((self.arc / "read" / "from_oc_to_c1_9.md").exists())

    def test_mail_newer_than_the_chair_is_delivered_and_nudges(self):
        relay_file(self.arc, "inbox", "from_oc_to_c1_10.md", kind="priority", body="# Switch now",
                   written="2026-09-23 06:50:00 ET   [WH clock]")
        self.scanner.scan()
        made = bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)
        self.assertEqual([e["kind"] for e in made], ["order"])
        self.assertIn("Switch now", self.room.posttool("c1")["nudge"])

    def test_an_unseated_chair_is_delivered_nothing_and_nothing_is_touched(self):
        p = relay_file(self.arc, "inbox", "from_oc_to_c1_11.md", kind="priority")
        self.scanner.scan()
        self.assertEqual(bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=None), [])
        self.assertEqual(self.room_events(), [])
        self.assertTrue(p.exists(), "an unseated chair had its mail read")

    def test_settle_acks_stale_orders_already_in_the_log(self):
        """c1 on the live box already holds 16 such events, 4 of them orders. They must never nudge."""
        stale = db.record(self.log, self.store, frm="oc", to=["c1"], kind="order", arc=ARC, body="old STOP WORK",
                          meta={"source_file": f"{ARC}/from_oc_to_all_114.md"})
        self.store.events[stale["id"]]["ts"] = "2026-09-21T12:14:00Z"
        # oc#65 widened the nudge to every addressed kind, so settle must retire a stale SAY too (Fable F2)
        stale_say = db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", arc=ARC, body="old fyi")
        self.store.events[stale_say["id"]]["ts"] = "2026-09-21T12:15:00Z"
        fresh = self.order_for_c1("switch now")
        self.store.events[fresh["id"]]["ts"] = "2026-09-23T11:00:00Z"
        settled = bridge.settle(self.store, self.log, "c1", ARC, SEATED)
        self.assertEqual(sorted(settled), sorted([stale["id"], stale_say["id"]]))
        line = self.room.posttool("c1")["nudge"]
        self.assertIn("switch now", line)                      # the fresh one still arrives
        self.assertNotIn("STOP WORK", line)

    def test_before_settle_runs_the_nudge_names_only_what_the_inbox_serves(self):
        """oc#67, live after R4 (cc1 room:22575): a chair's first PostToolUse beat settle's first pass and was nudged
        "101 reports, 258 says" of pre-arrival mail its inbox did not serve. The nudge reads the inbox's own set now."""
        self.room.since_of = lambda chair: SEATED
        self.aged(self.order_for_c1("old STOP WORK"), "2026-09-21T12:14:00Z")
        self.aged(db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", arc=ARC, body="old fyi"),
                  "2026-09-21T12:15:00Z")
        self.assertIsNone(self.room.posttool("c1")["nudge"], "pre-arrival mail nudged before settle ran")
        # the paired positive (cxc2 room:22639): new addressed mail before settle still nudges, exactly once
        fresh = db.record(self.log, self.store, frm="oc", to=["c1"], kind="say", arc=ARC, body="fresh fyi")
        self.assertIn("ROOM: 1 say waiting from oc", self.room.posttool("c1")["nudge"])
        self.assertIn("ROOM: 1 say waiting from oc", self.room.posttool("c1")["nudge"])    # never acked: carried again
        self.assertEqual([e["id"] for e in self.call("inbox", {})["structuredContent"]["events"]], [fresh["id"]])
        self.assertIsNone(self.room.posttool("c1")["nudge"])                                # the inbox read it

    # ---------------- NUDGE, ACK, INBOX (contract v2 §2, §3) ----------------
    def test_nudge_names_the_order_once_then_nothing(self):
        self.order_for_c1("# Stop\nswitch to the endpoint")
        line = self.room.posttool("c1")["nudge"]
        self.assertIn("ROOM: 1 order waiting from oc", line)
        self.assertIn("switch to the endpoint", line)                       # the whole body, not a pointer to the inbox
        self.assertIsNone(self.post_acked()["nudge"])                        # acked: never again
        d = [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == "delivered"]
        self.assertEqual([(e["meta"]["via"], len(e["refs"])) for e in d], [("batch", 1)])

    def test_nudge_does_not_ack_an_older_generations_carry(self):
        order = self.order_for_c1("current generation mail")
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body="sealed",
                  meta={"event": "carry_over", "chair": "c1", "migration_id": "M1", "generation": 2,
                        "ids": [order["id"]], "carry_from": SEATED})
        got = batches.make(self.store, self.log, "c1", ARC, SEATED, 3, "S1", "nudge")
        self.assertIn("1 order waiting", got["text"])
        self.assertTrue(batches.ack(self.store, self.log, "c1", ARC, 3, "S1", got["batch_id"]))
        ack = [e for e in self.store.bucket(("event", "delivered")) if order["id"] in (e.get("refs") or [])][-1]
        self.assertNotIn("migration_id", ack["meta"])

    def test_posttool_tells_the_instrument_the_tool_ran(self):
        seen = []
        self.room.on_post = lambda chair, tid, name: seen.append((chair, tid, name))
        self.order_for_c1()
        self.assertIn("1 order waiting", self.room.posttool("c1", "toolu_1", "Write")["nudge"])
        self.assertEqual(seen, [("c1", "toolu_1", "Write")])

    def test_a_broken_instrument_never_costs_the_nudge(self):
        def boom(*a):
            raise RuntimeError("instrument down")
        self.room.on_post = boom
        self.order_for_c1()
        self.assertIn("1 order waiting", self.room.posttool("c1", "toolu_1")["nudge"])
        self.assertIn("instrument down", (self.store.errors.get("approvals") or {}).get("detail", ""))

    def test_a_say_to_the_chair_is_nudged_but_mail_to_the_room_is_not(self):
        """oc g33 room:21325, on the owner's word: every tool use checks the chair's mail, not only orders."""
        self.call("say", {"to": "room", "body": "everyone"}, chair="oc")
        self.assertIsNone(self.room.posttool("c1")["nudge"])
        self.call("say", {"to": "c1", "body": "fyi"}, chair="oc")
        self.assertIn("ROOM: 1 say waiting from oc", self.room.posttool("c1")["nudge"])
        self.assertIsNone(self.post_acked()["nudge"])                        # acked: never again

    def test_orders_lead_the_nudge_line_whatever_came_first(self):
        self.call("say", {"to": "c1", "body": "older say"}, chair="oc")
        self.call("say", {"to": "c1", "body": "another say"}, chair="oc")
        self.order_for_c1("act now")
        line = self.room.posttool("c1")["nudge"]
        self.assertIn("ROOM: 1 order, 2 says waiting from oc:", line)
        self.assertLess(line.index("act now"), line.index("older say"))

    def test_an_answer_the_inbox_will_not_serve_is_not_nudged(self):
        db.record(self.log, self.store, frm="oc", to=["c1"], kind="answer", arc=ARC, body="from a relay file",
                  meta={"source_file": f"{ARC}/from_oc_to_c1_3.md"})
        self.assertIsNone(self.room.posttool("c1")["nudge"])

    # ---- an approval ruling rides the batch (oc ruling room:166853, REV room:166922) ----
    # An ALLOW's reason is shown to the user, never the model, so the answer's instructions reach the chair only as mail. The
    # batch carries the whole body on the PostToolUse of the very call it approved: no wake turn, no inbox call.
    def ruling(self, body="oc: approved. Post exit, counts and failure names to @VAL.", disposition="approve"):
        return db.record(self.log, self.store, frm="oc", to=["c1"], kind="answer", arc=ARC, body=body,
                         meta={"disposition": disposition})

    def idle_wakes(self):
        typed = []
        bridge.Waker(lambda chair, text: typed.append(text) or {}).pass_(self.store, self.log, "c1", ARC,
                                                                          idle=True, since=SEATED)
        return typed

    def test_an_approval_ruling_rides_the_nudge_batch_with_its_whole_body(self):
        for disposition in ("approve", "deny"):
            with self.subTest(disposition):
                ruling = self.ruling(f"oc: {disposition}. Then post the counts to @VAL.", disposition)
                got = self.room.posttool("c1")
                self.assertIn(f"[{ruling['id']} answer from oc]\noc: {disposition}. Then post the counts to @VAL.", got["nudge"])
                self.post_acked()

    def test_an_approval_ruling_is_read_only_when_the_next_hook_acks_it(self):
        ruling = self.ruling()
        got = self.room.posttool("c1")
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED)], [ruling["id"]])   # carried, not read
        self.assertEqual(self.events_of("delivered"), [])
        self.room.posttool("c1", emitted=got["batch"])                                                  # receipt evidence
        self.assertEqual(bridge.unread(self.store, "c1", SEATED), [])
        self.assertEqual(self.idle_wakes(), [])                                # acked: the idle chair is not woken for it

    def test_an_unacked_approval_ruling_still_wakes_the_idle_chair(self):
        """A hook timeout, a lost result, a deny at the deadline or a chair that was away: no ack, so the ruling stays mail."""
        ruling = self.ruling()
        self.room.posttool("c1")                                               # carried, and the result never confirmed
        self.assertEqual(self.idle_wakes(), ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])
        self.assertEqual([e["id"] for e in self.call("inbox", {})["structuredContent"]["events"]], [ruling["id"]])

    def test_an_approval_ruling_too_long_to_carry_stays_for_the_inbox(self):
        ruling = self.ruling("x" * (batches.CAP_CHARS + 1))
        got = self.room.posttool("c1")
        self.assertIn("mcp__room__inbox", got["nudge"])
        self.assertNotIn("batch", got)                                         # no batch: nothing pending, nothing to ack
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED)], [ruling["id"]])

    def events_of(self, name):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == name]

    def test_an_answer_to_a_question_is_nudged(self):
        """Fable on oc#65 (oc g34 room:21618): every answer is nudged, approve/deny included since the batch carries the
        body. A busy chair that asked "D1: which table?" must see the `answered` mid-turn, not build on its guess until idle."""
        db.record(self.log, self.store, frm="oc", to=["c1"], kind="answer", arc=ARC, body="D1: use rooms",
                  meta={"disposition": "answered"})
        self.assertIn("ROOM: 1 answer waiting from oc", self.room.posttool("c1")["nudge"])

    def test_inbox_ack_stops_a_repeat_nudge(self):
        """A chair that has read an order in its inbox is never nudged for it again."""
        ev = self.order_for_c1()
        box = self.call("inbox", {})["structuredContent"]
        self.assertEqual(box["delivered"], [ev["id"]])
        self.assertIsNone(self.room.posttool("c1")["nudge"])
        again = self.call("inbox", {})["structuredContent"]                  # same page again: no second ack event
        self.assertEqual(again["delivered"], [])
        self.assertEqual(sum(1 for e in self.log.since(0) if (e["meta"] or {}).get("event") == "delivered"), 1)

    def test_enqueued_relay_priority_is_nudged(self):
        relay_file(self.arc, "inbox", "from_oc_to_c1_7.md", kind="priority", body="# Stop now")
        self.scanner.scan()
        bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED)
        self.assertIn("Stop now", self.room.posttool("c1")["nudge"])

    # ---------------- WAKE (contract v2 §6: idle only) ----------------
    # Tests of the gate itself send FYI says, so they take no bundling hold (the hold has its own tests below).
    def test_the_owners_room_wide_say_wakes_an_idle_chair_but_a_chairs_does_not_and_his_directed_say_wakes_only_its_chair(self):
        """G102: a cockpit broadcast (`to: room`, from jake) rings the bell; a chair's room-wide say and the owner's say to one chair do not."""
        typed = {"c1": [], "c2": []}
        wakers = {c: bridge.Waker(lambda chair, text: typed[chair].append(text) or {}) for c in typed}

        def sweep():
            for c, w in wakers.items():
                w.pass_(self.store, self.log, c, ARC, True, SEATED)
        db.record(self.log, self.store, frm="oc", to=["room"], kind="say", arc=ARC, body="chatter")
        sweep()
        self.assertEqual(typed, {"c1": [], "c2": []})
        db.record(self.log, self.store, frm="jake", to=["c1"], kind="say", arc=ARC, body="just you")
        sweep()
        self.assertEqual((len(typed["c1"]), len(typed["c2"])), (1, 0))
        db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc=ARC, body="TESTING BROADCAST")
        sweep()
        self.assertEqual((len(typed["c1"]), len(typed["c2"])), (2, 1))

    @mock.patch.object(bridge, "WAKE_FYI_HOLD_S", 0)
    def test_wake_only_when_idle_and_once_per_batch(self):
        typed = []
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {"chair": chair, "bytes": len(text)})
        self.call("say", {"to": "c1", "body": "wake up"}, chair="oc")
        waker.pass_(self.store, self.log, "c1", ARC, idle=False, since=SEATED)   # busy: never typed into
        self.assertEqual((typed, waker.outcome["c1"]), ([], "not_idle"))        # the Waker's own word for why it typed nothing (P19-93)
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)    # idle: the same mail, announced now
        self.assertEqual(waker.outcome["c1"], "typed")
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual((len(typed), waker.outcome["c1"]), (1, "unchanged_token"))
        self.call("say", {"to": "c1", "body": "again"}, chair="oc")
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(len(typed), 2)
        woke = [e["meta"]["event"] for e in self.log.since(0) if e["kind"] == "system"]
        self.assertEqual(woke, ["woke", "woke"])                              # never `delivered`

    def test_wake_gate_skips_unchanged_and_room_only_but_rechecks_direct_republish(self):
        typed = []
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {})
        with mock.patch.object(bridge, "unread", wraps=bridge.unread) as scanned:
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            self.assertEqual(scanned.call_count, 1)
            room_mail = db.record(self.log, self.store, frm="oc", to=["room"], kind="say", arc=ARC, body="all")
            self.assertIn(room_mail["id"], [e["id"] for e in bridge.unread(self.store, "c1", SEATED)])
            scanned.reset_mock()
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            self.assertEqual((scanned.call_count, len(typed)), (1, 0))   # a chair's room-wide say is scanned, never woken (G102)
            scanned.reset_mock()
            direct = self.order_for_c1("direct")
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            self.assertEqual((scanned.call_count, len(typed)), (1, 1))
            self.store.upsert_event(dict(direct, body="republished"))
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            self.assertEqual((scanned.call_count, len(typed)), (2, 1))

    def test_wake_gate_invalidates_on_busy_and_retries_failed_injection(self):
        calls = []
        def inject(chair, text):
            calls.append(text)
            if len(calls) == 1:
                raise RuntimeError("inject failed")
            return {}
        waker = bridge.Waker(inject)
        with mock.patch.object(bridge, "unread", wraps=bridge.unread) as scanned:
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            waker.pass_(self.store, self.log, "c1", ARC, False, SEATED)
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            self.assertEqual(scanned.call_count, 2)            # quiet-busy -> eligible scans even with no new revision
            self.order_for_c1("pending while busy")
            waker.pass_(self.store, self.log, "c1", ARC, False, SEATED)
            with self.assertRaisesRegex(RuntimeError, "inject failed"):
                waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            self.assertEqual((scanned.call_count, len(calls)), (4, 2))
            self.assertEqual(len(self.store.bucket(("event", "woke"))), 1)

    @mock.patch.object(bridge, "WAKE_FYI_HOLD_S", 0)
    def test_wake_gate_rechecks_role_transfer_carry_and_generation(self):
        old_cfg = roomconfig.freeze(roomconfig.RoomConfig(chairs={"c1": roomconfig.Chair("codex", arc=ARC)}))
        self.addCleanup(roomconfig.freeze, old_cfg)
        role_mail = db.record(self.log, self.store, frm="oc", to=["@ENG"], kind="say", arc=ARC, body="role")
        old_mail = self.order_for_c1("before seating")
        self.store.events[old_mail["id"]]["ts"] = "2026-09-21T12:00:00Z"
        typed = []
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {})
        with mock.patch.object(bridge, "unread", wraps=bridge.unread) as scanned:
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED, generation=1)
            self.assertEqual((scanned.call_count, typed), (1, []))
            roomconfig.freeze(roomconfig.RoomConfig(chairs={"c1": roomconfig.Chair("codex", roles=("ENG",), arc=ARC)}))
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED, generation=1)
            self.assertEqual((scanned.call_count, len(typed)), (2, 1))
            self.assertIn(role_mail["id"], self.store.bucket(("event", "woke"))[-1]["refs"])
            db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body="sealed",
                      meta={"event": "carry_over", "chair": "c1", "migration_id": "M1", "generation": 1,
                            "ids": [old_mail["id"]], "carry_from": SEATED})
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED, generation=1)
            self.assertEqual((scanned.call_count, len(typed)), (3, 2))
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED, generation=2)
            self.assertEqual(scanned.call_count, 4)             # a successor never inherits the prior token

    def test_wake_gate_keeps_the_revision_sampled_before_unread(self):
        waker = bridge.Waker(lambda chair, text: {})
        actual = bridge.unread
        calls = []
        def arriving(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                self.order_for_c1("arrived during scan")
            return actual(*args, **kwargs)
        with mock.patch.object(bridge, "unread", side_effect=arriving):
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
            waker.pass_(self.store, self.log, "c1", ARC, True, SEATED)
        self.assertEqual(len(calls), 2)                          # next pass sees the advanced mail revision

    # ---------------- BUNDLED WAKES (owner room:130514, oc note room:130691) ----------------
    T = datetime(2026, 9, 23, 11, 0, tzinfo=timezone.utc).timestamp()

    def mail_at(self, offset, frm="oc", kind="say", body="fyi"):
        ev = db.record(self.log, self.store, frm=frm, to=["c1"], kind=kind, arc=ARC, body=body)
        self.store.events[ev["id"]]["ts"] = datetime.fromtimestamp(self.T + offset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return ev

    def bundler(self):
        self.now, typed = [self.T], []
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {}, clock=lambda: self.now[0])
        return waker, typed, lambda at, idle=True: (self.now.__setitem__(0, self.T + at),
                                                   waker.pass_(self.store, self.log, "c1", ARC, idle=idle, since=SEATED))

    def test_fyi_only_mail_is_held_until_its_oldest_item_is_due_then_one_wake_covers_it_all(self):
        waker, typed, at = self.bundler()
        self.mail_at(0)
        at(10)
        self.mail_at(20, frm="val", kind="report")
        at(29)
        self.assertEqual(typed, [])
        at(30)
        self.assertEqual(typed, ["#room: 2 new, below. (Nothing below? Call mcp__room__inbox.)"])

    def test_urgent_mail_wakes_at_once_and_carries_the_held_fyis(self):
        waker, typed, at = self.bundler()
        fyi = self.mail_at(0)
        at(5)
        self.assertEqual(typed, [])
        answer = self.mail_at(6, kind="answer", body="oc: approved")
        at(6)
        self.assertEqual(typed, ["#room: 2 new, below. (Nothing below? Call mcp__room__inbox.)"])
        self.assertEqual(self.store.bucket(("event", "woke"))[-1]["refs"], sorted([fyi["id"], answer["id"]]))

    def test_each_urgent_kind_and_anything_from_the_owner_wakes_at_once(self):
        for frm, kind in (("oc", "ask"), ("oc", "answer"), ("oc", "order"), ("oc", "correction"), ("jake", "say")):
            with self.subTest(frm=frm, kind=kind):
                waker, typed, at = self.bundler()
                self.mail_at(0, frm=frm, kind=kind)
                at(1)
                self.assertEqual(typed, ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])

    def test_held_mail_is_not_rescanned_until_it_comes_due(self):
        waker, typed, at = self.bundler()
        self.mail_at(0)
        with mock.patch.object(bridge, "unread", wraps=bridge.unread) as scanned:
            at(5)
            at(15)
            self.assertEqual((scanned.call_count, typed), (1, []))
            at(30)
            self.assertEqual((scanned.call_count, len(typed)), (2, 1))

    def test_a_chair_busy_past_the_due_time_is_woken_once_when_idle(self):
        waker, typed, at = self.bundler()
        self.mail_at(0)
        at(5)
        at(40, idle=False)
        self.assertEqual(typed, [])
        at(41)
        at(42)
        self.assertEqual(typed, ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])

    def test_held_mail_survives_a_restart(self):
        waker, typed, at = self.bundler()
        self.mail_at(0)
        at(5)
        restarted = bridge.Waker(lambda chair, text: typed.append(text) or {}, clock=lambda: self.T + 30)
        restarted.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed, ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])

    # ---------------- THE OCCUPANT'S CUTOFF: nothing older reaches the wake or the inbox (oc _202) ----------------
    def spawned(self, action, ts, sid="S1"):
        ev = db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC, body=f"{action} c1",
                       meta={"event": "spawn", "chair": "c1", "action": action, "session_id": sid})
        self.store.events[ev["id"]]["ts"] = ts
        return ev

    def aged(self, ev, ts):
        self.store.events[ev["id"]]["ts"] = ts
        return ev

    def test_the_occupant_arrives_at_its_spawn_and_a_resume_does_not_move_it(self):
        """c1, 9-23: spawned 11:04:07Z, resumed 13:10:09Z, and seating rewrote `recorded` to the resume."""
        self.spawned("spawn", "2026-09-23T11:04:07Z")
        self.spawned("resume", "2026-09-23T13:10:09Z")
        seated = {"session_id": "S1", "recorded": 1790169009.18}
        spawn_t = datetime(2026, 9, 23, 11, 4, 7, tzinfo=timezone.utc).timestamp()
        self.assertEqual(bridge.occupant_since(self.store, "c1", seated), spawn_t)
        # a NEW session is a new occupant: its own spawn, not the old one
        self.spawned("spawn", "2026-09-23T14:00:00Z", sid="S2")
        self.assertEqual(bridge.occupant_since(self.store, "c1", {"session_id": "S2", "recorded": 1.0}),
                         datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc).timestamp())
        # no spawn in the log: the seating's own time; not seated: None
        self.assertEqual(bridge.occupant_since(self.store, "c1", {"session_id": "S9", "recorded": 5.0}), 5.0)
        self.assertIsNone(bridge.occupant_since(self.store, "c1", None))

    def test_the_first_wake_counts_only_the_occupants_mail(self):
        """c1's first wake on 9-23 said "19 new": 16 were the arc's backlog from before it was spawned."""
        typed = []
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {"chair": chair})
        self.aged(self.order_for_c1("old STOP WORK"), "2026-09-21T12:14:00Z")
        self.aged(db.record(self.log, self.store, frm="jake", to=["c1"], kind="say", arc=ARC, body="old hello"),
                  "2026-09-23T10:47:26Z")
        self.aged(self.order_for_c1("fresh"), "2026-09-23T11:10:00Z")
        since = datetime(2026, 9, 23, 11, 4, 7, tzinfo=timezone.utc).timestamp()
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=since)
        self.assertEqual(typed, ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=None)     # no cutoff: no mail, never all of it
        self.assertEqual(len(typed), 1)

    def test_a_restart_never_announces_the_same_mail_again(self):
        """cc1's 13:27 restart: a fresh Waker woke c1 "for 32 new", 30 of them already announced and read."""
        typed = []
        inject = lambda chair, text: typed.append(text) or {"chair": chair}
        self.order_for_c1("one")
        bridge.Waker(inject).pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        restarted = bridge.Waker(inject)                                      # empty memory, same room log
        restarted.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(len(typed), 1)
        self.order_for_c1("two")
        restarted.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed[-1], "#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)")

    @mock.patch.object(bridge, "WAKE_FYI_HOLD_S", 0)
    def test_mail_the_chair_was_handed_never_wakes_it_again(self):
        """c1's twelfth turn on 9-23 re-announced `room:24`-`88`, which it had read in turns 1-11."""
        typed = []
        read = self.order_for_c1("read already")
        bridge.deliver(self.store, self.log, "c1", ARC, [read["id"]], "inbox")
        fresh = self.call("say", {"to": "c1", "body": "not yet"}, chair="oc")
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED)],
                         [e["id"] for e in self.room_events() if e["id"] != read["id"]])
        bridge.Waker(lambda chair, text: typed.append(text) or {}).pass_(self.store, self.log, "c1", ARC,
                                                                          idle=True, since=SEATED)
        self.assertEqual(typed, ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])
        self.assertTrue(fresh)

    def test_nudged_and_read_does_not_wake_but_nudged_and_unread_does(self):
        """oc g33 room:21325: a nudge is a one-line summary, not a read. Mail the chair was nudged about and then
        READ never wakes it; mail it was nudged about and left unread wakes it once, when it is idle."""
        typed = []
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {})
        self.order_for_c1("OBS3-ORDER")
        self.assertIn("OBS3-ORDER", self.room.posttool("c1")["nudge"])       # nudged mid-turn...
        self.call("inbox", {})                                                 # ...and read in the same turn
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed, [])
        self.order_for_c1("IGNORED-ORDER")
        self.assertIn("IGNORED-ORDER", self.room.posttool("c1")["nudge"])    # nudged, never read
        waker.pass_(self.store, self.log, "c1", ARC, idle=False, since=SEATED)
        self.assertEqual(typed, [])                                            # busy: no wake
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed, ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])   # idle: once

    def test_a_predecessors_acks_never_spend_its_successors_mail(self):
        """oc#172, 9-29: The owner's message landed after the successor spawned, the outgoing occupant's wake read it, and the
        successor was never handed it, because an ack was keyed by chair. An ack now counts only for its own generation."""
        typed = []
        owner_msg = db.record(self.log, self.store, frm="jake", to=["c1"], kind="say", arc=ARC, body="taller")
        self.assertIn("1 say waiting", batches.make(self.store, self.log, "c1", ARC, SEATED, 1, "S1", "nudge")["text"])
        bridge.deliver(self.store, self.log, "c1", ARC, [owner_msg["id"]], "inbox", generation=1)
        self.assertEqual(bridge.unread(self.store, "c1", SEATED, generation=1), [])          # g1 read it
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED, generation=2)], [owner_msg["id"]])
        bridge.Waker(lambda chair, text: typed.append(text) or {}).pass_(self.store, self.log, "c1", ARC, idle=True,
                                                                          since=SEATED, generation=2)
        self.assertEqual(typed, ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])           # g2 is woken for it
        got = batches.make(self.store, self.log, "c1", ARC, SEATED, 2, "S1", "nudge")
        self.assertIn("1 say waiting", got["text"])
        self.assertTrue(batches.ack(self.store, self.log, "c1", ARC, 2, "S1", got["batch_id"]))
        self.assertIsNone(batches.make(self.store, self.log, "c1", ARC, SEATED, 2, "S1", "nudge"))    # acked: never again
        self.assertEqual(bridge.deliver(self.store, self.log, "c1", ARC, [owner_msg["id"]], "inbox", generation=2), [])   # the ack read it
        self.assertEqual(bridge.unread(self.store, "c1", SEATED, generation=2), [])           # and g2 read it once

    def test_an_unstamped_ack_still_counts_for_every_generation(self):
        """Acks written before this stamp existed, and an unwired caller with no generation, keep their old meaning."""
        old = db.record(self.log, self.store, frm="jake", to=["c1"], kind="say", arc=ARC, body="old")
        bridge.deliver(self.store, self.log, "c1", ARC, [old["id"]], "inbox")
        self.assertEqual(bridge.unread(self.store, "c1", SEATED, generation=5), [])
        later = db.record(self.log, self.store, frm="jake", to=["c1"], kind="say", arc=ARC, body="later")
        bridge.deliver(self.store, self.log, "c1", ARC, [later["id"]], "inbox", generation=1)
        self.assertEqual(bridge.unread(self.store, "c1", SEATED), [])                          # unwired: old behaviour

    def test_an_order_the_nudge_announced_is_still_served_by_the_inbox(self):
        """Row 6, 9-23: inbox(limit 10) paged past a new order among old says; the SAME call's PostToolUse nudge
        acked it; the inbox then never served its body. A nudge is a one-line summary, not a read."""
        for n in range(10):
            self.call("say", {"to": "c1", "body": f"old {n}"}, chair="oc")
        order = self.order_for_c1("OBS6 SETUP: the body the chair must read")
        self.assertIn("OBS6", self.room.posttool("c1")["nudge"])                  # carried in a batch, never acked
        box = self.call("inbox", {"limit": 3})["structuredContent"]
        self.assertEqual(box["events"][0]["id"], order["id"])                      # served first, in full
        self.assertIn("the body the chair must read", box["events"][0]["body"])
        self.assertNotIn("OBS6", self.room.posttool("c1")["nudge"] or "")          # the read order is never carried again
        # ...and once the inbox has served it, it is READ: never served again (c1, 11:33: nudged orders came
        # back on every page, because a read deduped against the nudge's ack and was never recorded)
        for _ in range(5):
            later = self.call("inbox", {"limit": 3})["structuredContent"]["events"]
            self.assertNotIn(order["id"], [e["id"] for e in later])
        self.assertEqual(bridge.unread(self.store, "c1", SEATED), [])

    def test_orders_come_first_under_a_small_limit(self):
        for n in range(4):
            self.call("say", {"to": "c1", "body": f"say {n}"}, chair="oc")
        order = self.order_for_c1("act now")
        box = self.call("inbox", {"limit": 3})["structuredContent"]
        self.assertEqual([e["id"] for e in box["events"]][0], order["id"])
        self.assertEqual([e["body"] for e in box["events"][1:]], ["say 0", "say 1"])   # the rest, oldest-first
        self.assertTrue(box["more"])

    def test_limit_one_serves_the_order_whichever_came_first(self):
        """cc1 `_96`: under limit 1 the order leads. Only the NEWER-order case tells orders-first from
        oldest-first, so both are here."""
        say = self.call("say", {"to": "c1", "body": "older say"}, chair="oc")["structuredContent"]
        order = self.order_for_c1("newer order")
        box = self.call("inbox", {"limit": 1})["structuredContent"]
        self.assertEqual(([e["id"] for e in box["events"]], box["more"]), ([order["id"]], True))
        self.assertEqual([e["id"] for e in self.call("inbox", {"limit": 1})["structuredContent"]["events"]], [say["id"]])
        older = self.order_for_c1("an order first")
        self.call("say", {"to": "c1", "body": "a say after it"}, chair="oc")
        self.assertEqual([e["id"] for e in self.call("inbox", {"limit": 1})["structuredContent"]["events"]], [older["id"]])

    def test_doorbell_notices_never_reach_a_room_chair(self):
        """Relay apparatus: a false 'stuck knock' notice woke c1 five times on 9-23."""
        p = relay_file(self.arc, "inbox", "from_doorbell_to_all_011.md", kind="failure", body="# Doorbell found a stuck Codex knock",
                       written="2026-09-23 11:18:03 ET   [WH clock]")
        self.scanner.scan()
        self.assertEqual(bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED), [])
        self.assertEqual(bridge.unread(self.store, "c1", SEATED), [])
        self.assertTrue((self.arc / "inbox" / "from_doorbell_to_all_011.md.c1.read").exists(), "read for the chair")
        self.assertTrue(p.exists(), "a broadcast never moves")
        typed = []
        bridge.Waker(lambda chair, text: typed.append(text) or {}).pass_(self.store, self.log, "c1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed, [])

    def test_mail_to_the_room_is_served_but_does_not_wake(self):
        """The inbox always served mail to `room`; whether it spends a turn is the configured wake field."""
        ev = self.call("say", {"to": "room", "body": "everyone"}, chair="oc")["structuredContent"]
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED)], [ev["id"]])
        typed = []
        bridge.Waker(lambda chair, text: typed.append(text) or {}).pass_(self.store, self.log, "c1", ARC,
                                                                          idle=True, since=SEATED)
        self.assertEqual(typed, [])

    def test_unread_is_keyed_by_id_so_a_moved_seq_hides_nothing(self):
        """A restart replays the room log at seqs below every relay event: room:92 sat at seq 92 while c1's
        cursor was 3041. Unread mail must not care where its seq landed."""
        ev = self.order_for_c1("replayed low")
        self.store.events[ev["id"]]["seq"] = 1
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED)], [ev["id"]])

    def test_the_inbox_starts_at_the_occupant_and_history_stays_in_the_log(self):
        self.aged(self.order_for_c1("old STOP WORK"), "2026-09-21T12:14:00Z")
        fresh = self.aged(self.order_for_c1("fresh"), "2026-09-23T11:10:00Z")
        self.room.since_of = lambda chair: datetime(2026, 9, 23, 11, 4, 7, tzinfo=timezone.utc).timestamp()
        box = self.call("inbox", {})["structuredContent"]
        self.assertEqual([e["id"] for e in box["events"]], [fresh["id"]])
        self.assertEqual(box["delivered"], [fresh["id"]])                    # only what it showed is acked
        hist = self.call("log", {"q": "STOP WORK"})["structuredContent"]["events"]
        self.assertEqual(len(hist), 1)                                        # history is still readable

    def test_the_inbox_serves_what_the_wake_named_whatever_its_seq(self):
        """Item 0, 9-23: a restart replayed room:92/93 at seqs 92/93, the wake named them by id, and c1's
        inbox(since=3041) could not serve them. The inbox and the wake now read the same unread list."""
        typed = []
        ev = self.order_for_c1("replayed low")
        self.store.events[ev["id"]]["seq"] = 1                                # below any cursor a chair holds
        bridge.Waker(lambda chair, text: typed.append(text) or {}).pass_(self.store, self.log, "c1", ARC,
                                                                          idle=True, since=SEATED)
        woke = [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == "woke"][-1]["refs"]
        box = self.call("inbox", {})["structuredContent"]
        self.assertEqual([e["id"] for e in box["events"]], woke)

    def test_the_inbox_acks_everything_it_returns_not_only_orders(self):
        say = self.call("say", {"to": "c1", "body": "fyi"}, chair="oc")["structuredContent"]
        order = self.order_for_c1("act")
        box = self.call("inbox", {})["structuredContent"]
        self.assertEqual(sorted(box["delivered"]), sorted([say["id"], order["id"]]))
        self.assertEqual(self.call("inbox", {})["structuredContent"]["events"], [])
        self.assertEqual(bridge.unread(self.store, "c1", SEATED), [])

    def test_the_inbox_pages_by_limit_and_says_more(self):
        for n in range(3):
            self.call("say", {"to": "c1", "body": f"m{n}"}, chair="oc")
        first = self.call("inbox", {"limit": 2})["structuredContent"]
        self.assertEqual(([e["body"] for e in first["events"]], first["more"]), (["m0", "m1"], True))
        rest = self.call("inbox", {"limit": 2})["structuredContent"]
        self.assertEqual(([e["body"] for e in rest["events"]], rest["more"]), (["m2"], False))

    def boot(self, frm="cc2", released=True):
        say = db.record(self.log, self.store, frm=frm, to=["room"], kind="say", arc=ARC, body="booted tsar 5 abc")
        if released:        # what occupancy.boot_ack records when the ack released the fence
            db.record(self.log, self.store, frm="room", to=[frm], kind="system", arc=ARC, body=f"{frm} booted",
                      meta={"event": "booted", "chair": frm, "ack": say["id"]})
        return say

    def test_a_released_boot_ack_is_nobodys_mail_and_a_refused_one_still_goes_out(self):
        """oc#111 item 3 (room:61049): the ack that released its fence stays in the log and off every inbox."""
        ok, refused = self.boot(), self.boot(frm="cc3", released=False)
        other = db.record(self.log, self.store, frm="cc2", to=["room"], kind="say", arc=ARC, body="cc2 is on it")
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", SEATED)], [refused["id"], other["id"]])
        self.assertIn(ok["id"], [e["id"] for e in self.log.since(0)])

    def test_a_waiting_ack_never_reads_the_booted_bucket(self):
        """oc 62535: unread runs per chair per tick, and the booted bucket grows with every boot; the fold answers."""
        ok, refused = self.boot(), self.boot(frm="cc3", released=False)
        read, bucket = [], self.store.bucket
        with mock.patch.object(self.store, "bucket", side_effect=lambda *k: read.extend(k) or bucket(*k)):
            got = [e["id"] for e in bridge.unread(self.store, "c1", SEATED)]
        self.assertEqual(got, [refused["id"]], f"{ok['id']} stays hidden")
        self.assertNotIn(("event", "booted"), read)

    def test_an_order_sent_while_the_chair_was_dead_survives_its_resume(self):
        """The latent half: with `recorded` as the cutoff, settle would ack this as pre-seating at the resume."""
        self.spawned("spawn", "2026-09-23T11:04:07Z")
        self.spawned("resume", "2026-09-23T13:10:09Z")
        dead_time = self.aged(self.order_for_c1("while you were down"), "2026-09-23T13:05:00Z")
        since = bridge.occupant_since(self.store, "c1", {"session_id": "S1", "recorded": 1790169009.18})
        self.assertEqual(bridge.settle(self.store, self.log, "c1", ARC, since), [])
        self.assertIn("while you were down", self.room.posttool("c1")["nudge"])
        self.assertEqual(dead_time["kind"], "order")



class Route(Base):
    """POST /api/chair/posttool through the real server, with good and bad chair tokens."""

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

    def post(self, body, chair="c1", token=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/chair/posttool", data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "X-Room-Chair": chair,
                                                             "Authorization": f"Bearer {self.tok if token is None else token}"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_good_token_gets_the_nudge_then_null(self):
        self.order_for_c1()
        seen = []
        self.room.on_post = lambda chair, tid, name: seen.append((chair, tid, name))
        st, out = self.post({"tool_name": "Bash", "tool_use_id": "t1", "session_id": "s"})
        self.assertEqual(seen, [("c1", "t1", "Bash")])                        # the route passes the id through
        self.assertEqual(st, 200)
        self.assertIn("1 order waiting", out["nudge"])
        self.assertEqual(self.post({"session_id": "s"})[1]["batch"], out["batch"])    # no `emitted`: nothing acked, the same batch
        self.assertEqual(self.post({"session_id": "s", "emitted": out["batch"]})[1], {"nudge": None})

    def test_bad_token_wrong_chair_and_unknown_key_are_refused(self):
        self.assertEqual(self.post({}, token="nope")[0], 403)
        self.assertEqual(self.post({}, chair="c2")[0], 403)
        st, out = self.post({"tool_name": "Bash", "bogus": 1})
        self.assertEqual(st, 400)
        self.assertIn("bogus", out["detail"])


class Hook(unittest.TestCase):
    """hook_posttooluse.py as the chair runs it: a subprocess, stdin in, stdout out."""
    HOOK = pathlib.Path(bridge.__file__).with_name("hook_posttooluse.py")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_hook(self, url="http://127.0.0.1:9/", env_extra=None):
        env = dict(os.environ, **hook_room.env(url, ROOM_CHAIR_DIR=str(self.dir)), **(env_extra or {}))
        r = subprocess.run([sys.executable, str(self.HOOK)], input='{"tool_name": "Bash"}', capture_output=True,
                           text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_a_room_dying_mid_answer_still_gets_the_line_and_exit_0(self):
        # occ F3: a half-dead room (IncompleteRead) must not become a traceback in front of the chair
        class Half(hook_room.Proving):
            def real(self, body):
                self.send_response(200); self.send_header("Content-Length", "500"); self.end_headers()
                self.wfile.write(b'{"nudge": ')                                # then hang up mid-body
                self.close_connection = True
        out = self.run_hook(url=hook_room.serve(self, Half) + "/")
        self.assertIn("orders are safe in room.db", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    def test_a_malformed_answer_is_not_called_unreachable(self):
        # occ F2
        class Bad(hook_room.Proving):
            def real(self, body):
                self.reply(200, b"<p>")
        out = self.run_hook(url=hook_room.serve(self, Bad) + "/")
        self.assertIn("a call to the room failed (protocol, NotJSON)", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    def test_garbage_stdin_and_a_garbage_stamp_still_exit_0(self):
        # occ F1: "always exits 0" was false for a non-dict stdin or stamp
        (self.dir / "posttool_stamp.json").write_text("[1, 2]", encoding="utf-8")
        env = dict(os.environ, **hook_room.env("http://127.0.0.1:9/", ROOM_CHAIR_DIR=str(self.dir)))
        r = subprocess.run([sys.executable, str(self.HOOK)], input="[]", capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def backdate(self, **seconds):
        stamp = self.dir / "posttool_stamp.json"
        st = json.loads(stamp.read_text(encoding="utf-8"))
        for key, s in seconds.items():
            st[key] -= s
        stamp.write_text(json.dumps(st), encoding="utf-8")

    def answering_room(self):
        """A loopback room that answers the next POST with no orders; -> (url, server)."""
        class Ok(hook_room.Proving):
            def real(self, body):
                self.reply(200, b'{"nudge":null}')
        return hook_room.serve(self, Ok) + "/"

    def test_one_failed_call_says_failed_once_per_ten_minutes_and_unreachable_only_after_a_minute(self):
        first = json.loads(self.run_hook())["hookSpecificOutput"]
        self.assertEqual(first["hookEventName"], "PostToolUse")
        self.assertRegex(first["additionalContext"], r"^ROOM: a call to the room failed \((?:errno=\d+|reason=\w+)\); orders are safe in room\.db$")
        self.assertEqual(self.run_hook(), "")                                # rate-limited: silent now
        self.backdate(down_since=61)                                         # failing for over a minute: worse news is not held back
        self.assertRegex(json.loads(self.run_hook())["hookSpecificOutput"]["additionalContext"],
                         r"^ROOM: unreachable since \d\d:\d\d \((?:errno=\d+|reason=\w+)\); your orders wait in room\.db$")
        self.assertEqual(self.run_hook(), "")
        self.backdate(last_said=601)                                         # ten minutes later
        self.assertIn("unreachable since", self.run_hook())

    def test_a_timeout_is_worded_as_one_timed_out_call(self):
        import io, contextlib
        with mock.patch.dict(os.environ, ROOM_CHAIR_DIR=str(self.dir)), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            hook_posttooluse.failed("c1", err="TimeoutError", timed_out=True)
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"],
                         "ROOM: a call to the room timed out; orders are safe in room.db")

    def test_a_success_between_failures_does_not_reopen_the_quiet(self):
        self.assertIn("failed", self.run_hook())
        self.assertEqual(self.run_hook(url=self.answering_room()), "")       # back up: nothing to say
        stamp = json.loads((self.dir / "posttool_stamp.json").read_text(encoding="utf-8"))
        self.assertNotIn("down_since", stamp)                                # the outage is over...
        self.assertIn("last_said", stamp)                                    # ...the quiet is not
        self.assertEqual(self.run_hook(), "")                                # fail, ok, fail: no second line inside the quiet

    def test_every_failure_leaves_a_line_in_a_capped_log_that_a_success_keeps(self):
        for _ in range(3):
            self.run_hook()
        self.run_hook(url=self.answering_room())
        log = self.dir / "posttool_failures.log"
        rows = [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 3)
        self.assertRegex(rows[0][0], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertTrue(rows[0][1].startswith("ConnectionRefusedError"))
        self.assertTrue(rows[0][2].isdigit())
        self.assertRegex(rows[0][3], r"^(?:errno=\d+|reason=\w+)$")
        log.write_text("\n".join(f"old{i}\tX\t1" for i in range(25)) + "\n", encoding="utf-8")
        self.run_hook()
        kept = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual((len(kept), kept[0].split("\t")[0]), (hook_posttooluse.LOG_MAX, "old6"))

    def refusing_room(self, code):
        """A loopback room that answers the next POST with an HTTP error status; -> url."""
        class No(hook_room.Proving):
            def real(self, body):
                self.reply(code, b"")
        return hook_room.serve(self, No) + "/"

    def test_a_refusal_from_a_live_room_is_never_called_unreachable(self):
        url = self.refusing_room(403)
        first = json.loads(self.run_hook(url=url))["hookSpecificOutput"]["additionalContext"]
        self.assertRegex(first, r"^ROOM: the room refused a call \(HTTP 403\) since \d\d:\d\d; your orders wait in room\.db$")
        self.backdate(down_since=61, last_said=601)                          # a minute of refusals, the quiet over: still not unreachable
        again = json.loads(self.run_hook(url=url))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("refused a call (HTTP 403)", again)
        self.assertNotIn("unreachable", again)
        row = (self.dir / "posttool_failures.log").read_text(encoding="utf-8").splitlines()[0].split("\t")
        self.assertEqual(row[1], "HTTPError(HTTP 403)")

    def test_an_address_that_is_not_the_room_is_named_not_called_unreachable(self):
        out = json.loads(self.run_hook(url="http://example.com/"))["hookSpecificOutput"]["additionalContext"]
        self.assertRegex(out, r"^ROOM: ROOM_URL is not the room's address since \d\d:\d\d; your orders wait in room\.db$")
        self.assertIn("BadRoomURL(bad ROOM_URL)", (self.dir / "posttool_failures.log").read_text(encoding="utf-8"))

    def test_a_failures_log_that_is_not_utf8_still_takes_the_next_line(self):
        log = self.dir / "posttool_failures.log"
        log.write_bytes(b"\xff\xfe not utf-8 \x80\n")
        self.assertIn("ROOM:", self.run_hook())                              # exit 0 and the line still goes out
        self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 2)

    # orch#241 C (D11): the line and the log name a structured category, a broken answer or a hook fault is never "unreachable".
    def in_process(self, url="http://127.0.0.1:9/", token="SECRETTOKEN"):
        """Run hook_posttooluse.main() in this process with the chair's env; -> its stdout line, or ''."""
        import io, contextlib
        env = dict(hook_room.env(url, ROOM_CHAIR_TOKEN=token), ROOM_CHAIR_DIR=str(self.dir))
        with mock.patch.dict(os.environ, env), mock.patch("sys.stdin", io.StringIO("{}")), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            hook_posttooluse.main()
        return out.getvalue().strip()

    def rows(self):
        text = (self.dir / "posttool_failures.log").read_text(encoding="utf-8")
        return [line.split("\t") for line in text.splitlines()]

    def stamp(self):
        return json.loads((self.dir / "posttool_stamp.json").read_text(encoding="utf-8"))

    def test_the_category_is_built_from_fields_and_never_carries_a_message_url_or_token(self):
        import urllib.error
        refused = urllib.error.URLError(ConnectionRefusedError(10061, "refused http://127.0.0.1:1/?t=SECRET"))
        self.assertEqual(hook_posttooluse.category(refused), "errno=10061")
        self.assertEqual(hook_posttooluse.category(urllib.error.HTTPError("http://x/?t=SECRET", 403, "no", {}, None)), "http=403")
        self.assertEqual(hook_posttooluse.category(TimeoutError("timed out http://x/?t=SECRET")), "reason=TimeoutError")
        self.assertEqual(hook_posttooluse.category(urllib.error.URLError("http://x/?t=SECRET")), "reason=URLError")

    def test_neither_the_line_nor_the_log_names_the_url_or_the_token(self):
        line = self.in_process()
        self.assertIn("ROOM:", line)
        everything = line + (self.dir / "posttool_failures.log").read_text(encoding="utf-8")
        for secret in ("127.0.0.1", "SECRETTOKEN", "http"):
            self.assertNotIn(secret, everything)
        self.assertRegex(self.rows()[0][3], r"^(?:errno=\d+|reason=\w+)$")

    def test_hostile_exception_text_reaches_none_of_the_four_sinks(self):
        """The stdout line, stderr, the stamp and the capped log carry only class, errno and code, whatever an exception says."""
        import http.client, io, contextlib, urllib.error
        evil = "http://evil.example/?t=sk-SECRET123"
        call_error = hook_posttooluse.hook_batch.RoomCallError
        raises = (TypeError(evil), call_error("unsent", "x", cause=urllib.error.URLError(ConnectionRefusedError(10061, evil))),
                  call_error("maybe", "x", cause=http.client.IncompleteRead(evil.encode())), (403, evil.encode()))
        for i, exc in enumerate(raises):
            with self.subTest(type(exc).__name__):
                self.dir = pathlib.Path(self._tmp.name) / f"d{i}"                    # a fresh chair dir, so each case has its own sinks
                self.dir.mkdir()
                target = (mock.patch.object(hook_posttooluse.hook_batch, "emitted", side_effect=exc) if type(exc) is TypeError
                          else mock.patch.object(hook_posttooluse.hook_batch, "call", return_value=exc) if isinstance(exc, tuple)
                          else mock.patch.object(hook_posttooluse.hook_batch, "call", side_effect=exc))
                env = dict(hook_room.env("http://127.0.0.1:9", ROOM_CHAIR_TOKEN="sk-SECRET123"), ROOM_CHAIR_DIR=str(self.dir))
                with mock.patch.dict(os.environ, env), mock.patch("sys.stdin", io.StringIO("{}")), target, \
                        contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                    hook_posttooluse.main()
                sinks = out.getvalue() + err.getvalue() + (self.dir / "posttool_stamp.json").read_text(encoding="utf-8") \
                    + (self.dir / "posttool_failures.log").read_text(encoding="utf-8")
                self.assertIn("ROOM:", out.getvalue())
                for secret in ("evil.example", "SECRET123", "http://"):
                    self.assertNotIn(secret, sinks)

    def test_a_room_that_accepts_and_hangs_up_is_an_outage_not_a_protocol_fault(self):
        """RemoteDisconnected is both an OSError and a BadStatusLine: the socket clause must win (orch#241 F4)."""
        class Drop(hook_room.Proving):
            def real(self, body):
                self.close_connection = True                                     # read the request, answer nothing, close
        line = json.loads(self.in_process(url=hook_room.serve(self, Drop) + "/", token="t"))["hookSpecificOutput"]["additionalContext"]
        self.assertRegex(line, r"^ROOM: a call to the room failed \(reason=RemoteDisconnected\); orders are safe in room\.db$")
        self.assertNotIn("protocol", line)
        self.assertIn("down_since", self.stamp())                                # it starts an outage, which can age to unreachable
        self.assertEqual(self.rows()[0][3], "reason=RemoteDisconnected")

    def test_a_missing_env_is_a_hook_fault_that_never_ages_into_unreachable(self):
        first = json.loads(self.in_process(url=""))["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(first, "ROOM: the hook itself failed (reason=EnvMissing); the room may be fine")
        self.assertNotIn("down_since", self.stamp())
        self.backdate(last_said=601)                                              # the quiet over, a minute and more on
        again = json.loads(self.in_process(url=""))["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("unreachable", again)
        self.assertNotIn("down_since", self.stamp())

    def test_a_non_json_answer_logs_the_calls_own_time(self):
        class Bad(hook_room.Proving):
            def real(self, body):
                self.reply(200, b"<p>")
        with mock.patch.object(hook_posttooluse, "START", hook_posttooluse.time.monotonic() - 3600):      # the fallback would read an hour
            self.in_process(url=hook_room.serve(self, Bad) + "/", token="t")
        row = self.rows()[0]
        self.assertEqual(row[1], "NotJSON")
        self.assertLess(int(row[2]), 30000)

    def test_a_broken_answer_is_a_protocol_failure_and_never_an_outage(self):
        """A 200 cut short (http.client hands back the partial body without raising) is an answered-but-invalid reply: protocol, never
        an outage, the hook exits 0, it logs a diagnostic, and the batch stamp it holds is kept (S3a, revw2 819263)."""
        class Half(hook_room.Proving):
            def real(self, body):
                self.send_response(200); self.send_header("Content-Length", "500"); self.end_headers()
                self.wfile.write(b'{"nudge": ')
                self.close_connection = True
        (self.dir / "emitted.json").write_text(json.dumps({"batch": "batch-1"}), encoding="utf-8")
        line = self.in_process(url=hook_room.serve(self, Half) + "/", token="t")
        self.assertEqual(json.loads(line)["hookSpecificOutput"]["additionalContext"],
                         "ROOM: a call to the room failed (protocol, NotJSON); orders are safe in room.db")
        self.assertNotIn("down_since", self.stamp())
        row = self.rows()[0]
        self.assertEqual((row[1], row[3]), ("NotJSON", "reason=NotJSON"))
        self.assertEqual(json.loads((self.dir / "emitted.json").read_text(encoding="utf-8")), {"batch": "batch-1"})   # not acked, so re-sent
        self.backdate(last_said=601)
        self.in_process(url=hook_room.serve(self, Half) + "/", token="t")                  # a second broken answer: still no outage clock
        self.assertNotIn("down_since", self.stamp())

    def test_a_fault_in_the_hook_is_a_hook_error_that_never_sets_or_extends_down_since(self):
        with mock.patch.object(hook_posttooluse.hook_batch, "emitted", side_effect=TypeError("boom")):
            first = json.loads(self.in_process())["hookSpecificOutput"]["additionalContext"]
            self.assertEqual(first, "ROOM: the hook itself failed (reason=TypeError); the room may be fine")
            self.assertNotIn("down_since", self.stamp())
            self.backdate(last_said=601)                                    # the quiet over, a minute and more on: still the hook
            again = json.loads(self.in_process())["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("unreachable", again)
        self.assertNotIn("down_since", self.stamp())
        self.assertEqual(self.rows()[0][1], "HookError(TypeError)")
        self.assertNotIn("boom", again + (self.dir / "posttool_failures.log").read_text(encoding="utf-8"))

    def test_a_hook_fault_does_not_extend_a_real_outage(self):
        self.in_process()                                                    # a refused call: the outage starts
        down = self.stamp()["down_since"]
        self.backdate(last_said=601)
        with mock.patch.object(hook_posttooluse.hook_batch, "emitted", side_effect=TypeError("boom")):
            self.in_process()
        self.assertEqual(self.stamp()["down_since"], down)

    def test_elapsed_is_the_calls_own_time_with_the_process_start_only_as_the_fallback(self):
        with mock.patch.object(hook_posttooluse, "START", hook_posttooluse.time.monotonic() - 3600):
            self.in_process()                                                # a real refused call, the process "started" an hour ago
            with mock.patch.dict(os.environ, ROOM_CHAIR_DIR=str(self.dir)), mock.patch("sys.stderr"), mock.patch("sys.stdout"):
                hook_posttooluse.failed("c1", err="E")                      # no call time: the fallback
                hook_posttooluse.failed("c1", err="E", ms=7)
        first, fallback, explicit = (int(r[2]) for r in self.rows())
        self.assertLess(first, 30000)
        self.assertGreaterEqual(fallback, 3_600_000)
        self.assertEqual(explicit, 7)


class UnseatedChair(Base):
    """A seat oc adds, mails, and only then spawns. cc10, 9-26: seat_added 03:54:45Z, the order 03:54:51Z, spawn 04:01:54Z;
    the order was filed `pre-seating` and its relay copy moved to read\\, never delivered. The room owns a seat's mail from
    its `seat_added` to its `seat_removed`; the epoch's first spawn cuts back to the add for mail whose stored `to` names
    the chair (cxc2 room:33141, oc g50 room:33155)."""
    ADDED, SAID, SPAWNED = "2026-09-26T03:54:45Z", "2026-09-26T03:54:51Z", "2026-09-26T04:01:54Z"
    IN_WINDOW_ET = "2026-09-25 23:55:00 ET   [WH clock]"          # 03:55:00Z, between the add and the spawn

    def at(self, ev_id, ts):
        self.store.events[ev_id]["ts"] = ts
        return self.store.events[ev_id]

    def seat(self, event, chair, ts):
        ev = db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body=f"{event} {chair}",
                       meta={"event": event, "seat": chair, "by": "oc"})
        return self.at(ev["id"], ts)

    def spawn(self, chair, ts, sid="S1"):
        ev = db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=ARC, body=f"spawn {chair}",
                       meta={"event": "spawn", "chair": chair, "action": "spawn", "session_id": sid})
        self.at(ev["id"], ts)
        return bridge.occupant_since(self.store, chair, {"session_id": sid, "recorded": 0.0})

    def said(self, to, body, ts):
        return self.at(db.record(self.log, self.store, frm="oc", to=to, kind="say", arc=ARC, body=body)["id"], ts)

    def say_via_room(self, to, body, ts):
        out = self.call("say", {"to": to, "body": body})["structuredContent"]
        self.at(out["id"], ts)
        return out

    def served(self, chair, since):
        return [e["body"] for e in bridge.unread(self.store, chair, since)]

    def test_an_order_sent_between_the_add_and_the_spawn_reaches_the_first_occupant_once(self):
        self.seat("seat_added", "c2", self.ADDED)
        order = self.said(["c2", "c1"], "the P8 order", self.SAID)
        since = self.spawn("c2", self.SPAWNED)
        self.assertEqual(self.served("c2", since), ["the P8 order"])
        self.assertEqual(bridge.settle(self.store, self.log, "c2", ARC, since), [])     # never filed as history
        self.chairs.mint("c2")
        self.room.since_of = lambda chair: bridge.occupant_since(self.store, chair, {"session_id": "S1", "recorded": 0.0})
        first = self.call("inbox", {}, chair="c2")["structuredContent"]["events"]
        self.assertEqual([e["id"] for e in first], [order["id"]])
        self.assertEqual(self.call("inbox", {}, chair="c2")["structuredContent"]["events"], [])

    def test_a_relay_file_naming_the_chair_in_the_window_is_delivered(self):
        self.seat("seat_added", "c2", self.ADDED)
        relay_file(self.arc, "inbox", "from_zz_to_c2_3.md", body="relay order", written=self.IN_WINDOW_ET)
        self.scanner.scan()
        since = self.spawn("c2", self.SPAWNED)
        made = bridge.enqueue(self.store, self.log, "c2", ARC, self.root, seated_at=since)
        self.assertEqual([e["meta"]["source_file"] for e in made], [f"{ARC}/from_zz_to_c2_3.md"])

    def test_the_window_admits_only_mail_whose_stored_to_names_the_chair(self):
        self.seat("seat_added", "c2", self.ADDED)
        self.said(["c2"], "before the seat", "2026-09-26T03:50:00Z")
        self.said(["room"], "to everyone", self.SAID)
        p = relay_file(self.arc, "inbox", "from_oc_to_all_9.md", kind="priority",
                       body="a broadcast", written=self.IN_WINDOW_ET)
        sent = datetime(2026, 9, 26, 3, 55, tzinfo=timezone.utc).timestamp()
        os.utime(p, (sent, sent))
        self.scanner.scan()
        since = self.spawn("c2", self.SPAWNED)
        self.assertEqual(self.served("c2", since), [])
        self.assertEqual(bridge.enqueue(self.store, self.log, "c2", ARC, self.root,
                                        seated_at=since, occupant_at=since), [])
        self.assertTrue(p.with_name(p.name + ".c2.read").exists())
        self.assertEqual([e for e in self.room_events("c2") if e["kind"] == "order"], [])

    def test_the_walk_is_floored_and_the_named_window_still_serves_direct_mail_sent_to_room_too(self):
        self.seat("seat_added", "c2", self.ADDED)
        def sent(to, body, ts):                # `said` re-stamps the hot dict only; the walk's floor reads the fold's stamp
            with mock.patch("room.db.utc_now", return_value=ts):
                return db.record(self.log, self.store, frm="oc", to=to, kind="say", arc=ARC, body=body)

        old = sent(["room"], "before the seat", "2026-09-26T03:50:00Z")
        order = sent(["room", "c2"], "in the window", self.SAID)            # below `room`'s floor, inside c2's own
        since = self.spawn("c2", self.SPAWNED)
        with mock.patch.object(bridge, "_mail_for", wraps=bridge._mail_for) as walk:
            self.assertEqual(self.served("c2", since), ["in the window"])
        walked = [e["id"] for e in bridge._mail_for(*walk.call_args.args)]
        self.assertIn(order["id"], walked)
        self.assertNotIn(old["id"], walked, "history below the floor never reaches the predicate")

    def test_a_later_generation_cuts_at_its_own_spawn(self):
        self.seat("seat_added", "c2", self.ADDED)
        self.said(["c2"], "for the first occupant", self.SAID)
        self.spawn("c2", self.SPAWNED)
        self.assertEqual(self.served("c2", self.spawn("c2", "2026-09-26T05:00:00Z", sid="S2")), [])

    def test_a_seeded_chair_keeps_the_spawn_cutoff(self):
        """room.toml seeds it: no seat_added, so no epoch and today's cutoff."""
        self.said(["c3"], "pre-spawn", self.SAID)
        self.assertEqual(self.served("c3", self.spawn("c3", self.SPAWNED)), [])

    def test_a_say_to_an_added_unspawned_chair_writes_no_relay_file(self):
        self.seat("seat_added", "c2", self.ADDED)
        self.assertEqual(self.say_via_room(["c2"], "your order", self.SAID)["relayed"], [])
        self.assertEqual(os.listdir(self.arc / "inbox"), [])

    def test_a_seeded_unspawned_chair_still_gets_its_relay_copy(self):
        self.assertEqual(len(self.say_via_room(["c3"], "x", self.SAID)["relayed"]), 1)
        self.assertEqual(len(os.listdir(self.arc / "inbox")), 1)

    def test_a_removed_then_re_added_seat_starts_a_new_epoch_and_nothing_is_relayed(self):
        self.seat("seat_added", "c2", "2026-09-26T03:00:00Z")
        self.say_via_room(["c2"], "first epoch", "2026-09-26T03:00:06Z")
        self.seat("seat_removed", "c2", "2026-09-26T03:01:00Z")
        self.assertEqual(os.listdir(self.arc / "inbox"), [])                 # queued mail is never relayed on removal
        self.said(["c2"], "in the gap", "2026-09-26T03:02:00Z")
        self.seat("seat_added", "c2", "2026-09-26T03:03:00Z")
        self.say_via_room(["c2"], "second epoch", "2026-09-26T03:03:06Z")
        self.assertEqual(self.served("c2", self.spawn("c2", "2026-09-26T04:00:00Z")), ["second epoch"])
        self.assertEqual(os.listdir(self.arc / "inbox"), [])


class KeepFilter(unittest.TestCase):
    """orch#99 S2b (REV 599639 #3): mail_where's pre-filter answers is_mail_for's own question on (address, id, ts) alone. The
    named window is the bare chair's group only, never a role's or `room`'s; Floor.after, None, 0 and NO_CUTOFF as before."""

    def test_keep_is_exactly_is_mail_for_per_group_and_its_negation_below_the_floor(self):
        base = datetime(2026, 10, 22, 12, tzinfo=timezone.utc).timestamp()
        ts = lambda off: datetime.fromtimestamp(base + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        same = bridge.Floor(base)
        same.after = 50                                                         # a vacate at room:50, in the floor's own second
        floors = {"None": None, "zero": 0, "no cutoff": bridge.NO_CUTOFF, "floor": base, "after": same, "later": base + 100}
        windows = {"no window": None, "window": base - 100}
        rows = [(f"room:{n}", ts(off)) for n, off in ((40, -50), (49, 0), (50, 0), (51, 0), (60, 30), (70, 200))]
        rows += [("room:80", "not a time"), ("room:81", None)]
        for group, to in (("direct", ["c1"]), ("role", ["@ENG"]), ("room", ["room"])):
            for floor, since in floors.items():
                for window, named in windows.items():
                    for eid, stamp in rows:
                        with self.subTest(group=group, floor=floor, window=window, row=eid):
                            want = bridge.is_mail_for({"id": eid, "ts": stamp, "to": to}, "c1", since, named)
                            when = bridge.epoch_of({"ts": stamp})               # what mail_where hands keep
                            self.assertEqual(bridge._keep_for("c1", since, named, set())(to[0], eid, when), want)
                            self.assertEqual(bridge._keep_for("c1", since, named, set(), below=True)(to[0], eid, when), not want)
        early = ("room:40", base - 50)                                          # before the floor, inside the named window
        self.assertTrue(bridge._keep_for("c1", base, base - 100, set())("c1", *early))
        self.assertFalse(bridge._keep_for("c1", base, base - 100, set())("@ENG", *early))
        self.assertFalse(bridge._keep_for("c1", base, base - 100, set())("room", *early))
        self.assertEqual([bridge._keep_for("c1", same, None, set())("c1", f"room:{n}", base) for n in (49, 50, 51)],
                         [False, False, True])
        self.assertFalse(bridge._keep_for("c1", bridge.NO_CUTOFF, None, {"room:60"})("c1", "room:60", base + 30))  # delivered: never read


class EpochParse(unittest.TestCase):
    """P52-55: the canonical stamp takes fromisoformat; every value reads as strptime alone read it."""

    @staticmethod
    def by_strptime(ts):
        try:
            return datetime.strptime(ts or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except (TypeError, ValueError):
            return None

    def test_every_value_reads_as_strptime_read_it(self):
        read = ("2026-12-05T13:25:09Z", "1969-12-31T23:59:59Z", "2028-02-29T00:00:00Z",       # canonical
                "2026-12-05t13:25:09z", "2026-1-5T1:2:3Z", "2026-12- 5T13:25:09Z", "2026-12-05T13:25:0９Z")
        refused = ("2026-W49-6T13:25:09Z", "2026-12-05T24:00:00Z", "2026-12-05T13:25:09", "2026-12-05T13:25:09+00:00",
                   "2026-12-05T13:25:09.5Z", "2026-12-05 13:25:09Z", "20261205T132509Z", "2026-12-05",
                   "2026-02-30T00:00:00Z", "2026-12-05T13:25:60Z", "not a time", "", None, 7)
        for stamp in read + refused:
            with self.subTest(stamp=stamp):
                want = self.by_strptime(stamp)
                self.assertEqual(want is None, stamp in refused)
                self.assertEqual(bridge._epoch_of_ts.__wrapped__(stamp), want)

    def test_a_canonical_stamp_never_reaches_strptime(self):
        class NoStrptime(datetime):
            @classmethod
            def strptime(cls, *args):
                raise AssertionError("a canonical stamp reached strptime")

        with mock.patch.object(clock, "datetime", NoStrptime):
            got = bridge._epoch_of_ts.__wrapped__("2026-12-05T13:25:09Z")
        self.assertEqual(got, self.by_strptime("2026-12-05T13:25:09Z"))


class VacancyGap(Base):
    """oc#221, D3 (room:209831): an order sent after a seat's proven stop and before its fresh start was swept as `pre-seating`
    and never shown. The mail floor opens at the stop when the chair was EMPTY just before the new occupant, so the gap's
    mail reaches it once. Mail the old occupant left unread before its stop stays history (a named residual, P19-2)."""
    T = "2026-10-03T{}Z"

    def at(self, ev, hms):
        self.store.events[ev["id"]]["ts"] = self.T.format(hms)
        return self.store.events[ev["id"]]

    def spawn(self, sid, hms, chair="c1"):
        return self.at(db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=ARC, body=f"spawn {chair}",
                                 meta={"event": "spawn", "chair": chair, "action": "spawn", "session_id": sid}), hms)

    def event(self, name, hms, chair="c1"):
        return self.at(db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=ARC, body=f"{name} {chair}",
                                 meta={"event": name, "chair": chair}), hms)

    def say(self, body, hms, kind="order"):
        return self.at(db.record(self.log, self.store, frm="oc", to=["c1"], kind=kind, arc=ARC, body=body), hms)

    def floor(self, sid):
        return bridge.mail_floor(self.store, "c1", {"session_id": sid, "recorded": 0.0})

    def live(self, floor, generation=2):
        return [e["body"] for e in bridge.unread(self.store, "c1", floor, generation)]

    def d3(self):
        self.spawn("S1", "10:00:00")
        old = self.say("unread before the stop", "10:30:00")
        self.vacated = self.event("occupant_vacated", "11:00:00")
        gap = self.say("sent while it was down", "11:05:00")
        self.spawn("S2", "11:10:00")
        return old, gap

    def test_d3_an_order_sent_between_a_stop_and_a_fresh_start_is_held_woken_and_delivered_once(self):
        old, gap = self.d3()
        floor = self.floor("S2")
        self.assertEqual(float(floor), bridge.epoch_of(self.vacated))                          # the vacate, not the 11:10 spawn
        self.assertEqual(self.live(floor), ["sent while it was down"])                        # held; the pre-stop one is history
        self.assertEqual(bridge.settle(self.store, self.log, "c1", ARC, floor), [old["id"]])  # only history is swept
        self.assertEqual(self.live(floor), ["sent while it was down"])
        typed = []
        waker = bridge.Waker(lambda chair, text: typed.append(text) or {})
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=floor, generation=2, session="S2")
        waker.pass_(self.store, self.log, "c1", ARC, idle=True, since=floor, generation=2, session="S2")
        self.assertEqual(typed, ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])         # one wake
        self.room.since_of = lambda chair: floor
        first = self.call("inbox", {})["structuredContent"]["events"]
        self.assertEqual([e["id"] for e in first], [gap["id"]])
        self.assertEqual(self.call("inbox", {})["structuredContent"]["events"], [])             # once

    def test_the_old_cutoff_would_have_swept_it(self):
        _, gap = self.d3()
        since = bridge.occupant_since(self.store, "c1", {"session_id": "S2", "recorded": 0.0})
        self.assertEqual(self.live(since), [])
        self.assertIn(gap["id"], bridge.settle(self.store, self.log, "c1", ARC, since))

    def test_the_same_whole_second_is_settled_by_the_logs_order(self):
        self.spawn("S1", "10:00:00")
        before = self.say("history beside the vacate", "11:00:00")
        self.event("occupant_vacated", "11:00:00")
        gap = self.say("gap mail in the same second", "11:00:00")
        self.spawn("S2", "11:10:00")
        floor = self.floor("S2")
        self.assertEqual(self.live(floor), ["gap mail in the same second"])
        self.assertEqual(bridge.settle(self.store, self.log, "c1", ARC, floor), [before["id"]])
        self.assertNotEqual(before["id"], gap["id"])

    def test_the_vacate_the_gap_mail_and_the_fresh_spawn_in_one_second_still_order_by_the_log(self):
        self.spawn("S1", "10:00:00")
        before = self.say("history in the same second", "11:00:00")
        self.event("occupant_vacated", "11:00:00")
        self.say("gap mail", "11:00:00")
        self.spawn("S2", "11:00:00")
        floor = self.floor("S2")
        self.assertEqual(self.live(floor), ["gap mail"])
        self.assertEqual(bridge.settle(self.store, self.log, "c1", ARC, floor), [before["id"]])

    def test_a_handoff_successor_keeps_its_arrival(self):
        self.spawn("S0", "09:00:00")
        self.event("occupant_vacated", "09:30:00")
        self.spawn("S1", "10:00:00")
        self.say("read by S1 during its life", "10:30:00")
        arrival = self.spawn("S2", "11:00:00")                          # the successor spawns while S1 lives
        self.assertEqual(float(self.floor("S2")), bridge.epoch_of(arrival))
        self.assertEqual(self.live(self.floor("S2")), [])

    def test_a_resume_keeps_the_first_arrival(self):
        self.spawn("S1", "10:00:00")
        mid = self.say("sent during its life", "10:30:00")
        self.event("occupant_vacated", "11:00:00")
        self.spawn("S1", "11:10:00")                                    # the same session, resumed
        self.assertEqual(self.floor("S1"), bridge.occupant_since(self.store, "c1", {"session_id": "S1", "recorded": 0.0}))
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "c1", self.floor("S1"), 1)], [mid["id"]])

    def test_detached_without_a_vacate_keeps_the_old_cutoff(self):
        self.spawn("S1", "10:00:00")
        self.event("detached", "11:00:00")
        self.say("sent while it was dead", "11:05:00")
        self.spawn("S2", "11:10:00")
        self.assertEqual(self.live(self.floor("S2")), [])

    def test_a_spawn_between_the_vacate_and_the_fresh_start_keeps_the_arrival(self):
        self.spawn("S1", "10:00:00")
        self.event("occupant_vacated", "11:00:00")
        self.spawn("S9", "11:05:00")                                    # another session came up in the gap
        self.say("sent after S9 came up", "11:06:00")
        self.spawn("S2", "11:10:00")
        self.assertEqual(self.live(self.floor("S2")), [])

    def test_a_vacancy_longer_than_the_bound_gives_the_arrival_and_all_pre_arrival_mail_is_history(self):
        """A seat empty for days used to read everything sent to its role since the stop (a 12-day-old VAL backlog buried live asks)."""
        self.spawn("S1", "10:00:00")
        self.event("occupant_vacated", "11:00:00")
        old = self.say("sent long ago, while it was down", "11:05:00")
        recent = self.say("sent minutes before the arrival", "17:09:00")           # also history: the bound is on the vacancy
        arrival = self.spawn("S2", "17:10:01")                                     # 6 h 10 min after the vacate
        floor = self.floor("S2")
        self.assertEqual(float(floor), bridge.epoch_of(arrival))
        self.assertEqual(self.live(floor), [])
        self.assertEqual(sorted(bridge.settle(self.store, self.log, "c1", ARC, floor)), sorted([old["id"], recent["id"]]))

    def test_a_vacancy_up_to_the_bound_still_delivers_the_gap_mail(self):
        self.spawn("S1", "10:00:00")
        vacated = self.event("occupant_vacated", "11:00:00")
        self.say("sent while it was down", "11:05:00")
        self.spawn("S2", "17:00:00")                                               # exactly the bound
        floor = self.floor("S2")
        self.assertEqual(float(floor), bridge.epoch_of(vacated))
        self.assertEqual(self.live(floor), ["sent while it was down"])

    def seat_added(self, hms):
        return self.at(db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="seat_added c1",
                                 meta={"event": "seat_added", "seat": "c1"}), hms)

    def test_a_vacate_from_before_the_seats_latest_add_keeps_the_arrival(self):
        """oc#221 f-r F2: a re-added seat starts at its add (named_since), not at an old vacate."""
        self.spawn("S1", "10:00:00")
        self.event("occupant_vacated", "11:00:00")
        self.seat_added("11:07:00")
        self.say("sent before the re-add", "11:05:00")
        arrival = self.spawn("S2", "11:10:00")
        self.assertEqual(float(self.floor("S2")), bridge.epoch_of(arrival))

    def test_a_vacate_after_the_seats_add_still_opens_the_floor(self):
        self.seat_added("09:00:00")
        self.spawn("S1", "10:00:00")
        vacated = self.event("occupant_vacated", "11:00:00")
        self.say("gap", "11:05:00")
        self.spawn("S2", "11:10:00")
        self.assertEqual(float(self.floor("S2")), bridge.epoch_of(vacated))

    def test_the_first_occupant_and_an_unseated_chair_are_unchanged(self):
        self.spawn("S1", "10:00:00")
        self.assertEqual(self.floor("S1"), bridge.occupant_since(self.store, "c1", {"session_id": "S1", "recorded": 0.0}))
        self.assertIsNone(bridge.mail_floor(self.store, "c1", None))
        self.assertEqual(bridge.mail_floor(self.store, "c1", {"session_id": "S7", "recorded": 5.0}), 5.0)

    def test_hook_and_native_make_a_batch_of_the_gap_mail(self):
        _, gap = self.d3()
        floor = self.floor("S2")
        got = batches.make(self.store, self.log, "c1", ARC, floor, 2, "S2", "wake")
        self.assertEqual(got["ids"], [gap["id"]])
        self.assertTrue(batches.ack(self.store, self.log, "c1", ARC, 2, "S2", got["batch_id"]))
        epoch = batches.fence(self.store, self.log, "c1", ARC, "native")
        batches.enable(self.store, self.log, "c1", ARC, "native", epoch)
        later = self.say("another one", "11:20:00")
        claim = batches.claim(self.store, self.log, "c1", ARC, floor, 2, "S2", "native", epoch)
        self.assertEqual(claim["ids"], [later["id"]])


if __name__ == "__main__":
    unittest.main()
