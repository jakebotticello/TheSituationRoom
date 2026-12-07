"""The ten-surface gap walk (oc `_168` table, `_396`, `_419`): BOTH halves of the carry-over, end to end, on a real room.db
and a real relay tree. A seat X is marked (`migrate.start`), undeclares, and mail reaches it by every surface while it is
in neither place; its room chair is then seated (the seal is inside `occupancy.spawn`), the bridge passes run, and X
reads its inbox over MCP as its own generation.

Asserted: every surface's item is served EXACTLY ONCE by logical origin; the doorbell's own notice is not; a late-scanned
file and a post-seal file arrive once each; `carry_over_consumed` fires only after the last read; the abort partitions
honestly, hands back only what the migration took, leaves a genuine read alone, and is idempotent under its id.

    python -m unittest room.tests.test_gap_walk
"""
import collections
import json

from room import bridge, config, db, mcp, migrate, roomconfig
from room.approve import Approvals
from room.occupancy import Occupancy, Principal
from room.roomconfig import Chair, RoomConfig
from room.rules import Rules
from room.seating import Seating
from room.store import Store
from room.tests import test_carry as tc
from room.tests.test_occupancy import FakeAdapter

X, ARC = tc.X, tc.ARC
CAPS = [{"name": "relay mail", "class": "persistent"}]


class Walk(tc.Base):
    def setUp(self):
        super().setUp()
        tmp = self.root.parent
        self.ws = tmp / "work"
        self.ws.mkdir()
        self.decls = tmp / "anchor_sessions.json"
        self.declare(X)
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.chairs.mint("c1", 1)                                   # c1 is a room chair; X is not, yet
        self.room_ = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.root)
        self.seating = Seating(tmp / "seating.json", chairs=(X, "c1"), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.a = FakeAdapter(self.ws)
        self.occ = Occupancy(self.seating, {X: self.a, "c1": self.a}, self.chairs, self.room_, clock=lambda: tc.SEALED,
                             stopper=lambda fn: fn(), relay_seated=migrate.relay_guard(self.seating, ARC, self.decls))
        self.room_.occupancy = self.occ
        self.room_.since_of = lambda address: self.occ.since_of(address, self.store)
        self.approvals = Approvals(self.room_, Rules(config.RULES))
        self.m = migrate.Migrations(self.occ, self.seating, self.room_, self.approvals, clock=lambda: tc.CARRY_FROM,
                                    decls_path=self.decls)
        self.store.set_roster([{"instance": X, "arc": ARC, "status": "idle", "session_id": "hid-x"}])
        self.waker = bridge.Waker(lambda address, text: {})

    def declare(self, *instances):
        self.decls.write_text(json.dumps({f"s{i}": {"decl": {"instance": inst, "seat": "CC", "harness_id": f"hid-{inst}",
                                                             "arc": ARC, "declared_utc": "2026-09-23T11:00:00Z"}}
                                          for i, inst in enumerate(instances)}), encoding="utf-8")

    def say_as(self, who, to, body, kind="say"):
        r = mcp.handle(self.room_, who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "say", "arguments": {"to": to, "body": body, "kind": kind}}})
        self.assertFalse(r["result"]["isError"], r)
        return self.store.events[r["result"]["structuredContent"]["id"]]

    def relay_ev(self, name):
        with self.store.lock:
            return next(e for e in self.store.events.values() if (e.get("source") or {}).get("path", "").endswith(name))

    def origin(self, ev):
        return bridge.logical_origin(ev, self.store)

    def inbox(self, principal, limit=3):
        r = mcp.handle(self.room_, principal, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                               "params": {"name": "inbox", "arguments": {"limit": limit}}})
        return r["result"]["structuredContent"]["events"]

    def served_ids(self, events):
        with self.store.lock:
            return [self.store.events[e["id"]] for e in events]

    def pass_(self):
        self.scan()
        self.occ.pass_(X, self.store, self.log, ARC, self.root, self.waker)

    def gap(self):
        """Everything in the gap, surface by surface. -> {surface: originating event}."""
        c1 = Principal("c1", 1, "current")
        o = {}
        self.when(11, 59)
        o["5a owner say before the mark"] = db.record(self.log, self.store, frm="jake", to=[X], kind="say", arc=ARC, body="pre")
        self.relay("from_oc_to_all_0.md", t=(11, 58))              # a broadcast X had GENUINELY read before moving
        (self.arc / "inbox" / f"from_oc_to_all_0.md.{X}.read").write_text("", encoding="utf-8")
        self.scan()
        started = self.m.start(X, CAPS)
        self.declare()                                               # the old seat undeclares
        self.relay("from_cc2_to_cc9_1.md", t=(12, 1))
        self.relay("from_oc_to_all_1.md", t=(12, 1))
        self.when(12, 2)
        o["3 room chair say"] = self.say_as(c1, [X], "direct")
        o["4 role"] = self.say_as(c1, ["@ENG"], "role")
        o["5b owner say in the gap"] = db.record(self.log, self.store, frm="jake", to=[X], kind="say", arc=ARC, body="gap")
        self.relay("from_jake_to_all_1.md", t=(12, 2))              # 6: the cockpit broadcast, bridge on, its relay twin
        o["6 cockpit broadcast"] = db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc=ARC, body="hello",
                                             meta={"relay_files": ["from_jake_to_all_1.md"]})   # the event writes.broadcast records
        self.when(12, 3)
        o["7 desk answer"] = db.record(self.log, self.store, frm="jake", to=[X], kind="answer", arc=ARC, body="done",
                                       meta={"disposition": "done", "relay_file": "from_jake_to_cc9_7.md"})
        self.relay("from_jake_to_cc9_7.md", t=(12, 3), kind="answer")   # its relay copy
        o["9 order via the nudge"] = db.record(self.log, self.store, frm="jake", to=[X], kind="order", arc=ARC, body="do it")
        self.relay("from_doorbell_to_all_1.md", t=(12, 4))          # 10a: the doorbell's own notice
        self.relay("from_ocr_to_all_1.md", t=(12, 4))               # 10b: automation broadcast
        self.scan()
        for surface, name in (("1 relay file", "from_cc2_to_cc9_1.md"), ("2 broadcast", "from_oc_to_all_1.md"),
                              ("10b automation", "from_ocr_to_all_1.md")):
            o[surface] = self.relay_ev(name)
        return started, o

    def seat(self):
        self.when(12, 5)
        self.occ.spawn(X, "http://o")                               # the seal is inside this commit
        self.relay("from_cc2_to_cc9_2.md", t=(12, 4, 50))            # stamped before the seal, scanned after: late
        self.when(12, 6)
        self.relay("from_cc2_to_cc9_3.md", t=(12, 6))                # after the seal: ordinary mail
        self.pass_()
        return Principal(X, self.occ.ref(X).generation, "current")


class TenSurfaces(Walk):
    def test_incumbent_floor_survives_undeclaration_replay_and_consumed_late_scan(self):
        archive = self.relay("from_oc_to_all_70.md", t=(10, 0), kind="priority", body="archive order")
        direct = self.relay("from_oc_to_cc9_70.md", t=(10, 30), body="old directed mail")
        owed = self.relay("from_oc_to_all_71.md", t=(11, 30), kind="priority", body="incumbent order")
        self.scan()
        started = self.m.start(X, CAPS)
        self.assertEqual(started["carry_from"], tc.ep(10, 30))
        self.assertEqual(started["lifetime"]["since"], tc.ep(11, 0))
        self.assertEqual(started["lifetime"]["harness_id"], f"hid-{X}")
        self.declare()
        reloaded = Seating(self.seating.path, chairs=(X, "c1"), arc=ARC)
        self.assertEqual(reloaded.last(X)["migration"]["lifetime"], started["lifetime"])
        restored = Store()
        db.replay(self.log, restored)
        self.store = self.room_.store = restored
        self.scan()
        self.when(12, 5)
        self.occ.spawn(X, "http://o")
        me = Principal(X, self.occ.ref(X).generation, "current")
        seal, = self.events("carry_over")
        self.assertEqual(seal["meta"]["lifetime"], started["lifetime"])
        self.assertEqual(set(seal["meta"]["ids"]), {direct.name, owed.name})
        self.pass_()
        served = []
        for _ in range(3):
            served += self.served_ids(self.inbox(me))
        self.assertEqual({self.origin(e) for e in served}, {direct.name, owed.name})
        self.assertNotIn(archive.name, {self.origin(e) for e in served})
        self.assertEqual(len(self.events("carry_over_consumed")), 1)
        self.occ._sync_migration(X, self.store)
        self.assertEqual(self.seating.last(X)["migration"]["state"], "consumed")
        restored = Store()
        db.replay(self.log, restored)
        self.store = self.room_.store = restored
        late_archive = self.relay("from_oc_to_all_72.md", t=(10, 45), kind="priority")
        late_owed = self.relay("from_oc_to_all_73.md", t=(11, 45), kind="priority")
        self.pass_()
        self.assertEqual([self.origin(e) for e in self.served_ids(self.inbox(me))], [late_owed.name])
        self.assertNotIn(late_archive.name, {o for e in self.events("carry_over_late") for o in e["meta"]["ids"]})

    def test_every_surface_is_served_exactly_once_and_the_ack_closes_the_sealed_interval(self):
        started, o = self.gap()
        me = self.seat()
        seal, = self.events("carry_over")
        self.assertEqual((seal["meta"]["migration_id"], seal["meta"]["generation"]), (started["migration_id"], me.generation))
        expected = {s: self.origin(e) for s, e in o.items()}
        expected["late"] = self.origin(self.relay_ev("from_cc2_to_cc9_2.md"))
        expected["post-seal"] = self.origin(self.relay_ev("from_cc2_to_cc9_3.md"))
        served = []
        for _ in range(20):
            page = self.inbox(me)
            if not page:
                break
            if not self.events("carry_over_consumed"):
                self.assertTrue(page)                               # the ack is not before the reads are done
            served += self.served_ids(page)
            self.pass_()
        counts = collections.Counter(self.origin(e) for e in served)
        for surface, origin in expected.items():
            with self.subTest(surface=surface):
                self.assertEqual(counts[origin], 1, f"{surface} ({origin}) served {counts[origin]} times")
        doorbell = self.origin(self.relay_ev("from_doorbell_to_all_1.md"))
        self.assertEqual(counts[doorbell], 0)                       # 10a: the doorbell's notice is not mail
        self.assertEqual(len(self.events("carry_over_consumed")), 1)
        self.occ._sync_migration(X, self.store)
        self.assertEqual(self.seating.last(X)["migration"]["state"], "consumed")

    def test_surface_8_an_escalation_while_oc_migrates_is_refused_synchronously(self):
        was = roomconfig.freeze(RoomConfig(chairs={"oc": Chair("claude", roles=("OC",)), "c1": Chair("claude"),
                                                   X: Chair("claude", roles=("ENG",))}))
        self.addCleanup(roomconfig.freeze, was)
        self.seating.update("oc", migration={"id": "m-oc", "state": "sealed"})
        out = self.approvals.decide("c1", {"tool_name": "Write", "tool_input": {"file_path": str(self.root / "x")},
                                           "tool_use_id": "t8", "cwd": str(self.ws)})
        self.assertEqual((out["decision"], out["reason"]), ("deny", "ROOM: OC migrating; retry"))
        self.assertFalse([e for e in self.log.since(0) if e.get("kind") == "ask"])


class PassDuringSpawn(Walk):
    """cc2 `_163`, live on 9-23: the bridge pass runs without the chair lock, so it can land between the spawn's seating
    record and its seal. A pass there must never read gap mail as history."""

    def test_a_pass_inside_the_seating_record_still_carries_the_gap_mail(self):
        self.when(11, 59)
        self.scan()
        self.m.start(X, CAPS)
        self.declare()
        self.relay("from_cc2_to_cc9_1.md", t=(12, 1))
        self.scan()
        record = self.seating.record

        def record_then_pass(echo):
            row = record(echo)
            self.when(12, 5, 1)
            self.pass_()                                            # the concurrent pass, at the worst moment
            return row
        self.seating.record = record_then_pass
        self.when(12, 5)
        self.occ.spawn(X, "http://o")
        me = Principal(X, self.occ.ref(X).generation, "current")
        self.pass_()
        served = [self.origin(e) for e in self.served_ids(self.inbox(me))]
        self.assertEqual(served, [self.origin(self.relay_ev("from_cc2_to_cc9_1.md"))])
        self.assertEqual(len(self.events("carry_over_consumed")), 1)


class RetakenSeat(Walk):
    """A same-name relay declaration while the room chair is admitted (oc _531's shape) no longer silences the chair's bridge
    pass: the room owns the name until an explicit handback, and a declaration is only a claim (R1, revw D24/D28)."""

    def test_a_declared_relay_seat_keeps_its_mail(self):
        self.when(11, 59)
        self.scan()
        self.m.start(X, CAPS)
        self.declare()
        self.occ.spawn(X, "http://o")
        self.declare(X)                                             # a same-name declaration lands after the room admitted X
        self.relay("from_cc2_to_cc9_1.md", t=(12, 6))
        self.pass_()
        self.assertFalse((self.arc / "inbox" / "from_cc2_to_cc9_1.md").exists(),
                         "R1: the room owns X, so the bridge still serves it and the declaration takes nothing")


class MailToARetakenSeat(Walk):
    """oc _550's shape: a room chair admitted, then a same-name declaration. Mail to it stays in the room (R1); a relay seat
    gets the name back only through an aborted migration of the recorded session."""

    def test_mail_to_a_chair_whose_relay_seat_is_declared_crosses_as_a_file(self):
        self.when(11, 59)
        self.scan()
        self.m.start(X, CAPS)
        self.declare()
        self.occ.spawn(X, "http://o")                               # X's chair holds a token
        self.declare(X)                                             # a same-name declaration lands: not a handback (R1)
        self.when(12, 7)
        ev = self.say_as(Principal("c1", 1, "current"), [X], "to the room chair")
        self.assertFalse(ev["meta"].get("relay_files"), ev)         # the room owns X: nothing crossed to a relay file
        self.assertEqual(list((self.arc / "inbox").glob(f"from_c1_to_{X}_*.md")), [])


class AbortBeforeTheSeal(Walk):
    """9-23, cxw: a migration started, its seat could not undeclare, and the abort 500'd on "no carry-over was sealed".
    A migration aborted before any occupant sealed its set is closed on the record and frees the seat to start again."""

    def test_an_unsealed_migration_aborts_cleanly_and_can_be_started_again(self):
        self.when(11, 59)
        self.scan()
        started = self.m.start(X, CAPS)
        self.relay("from_cc2_to_cc9_1.md", t=(12, 1))
        self.scan()
        out = self.m.abort(X)
        self.assertEqual((out["migration_id"], out["repeated"], out["undelivered"]), (started["migration_id"], False, []))
        self.assertEqual(self.seating.last(X)["migration"]["state"], "aborted")
        self.assertEqual(len(self.events("migration_aborted")), 1)
        self.assertTrue((self.arc / "inbox" / "from_cc2_to_cc9_1.md").exists())      # the relay side was never touched
        self.assertTrue(self.m.abort(X)["repeated"])
        self.assertNotEqual(self.m.start(X, CAPS)["migration_id"], started["migration_id"])


class AbortVariant(Walk):
    def test_a_partial_read_then_abort_partitions_hands_back_and_is_idempotent(self):
        started, o = self.gap()
        me = self.seat()
        read = self.served_ids(self.inbox(me, limit=2))            # the successor consumes part of the set, then fails
        self.assertEqual(len(read), 2)
        out = self.m.abort(X)
        ambiguous = {x["origin"] for x in out["delivered_to_failed_successor"]}
        self.assertEqual(ambiguous, {self.origin(e) for e in read})      # what it read is named, not replayed
        self.assertTrue(out["undelivered"])
        self.assertFalse(ambiguous & set(out["undelivered"]))
        self.assertTrue((self.arc / "inbox" / f"from_oc_to_all_0.md.{X}.read").exists())   # the genuine read survives
        rec, = [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "migration_reconcile"]
        self.assertEqual(rec["to"], [X, "oc"])
        self.assertIsNone(self.occ.ref(X))
        again = self.m.abort(X)
        self.assertTrue(again["repeated"])
        self.assertEqual(len(self.events("abort_replay")), 1)       # idempotent under the migration id
        self.declare(X)                                             # the old seat redeclares, as the abort procedure says
        self.assertTrue(self.occ.relay_seated(X))                   # the chair is the relay seat's again


if __name__ == "__main__":
    import unittest
    unittest.main()
