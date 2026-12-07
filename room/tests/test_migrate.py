"""A seat's cutover into its room chair, the room's half (oc `_396`; cxc `_44`): the preflight, the mark, the seal inside
the seating commit, vacate, the abort and its reconciliation list, row 8, and the relay-seat guard. The bridge's half
(seal / abort / carry_floor / carry_of) is cc2's and is stubbed here; the ten-surface walk tests both halves together.
"""
import json
import pathlib
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from room import bridge, db, mcp, migrate, roomconfig
from room.adapter import AdapterError
from room.approve import Approvals
from room.occupancy import Occupancy
from room.rules import Rules
from room import config
from room.seating import Seating
from room.store import MAIL, Store
from room.tests.test_occupancy import FakeAdapter

ARC = "T_arc"
NOW = datetime(2026, 9, 23, 22, tzinfo=timezone.utc).timestamp()
CFG = '''
[chairs.occ]
vendor = "claude"
roles = ["QC"]

[chairs.oc]
vendor = "claude"
roles = ["OC"]

[chairs.cxc]
vendor = "codex"
roles = ["REV"]

[chairs.c1]
vendor = "claude"
walk = false
'''
CAPS = [{"name": "relay mail", "class": "persistent"}, {"name": "canon reads", "class": "reconstructible"}]


class FakeBridge:
    """The bridge's half, recorded. `seal` checks it is called inside the chair's lock, as the contract says."""

    def __init__(self, occ=None):
        self.occ, self.sealed, self.aborts, self.floor, self.carry = occ, [], [], None, None
        self.abort_out = {"undelivered": ["room:5"], "delivered_to_failed_successor": [], "moved_back": [],
                          "markers_removed": [], "mirrored": []}

    def seal(self, store, chair, carry_from, sealed_at, lifetime=None):
        self.seal_lifetime = lifetime
        self.sealed.append((chair, carry_from, sealed_at, self.occ._chair(chair)._is_owned()))
        return ["room:1", "from_cc2_to_occ_4.md"]

    def abort(self, store, log, chair, migration_id, relay_root):
        self.aborts.append(migration_id)
        return self.abort_out

    def carry_floor(self, store, chair, lifetime=None):
        self.floor_lifetime = lifetime
        return self.floor

    def carry_of(self, store, chair):
        return self.carry


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self._was = roomconfig.freeze(roomconfig.parse(CFG))
        self.addCleanup(roomconfig.freeze, self._was)
        self.ws = self.dir / "work"
        self.ws.mkdir()
        self.decls = self.dir / "anchor_sessions.json"
        self.declare(("occ", "CC", "hid-occ", "2026-09-23T20:00:00Z"), ("occ", "CC", "hid-old", "2026-09-21T00:00:00Z"),
                     ("cxc", "CX", "hid-cxc", "2026-09-23T20:00:00Z"), ("oc", "OC", "hid-oc", "2026-09-23T20:00:00Z"))
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("occ", "oc", "cxc", "c1"), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.a = FakeAdapter(self.ws)
        self.guard = migrate.relay_guard(self.seating, ARC, self.decls)
        self.occ = Occupancy(self.seating, {"occ": self.a, "c1": self.a, "oc": self.a}, self.chairs, self.room,
                             stopper=lambda fn: fn(), relay_seated=self.guard)
        self.room.occupancy = self.occ
        self.fb = FakeBridge(self.occ)
        for name in ("seal", "abort", "carry_floor", "carry_of"):
            had = getattr(bridge, name, None)
            setattr(bridge, name, getattr(self.fb, name))
            self.addCleanup(lambda n=name, h=had: setattr(bridge, n, h) if h else (hasattr(bridge, n) and delattr(bridge, n)))
        self.approvals = Approvals(self.room, Rules(config.RULES))
        self.m = migrate.Migrations(self.occ, self.seating, self.room, self.approvals, clock=lambda: NOW,
                                    decls_path=self.decls)
        self.store.set_roster([{"instance": "occ", "arc": ARC, "status": "idle", "session_id": "hid-occ"}])

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def declare(self, *seats):
        self.decls.write_text(json.dumps({f"s{i}": {"decl": {"instance": inst, "seat": seat, "harness_id": hid, "arc": ARC,
                                                             "declared_utc": at}}
                                          for i, (inst, seat, hid, at) in enumerate(seats)}), encoding="utf-8")

    def events(self, name):
        with self.store.lock:
            return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == name]

    def refused(self, chair, caps, word):
        with self.assertRaises(migrate.MigrationError) as cm:
            self.m.start(chair, caps)
        self.assertIn(word, str(cm.exception))
        return str(cm.exception)


class Preflight(Rig):
    def test_start_marks_the_newest_declaration_and_carries_the_backlog(self):
        self.fb.floor = 4000.0                                   # an unread item older than now
        out = self.m.start("occ", CAPS)
        self.assertEqual(out["carry_from"], 4000.0)
        row = self.seating.last("occ")["migration"]
        self.assertEqual((row["state"], row["id"], row["carry_from"]), ("started", out["migration_id"], 4000.0))
        pf = row["preflight"]
        self.assertEqual((pf["declaration"]["harness_id"], pf["stale_declarations"]), ("hid-occ", ["hid-old"]))
        self.assertEqual((pf["roles"], pf["vendor"]), (["QCA"], "claude"))
        self.assertEqual(len(self.events("migration_started")), 1)
        lifetime = row["lifetime"]
        self.assertEqual((lifetime["chair"], lifetime["arc"], lifetime["harness_id"]), ("occ", ARC, "hid-occ"))
        self.assertEqual(lifetime["since"], datetime(2026, 9, 23, 20, tzinfo=timezone.utc).timestamp())
        self.assertGreater(lifetime["since"], row["carry_from"])
        self.assertEqual(lifetime, self.fb.floor_lifetime)
        self.assertEqual(lifetime, self.events("migration_started")[0]["meta"]["lifetime"])
        self.assertEqual(lifetime, out["lifetime"])

    def test_no_backlog_carries_from_now(self):
        self.assertEqual(self.m.start("occ", CAPS)["carry_from"], NOW)

    def mail(self, count):
        for n in range(count):
            db.record(self.log, self.store, frm=("c1", "oc")[n % 2], to=["occ"], kind="say", arc=ARC, body=f"m{n}")

    def capped(self):
        self.store.cold = self.log
        self.store.cap(MAIL, 1, 0)

    def test_start_is_refused_before_any_seating_write_while_mail_is_evicted(self):
        """orch#99 S2b (REV 599639 #4): a carry reads mail from the hot set, so evicted mail is a refusal, recorded first."""
        self.capped()
        self.mail(4)
        self.assertIn(MAIL, self.store._evicted_keys)
        before = self.seating.last("occ")
        self.refused("occ", CAPS, "mail eviction is active")
        self.assertEqual(self.seating.last("occ"), before)
        self.assertEqual((len(self.events("migration_refused")), self.events("migration_started")), (1, []))
        self.assertEqual(self.store._holds.get(MAIL, set()), set())              # a refused hold holds nothing

    def test_the_mail_trim_is_held_from_the_check_through_migration_started_then_released(self):
        self.capped()

        def floor(store, chair, lifetime=None):                                  # mail arriving mid-start, past the cap
            self.mail(4)
            return None
        with mock.patch.object(bridge, "carry_floor", floor):
            self.m.start("occ", CAPS)
        self.assertNotIn(MAIL, self.store._evicted_keys)
        self.assertEqual(len(self.events("migration_started")), 1)
        self.assertEqual(self.store._holds.get(MAIL), set())
        self.mail(1)                                                             # no eviction fold here: the trim resumes
        self.assertIn(MAIL, self.store._evicted_keys)

    def test_missing_unreadable_or_future_selected_declaration_time_refuses_before_start(self):
        for stamp in (None, "unreadable", "2026-09-24T00:00:00Z"):
            with self.subTest(stamp=stamp):
                self.declare(("occ", "CC", "hid-occ", stamp))
                self.refused("occ", CAPS, "declared_utc")
                self.assertIsNone((self.seating.last("occ") or {}).get("migration"))
                self.assertEqual(self.events("migration_started"), [])
        self.assertEqual(len(self.events("migration_refused")), 3)

    def test_a_never_spawned_chair_passes_on_its_default_tree_but_a_named_tree_must_exist(self):
        default = config.CHAIRS_ROOT / "occ" / "work"
        self.assertFalse(default.exists())                       # the first spawn makes it
        self.seating.workspace = lambda chair: str(default)
        self.assertEqual(self.m.start("occ", CAPS)["preflight"]["workspace"], str(default))
        self.seating.workspace = lambda chair: str(self.dir / "typo")
        self.refused("cxc", CAPS, "does not exist")

    def test_each_failure_is_refused_by_name_and_recorded(self):
        cases = [
            (lambda: None, "nope", CAPS, "not a configured chair"),
            (lambda: self.declare(), "occ", CAPS, "no relay declaration"),
            (lambda: self.declare(("occ", "CX", "h", "2026-09-23T20:00:00Z")), "occ", CAPS, "CX seat but room.toml runs it on claude"),
            (lambda: self.store.set_roster([{"instance": "occ", "arc": ARC, "status": "busy"}]), "occ", CAPS, "not idle"),
            (lambda: None, "occ", None, "required_capabilities is missing"),
            (lambda: None, "occ", [{"name": "browser"}], "needs a name and a class"),
            (lambda: None, "occ", [{"name": "browser", "class": "session-local"}], "session-local and names no replacement"),
        ]
        for arrange, chair, caps, word in cases:
            with self.subTest(word=word):
                self.doCleanups()
                self.tearDown()
                self.setUp()
                arrange()
                self.refused(chair, caps, word)
                self.assertIsNone((self.seating.last(chair) or {}).get("migration"))
                self.assertTrue(self.events("migration_refused"))

    def test_a_replaced_session_local_capability_passes(self):
        self.m.start("occ", [{"name": "browser", "class": "session-local", "replacement": "two-witness walk (cxw _56)"}])

    def test_an_open_migration_or_a_live_occupant_refuses(self):
        self.m.start("occ", CAPS)
        self.refused("occ", CAPS, "already has an open migration")

    def test_the_bridge_half_missing_refuses(self):
        delattr(bridge, "seal")
        self.refused("occ", CAPS, "the bridge's half")

    def test_approvals_outstanding_refuse(self):
        self.approvals.outstanding = lambda chair: 2
        self.refused("occ", CAPS, "2 approval(s) or callbacks outstanding")


class Guard(Rig):
    def test_a_seat_s_chair_is_first_seated_only_through_a_migration(self):
        self.assertTrue(self.guard("occ"))                        # never migrated
        self.assertFalse(self.guard("c1"))                        # a test chair (walk = false) is never guarded
        with self.assertRaises(AdapterError) as cm:
            self.occ.spawn("occ", "http://o")
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("undeclares first", cm.exception.detail)

    def test_during_a_migration_only_the_recorded_seat_blocks(self):
        self.m.start("occ", CAPS)
        self.assertTrue(self.guard("occ"))                        # hid-occ still declared
        self.declare(("occ", "CC", "hid-old", "2026-09-21T00:00:00Z"))   # it undeclared; a stale record remains
        self.assertFalse(self.guard("occ"))
        self.decls.write_text("not json", encoding="utf-8")
        self.assertTrue(self.guard("occ"))                        # unreadable: fail closed

    def test_consumed_frees_the_chair_and_aborted_hands_it_back(self):
        """Outside a migration the chair is the relay's exactly while a relay seat of its instance is declared (oc _531)."""
        self.declare(("cxc", "CX", "hid-cxc", "2026-09-23T20:00:00Z"))      # occ's old seat has undeclared
        self.seating.update("occ", migration={"id": "m1", "state": "consumed"})
        self.assertFalse(self.guard("occ"))
        self.declare(("occ", "CC", "hid-occ", "2026-09-23T21:00:00Z"))      # the abort's old seat redeclares
        self.seating.update("occ", migration={"id": "m1", "state": "aborted",
                                              "preflight": {"declaration": {"harness_id": "hid-occ"}}})
        self.assertTrue(self.guard("occ"))                                  # the recorded seat is handed the name back
        self.seating.update("occ", migration={"id": "m1", "state": "aborted",
                                              "preflight": {"declaration": {"harness_id": "hid-other"}}})
        self.assertFalse(self.guard("occ"), "R1: a declaration that is not the recorded session is not a handback")

    def test_a_fresh_chair_is_spawnable_and_a_retaken_seat_s_chair_is_not(self):
        """oc _528/_531: fresh sessions take over old seats' work with no migration. A chair with no relay seat of its name
        is free; a seat retaken on the relay (oc tonight) makes its chair the relay's again, whatever its migration said."""
        self.declare(("oc", "OC", "hid-oc", "2026-09-23T21:48:00Z"))
        self.assertFalse(self.guard("cxc2"))                                # no relay seat named cxc2
        self.seating.update("oc", migration={"id": "m9", "state": "consumed"})
        self.assertTrue(self.guard("oc"))                                   # oc retook its relay seat


class Seal(Rig):
    def seat(self):
        self.m.start("occ", CAPS)
        self.declare()                                            # the old seat undeclared
        return self.occ.spawn("occ", "http://o")

    def test_the_first_occupant_seals_inside_the_seating_commit(self):
        self.seat()
        (chair, carry_from, sealed_at, locked), = self.fb.sealed
        self.assertEqual((chair, carry_from), ("occ", NOW))
        self.assertTrue(locked)                                   # under the chair's lock, with the occupant's commit
        m = self.seating.last("occ")["migration"]
        self.assertEqual((m["state"], m["generation"]), ("sealed", self.occ.ref("occ").generation))
        ev, = self.events("carry_over")
        self.assertEqual((ev["meta"]["ids"], ev["meta"]["migration_id"]), (["room:1", "from_cc2_to_occ_4.md"], m["id"]))
        self.assertEqual(ev["meta"]["lifetime"], m["lifetime"])
        self.assertEqual(self.fb.seal_lifetime, m["lifetime"])

    def test_a_later_spawn_does_not_reseal(self):
        self.seat()
        self.occ.spawn("occ", "http://o")
        self.assertEqual(len(self.fb.sealed), 1)

    def test_the_row_follows_the_log_to_consumed(self):
        self.seat()
        mid = self.seating.last("occ")["migration"]["id"]
        self.occ._sync_migration("occ", self.store)
        self.assertEqual(self.seating.last("occ")["migration"]["state"], "sealed")      # carry still active (stub)
        self.fb.carry = None
        db.record(self.log, self.store, frm="room", to=["occ"], kind="system", arc=ARC, body="x",
                  meta={"event": "carry_over_consumed", "migration_id": mid})
        self.occ._sync_migration("occ", self.store)
        self.assertEqual(self.seating.last("occ")["migration"]["state"], "consumed")
        self.assertFalse(self.guard("occ"))


class Abort(Seal):
    def test_abort_vacates_hands_back_and_is_idempotent(self):
        self.seat()
        g = self.occ.ref("occ").generation
        out = self.m.abort("occ")
        self.assertEqual((out["undelivered"], out["repeated"]), (["room:5"], False))
        self.assertIsNone(self.occ.ref("occ"))
        self.assertNotIn(g, self.chairs.generations("occ"))       # its credential is revoked
        self.assertEqual(self.seating.last("occ")["migration"]["state"], "aborted")
        again = self.m.abort("occ")
        self.assertTrue(again["repeated"])
        self.assertEqual(len(self.fb.aborts), 1)                  # idempotent under its migration_id

    def test_what_the_failed_successor_read_is_published_not_replayed(self):
        self.seat()
        self.fb.abort_out = dict(self.fb.abort_out, delivered_to_failed_successor=[{"origin": "room:1", "why": "nudged_not_read"}])
        self.m.abort("occ")
        ev, = self.events("migration_reconcile")
        self.assertEqual((ev["to"], ev["kind"]), (["occ", "oc"], "report"))
        self.assertEqual(ev["meta"]["items"], [{"origin": "room:1", "why": "nudged_not_read"}])
        self.assertIn("NOT replayed", ev["body"])
        self.assertIn("room:1 (nudged_not_read)", ev["body"])
        seal, = self.events("carry_over")
        self.assertEqual(seal["meta"]["chair"], "occ")            # cc2's carry_of finds a seal by meta.chair

    def test_the_reconcile_report_reaches_the_arcs_oc_holder(self):
        """occ D3: the report goes to whoever holds OC on this arc (cfg.oc_of), not a literal "oc"."""
        self.seat()
        roomconfig.freeze(roomconfig.parse(CFG + '\n[chairs.ocr]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n'))
        self.fb.abort_out = dict(self.fb.abort_out, delivered_to_failed_successor=[{"origin": "room:1", "why": "nudged_not_read"}])
        self.m.abort("occ")
        ev, = self.events("migration_reconcile")
        self.assertEqual(ev["to"], ["occ", "ocr"])

    def test_nothing_to_abort_is_refused(self):
        with self.assertRaises(migrate.MigrationError):
            self.m.abort("occ")


class RowEight(Rig):
    def test_an_escalation_while_oc_migrates_is_refused_not_rerouted(self):
        self.seating.update("oc", migration={"id": "m2", "state": "sealed"})
        out = self.approvals.decide("c1", {"tool_name": "Write", "tool_input": {"file_path": str(self.dir / "x")},
                                            "tool_use_id": "t1", "cwd": str(self.ws)})
        self.assertEqual((out["decision"], out["reason"]), ("deny", "ROOM: OC migrating; retry"))
        with self.store.lock:
            self.assertFalse([e for e in self.store.events.values() if e.get("kind") == "ask"])   # no ask, no owner

    def test_a_codex_relay_seat_counts_as_reachable_from_its_declaration(self):
        self.approvals.decls_path = self.decls
        self.assertTrue(self.approvals._relay_seat("cxc"))       # not in the roster (Claude only), declared all the same


if __name__ == "__main__":
    unittest.main()
