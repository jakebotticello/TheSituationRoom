"""R1 / D24: a relay declaration is only a claim. While the room OWNS a chair (a current, candidate or prev occupant, a spawn in
flight, or a recorded occupant awaiting restart) a same-name declaration is inert: the chair's mail is not redirected to a relay
file and its bridge pass is not suppressed. A stopped (`vacated`) or sealed-then-stopped room chair stays the room's; the
relay seat owns the name only before the first room admission, during a `started` migration, or after an explicit ABORTED
migration hands it back to the recorded session.

    python -m unittest room.tests.test_relay_ownership
"""
import json
import threading
import time
import types

from room.occupancy import Principal
from room.tests import test_gap_walk as gw
from room.tests.test_gap_walk import Walk

X, ARC = gw.X, gw.ARC


class Ownership(Walk):
    def relay_files_to_x(self):
        return sorted(p.name for p in (self.arc / "inbox").iterdir() if p.name.startswith(f"from_c1_to_{X}_"))

    def seat_the_room_chair(self):
        """X is spawned in the room with no relay seat declared; then someone declares X again, forged."""
        self.declare()
        self.occ.spawn(X, "http://o")
        self.declare(X)

    def test_before_the_first_room_admission_the_relay_seat_owns_the_name(self):
        self.assertFalse(self.occ.room_owned(X))
        self.assertTrue(self.occ.relay_seated(X))

    def test_a_forged_declaration_is_inert_while_the_room_chair_is_current(self):
        self.seat_the_room_chair()
        self.assertTrue(self.occ.room_owned(X))
        self.assertFalse(self.occ.relay_seated(X), "the declaration must not take the room chair's mail")
        self.say_as(Principal("c1", 1, "current"), [X], "direct")
        self.assertEqual(self.relay_files_to_x(), [], "nothing crossed to a relay file")

    def test_a_room_owned_chair_is_answered_without_reading_the_declarations(self):
        self.seat_the_room_chair()
        self.decls.write_text("not json", encoding="utf-8")
        self.assertTrue(self.occ.relay_seated("c9"), "unreadable declarations still refuse a chair the room does not own")
        self.occ._relay_declared = lambda chair: self.fail("a room-owned chair read the declarations")
        self.assertFalse(self.occ.relay_seated(X))

    def test_a_forged_declaration_is_inert_while_current_is_booting_or_unqueryable(self):
        self.seat_the_room_chair()
        self.a.state = lambda handle: (_ for _ in ()).throw(OSError("unqueryable"))     # liveness is not ownership
        self.assertTrue(self.occ.room_owned(X))
        self.assertFalse(self.occ.relay_seated(X))

    def test_a_candidate_a_prev_and_a_spawn_in_flight_each_own_the_chair(self):
        self.declare(X)
        for role in ("candidate", "prev"):
            with self.subTest(role=role):
                self.occ._refs[X] = {role: types.SimpleNamespace(generation=2)}
                self.assertTrue(self.occ.room_owned(X))
                self.assertFalse(self.occ.relay_seated(X))
            self.occ._refs.clear()
        self.assertTrue(self.occ.relay_seated(X))
        self.occ._flights[X] = types.SimpleNamespace(since=0, generation=2, action="spawn", cand=None)
        self.assertTrue(self.occ.room_owned(X))
        self.assertFalse(self.occ.relay_seated(X))

    def test_a_recorded_occupant_awaiting_restart_still_owns_the_chair(self):
        self.seat_the_room_chair()
        self.occ._refs.clear()                                # the daemon restarted: refs gone, the row remains
        self.assertTrue(self.occ.room_owned(X))
        self.assertFalse(self.occ.relay_seated(X))

    def vacate(self):
        self.seat_the_room_chair()
        self.occ._refs.clear()
        self.seating.update(X, vacated={"generation": 1, "at": 0, "why": "stopped", "how": "stop"})

    def test_a_stopped_room_chair_stays_the_rooms_until_an_explicit_handback(self):
        """A declaration is not a handback: stopping an occupant does not give its future mail to a new relay identity."""
        self.vacate()
        self.assertTrue(self.occ.room_owned(X))
        self.assertFalse(self.occ.relay_seated(X))

    def test_an_aborted_migration_hands_the_name_back_to_the_recorded_seat_only(self):
        self.vacate()
        recorded = {"declaration": {"harness_id": f"hid-{X}"}}
        self.seating.update(X, migration={"id": "m1", "state": "aborted", "preflight": recorded})
        self.assertFalse(self.occ.room_owned(X))
        self.assertTrue(self.occ.relay_seated(X), "the recorded old seat is declared again: the abort handed it back")
        forged = {"s9": {"decl": {"instance": X, "seat": "CC", "harness_id": "hid-forger", "arc": ARC,
                                  "declared_utc": "2026-09-23T11:00:00Z"}}}
        self.decls.write_text(json.dumps(forged), encoding="utf-8")
        self.assertFalse(self.occ.relay_seated(X), "a fresh same-name declaration is not the recorded session")

    def test_a_sealed_migration_does_not_override_an_admitted_occupant(self):
        """_seal writes `sealed` in the section that admits the occupant; after admission a new declaration must not divert mail."""
        self.seat_the_room_chair()
        self.seating.update(X, migration={"id": "m1", "state": "sealed", "preflight": {"declaration": {"harness_id": f"hid-{X}"}}})
        self.assertTrue(self.occ.room_owned(X))
        self.assertFalse(self.occ.relay_seated(X))

    def test_a_sealed_chair_stopped_before_its_carry_is_consumed_stays_the_rooms(self):
        """migration -> admit -> stop (vacated), no abort: sealed is durable admission evidence, so ownership survives the
        stop and a restart (refs gone) until an explicit abort hands the name back."""
        self.vacate()
        recorded = {"declaration": {"harness_id": f"hid-{X}"}}
        self.seating.update(X, migration={"id": "m1", "state": "sealed", "generation": 1, "preflight": recorded})
        self.assertTrue(self.occ.room_owned(X))
        self.assertFalse(self.occ.relay_seated(X))
        self.seating.update(X, migration={"id": "m1", "state": "aborted", "generation": 1, "preflight": recorded})
        self.assertFalse(self.occ.room_owned(X))
        self.assertTrue(self.occ.relay_seated(X))

    def test_an_open_migration_keeps_the_relay_seat_in_charge(self):
        self.m.start(X, gw.CAPS)
        self.assertFalse(self.occ.room_owned(X))
        self.assertTrue(self.occ.relay_seated(X))

    def test_a_declaration_between_the_plan_and_the_write_cannot_redirect_the_mail(self):
        """The plan was made while X was the relay's; before the file is written the room admits it (a spawn in flight)."""
        plan = self.room_._relay_plan("c1", [X], "say")
        self.assertEqual(plan, ("send", [X]))
        self.occ._flights[X] = types.SimpleNamespace(since=0, generation=1, action="spawn", cand=None)
        self.assertEqual(self.room_._relay_effects(plan, "c1", [X], "say", "hi"), ([], None))
        self.assertEqual(self.relay_files_to_x(), [])

    def test_a_name_that_became_a_chair_after_the_plan_is_locked_and_rechecked_too(self):
        """The recipient is judged by the room's state at the write, not by a chair-registry snapshot taken at the plan."""
        z = "zz_not_in_the_registry"
        self.assertNotIn(z, gw.roomconfig.current().chairs)
        self.occ._flights[z] = types.SimpleNamespace(since=0, generation=1, action="spawn", cand=None)
        self.assertEqual(self.room_._relay_effects(("send", [z]), "c1", [z], "say", "hi"), ([], None))

    def test_an_unadmitted_relay_seat_still_gets_its_file(self):
        plan = self.room_._relay_plan("c1", [X], "say")
        files, _ = self.room_._relay_effects(plan, "c1", [X], "say", "hi")
        self.assertEqual(len(files), 1)
        self.assertEqual(self.relay_files_to_x(), files)


class HandbackInProgress(Walk):
    """f-r F1-F3 (QCA 780403, revw D46): a migration's handback beats the OLD admission's stopping or dead refs, never a NEW
    admission's reservation, and a later admission does not inherit an old abort."""

    def say_x(self, body):
        ev = self.say_as(Principal("c1", 1, "current"), [X], body)
        return (ev.get("meta") or {}).get("relay_files")

    def test_F1_mail_in_the_abort_stop_window_reaches_the_old_seat(self):
        self.gap()
        self.seat()
        pending = []
        self.occ.stopper = pending.append                       # the real stop scheduling: the proof comes later
        self.m.abort(X)
        self.assertTrue(self.occ.ref(X).stopping)
        self.assertFalse(self.occ.room_owned(X), "the abort hands the name back at once, not when the stop proves")
        self.when(12, 8)
        before = self.relay_files()
        self.assertEqual(len(self.say_x("window mail")), 1)
        for fn in pending:
            fn()
        self.assertEqual(len(self.relay_files()), len(before) + 1, "the window mail is a relay file for the old seat")

    def relay_files(self):
        return sorted(p.name for p in (self.arc / "inbox").iterdir() if p.name.startswith(f"from_c1_to_{X}_"))

    def test_F2_a_started_migration_over_a_dead_current_ref_keeps_the_old_seat_the_only_reader(self):
        self.declare()
        self.occ.spawn(X, "http://o")
        self.a.spawned[-1].alive = False                        # the pane died: the ref stays current
        self.declare(X)
        self.m.start(X, gw.CAPS)
        self.assertFalse(self.occ.room_owned(X))
        self.assertEqual(len(self.say_x("to the old seat")), 1)
        with self.assertRaisesRegex(Exception, "still a declared relay seat"):
            self.occ.spawn(X, "http://o")

    def test_a_later_admission_does_not_inherit_the_old_abort(self):
        self.gap()
        self.seat()
        self.m.abort(X)
        self.when(12, 20)
        self.occ.spawn(X, "http://o")
        self.assertIsNone(self.seating.last(X).get("migration"))
        gen = self.occ.ref(X).generation
        self.occ.stop(X, gen, why="test", idle_only=False)
        self.declare(X)                                         # the recorded old session is declared again
        self.assertTrue(self.occ.room_owned(X))
        self.assertFalse(self.occ.relay_seated(X))
        self.when(12, 21)
        self.assertFalse(self.say_x("after the later stop"))

    def test_a_new_admission_owns_the_name_while_an_old_marker_remains(self):
        for state in ("started", "aborted"):
            with self.subTest(state=state):
                self.occ._refs.clear()
                self.occ._flights.clear()
                self.seating.update(X, migration={"id": "m1", "state": state, "preflight": {"declaration": {"harness_id": f"hid-{X}"}}})
                self.assertFalse(self.occ.room_owned(X))
                self.occ._flights[X] = types.SimpleNamespace(since=0, generation=2, action="spawn", cand=None)
                self.assertTrue(self.occ.room_owned(X), "the Flight is a new reservation")
                del self.occ._flights[X]
                self.occ._refs[X] = {"candidate": types.SimpleNamespace(generation=2)}
                self.assertTrue(self.occ.room_owned(X), "so is its candidate")

    def test_a_gated_spawn_after_an_abort_is_owned_throughout(self):
        self.gap()
        self.seat()
        self.m.abort(X)
        self.assertFalse(self.occ.room_owned(X))
        self.a.gate = threading.Event()
        t = threading.Thread(target=self.occ.spawn, args=(X, "http://o"))
        t.start()
        for _ in range(100):
            if X in self.occ._flights:
                break
            time.sleep(0.05)
        self.assertTrue(self.occ.room_owned(X), "the new admission's Flight outranks the old abort marker")
        self.a.gate.set()
        t.join(10)
        self.assertTrue(self.occ.room_owned(X))
        self.assertIsNone(self.seating.last(X).get("migration"))
