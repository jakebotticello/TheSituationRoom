"""P23-5: a room seats a missing required role for the Steward (room/steward_seat.py, Seats.seat_missing). A temp registry,
chairs root and room log, the real receipt (steward_link.once / record_outcome) on it, and a fake spawn; no live state.

    python -m unittest room.tests.test_steward_seat
"""
import dataclasses
import functools
import json
import threading
import unittest
from unittest import mock

from room import brake, config, db, hidden_seats, roomconfig, steward, steward_link, steward_seat
from room.occupancy import BadGeneration, Refused, Stale
from room.seatreg import SeatError
from room.seating import Seating
from room.store import Store
from room.tests.test_seatreg import Base, Occ

_FULL = mock.patch.object(config, "CODEX_PIN", {"exe": "C:/codex/codex.exe"})      # full review mode (P49-8): a default Codex build is pinned


def setUpModule():
    _FULL.start()


def tearDownModule():
    _FULL.stop()

ID = "0123456789abcdef0123456789abcdef"
ID2 = "fedcba9876543210fedcba9876543210"


class SpawnOcc(Occ):
    """Occ plus spawn: runs the guard as occupancy.spawn does under the chair's lock, then holds the chair."""

    def __init__(self):
        super().__init__()
        self.spawned, self.fail, self.before_guard = [], None, None
        self.resumed, self.dead = [], {}              # chairs spawned with resume; chair -> the recovery() the room would answer
        self.attempted, self.terminals, self.recovered_via = [], [], []
        self.stopped, self.stop_error, self.stop_result = [], None, {"stopping": 3}      # stop(): its calls, what it raises, what it answers
        self.stopping_now = False

    def stopping(self, chair):
        return self.stopping_now

    def ref(self, chair, role="current"):
        return object() if role == "current" and self.busy.get(chair) else None       # P37-19: a live occupant, no candidate or prev

    def stop(self, chair, generation, why="", idle_only=False, protect_handoff=False, exact_current=False, guard=None):
        """Runs the guard as occupancy.stop does, under the chair's lock, before anything moves."""
        if self.before_guard:
            self.before_guard()
        if guard is not None:
            guard()
        self.stopped.append((chair, generation, exact_current, protect_handoff))
        if self.stop_error:
            raise self.stop_error
        return dict(self.stop_result)

    def recovery(self, chair):
        return self.dead.get(chair, {"generation": None, "resume": False, "fresh": False, "blocked": f"{chair} has no occupant"})

    def recover(self, chair, generation, action, origin, by="jake", guard=None):        # P37-21: seats.lifecycle("recover")
        if guard is not None:
            guard()
        self.recovered_via.append((chair, generation, action, by))
        return {"generation": generation + 1}

    def spawn(self, chair, origin, resume=False, by="jake", vacant_only=False, guard=None, terminal=False):
        if self.before_guard:
            self.before_guard()
        if guard is not None:
            guard()
        self.attempted.append((chair, resume))
        if terminal:
            self.terminals.append(chair)
        if self.fail:
            raise self.fail
        self.spawned.append((chair, by, vacant_only))
        if resume:
            self.resumed.append(chair)
        self.busy[chair] = ["it has a current occupant"]
        return {"generation": 1}


class Seat(Base):
    def setUp(self):
        super().setUp()
        self.occ = SpawnOcc()
        self.occ.seating = Seating(self.tmp / "seating.json", chairs=())
        self.seats = self.make()
        self.seats.origin = "http://127.0.0.1:1"
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(lambda: self.log.close())          # the log a test reopened, not only the first
        self.bind()

    def bind(self):
        self.once = functools.partial(steward_link.once, self.log, self.store)
        self.record_outcome = functools.partial(steward_link.record_outcome, self.log, self.store)

    def recorded(self, receipt_id):
        """The receipt's stored result, as a repeat reads it."""
        state, result = self.once(receipt_id, steward_seat.ACTION,
                                  steward_link.action_sha(steward_seat.ACTION, config.PROJECT, {"role": "VAL"}))
        self.assertEqual(state, steward_link.SAME_DONE)
        return result

    def seat(self, role, receipt=ID, record=None, fresh=False):
        return steward_seat.seat(self.seats, self.once, record or self.record_outcome, receipt, role, fresh)

    def refused(self, role, status, word, receipt=ID):
        with self.assertRaises(SeatError) as cm:
            self.seat(role, receipt)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)
        self.assertIn(word, cm.exception.detail)

    def chairs(self, **extra):
        """Publish the fixture's chairs plus `extra` (name -> Chair)."""
        cfg = roomconfig.current()
        roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, **extra}))

    def added(self):
        return [meta["seat"] for _, _, meta in self.rows if meta.get("event") == "seat_added"]


class Input(Seat):
    def test_a_bad_receipt_id_is_refused_before_anything_is_read(self):
        with mock.patch.object(roomconfig, "current") as current, mock.patch.object(self, "once") as once:
            for bad in (None, "", "ABCDEF0123456789abcdef0123456789", ID[:-1], ID + "0", 5):
                with self.subTest(bad=bad):
                    self.refused("VAL", 400, "32 lowercase hex", receipt=bad)
        current.assert_not_called()
        once.assert_not_called()

    def test_only_the_required_roles_and_their_case_variants(self):
        for role in ("ENG", "QC", "REV", "junk", 5, None, ["VAL"], {"roles": ["VAL"], "vendor": "codex"}):
            with self.subTest(role=role):
                self.refused(role, 400, "not a role the Steward seats")
        self.assertEqual(self.added(), [])
        self.assertEqual(self.seat("val")["outcome"], steward_seat.SEATED)


class Exemption(Seat):
    TOML = '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\n'

    def test_the_steward_room_never_seats_or_misses_a_desk(self):
        with mock.patch.object(steward, "is_steward_room", return_value=True):     # not config.PROJECT: arcid reads the registry by it
            self.assertEqual(steward_seat.missing(), ["VAL"])
            self.refused("DESK", 409, "Desk-less room")
            self.assertEqual(self.seat("OC")["outcome"], steward_seat.STARTED)
            self.assertEqual(self.seat("VAL", ID2)["outcome"], steward_seat.SEATED)
        self.assertEqual(self.added(), ["vali"])

    def test_any_other_room_seats_its_missing_desk_on_the_project_tree(self):
        self.assertEqual(steward_seat.missing(), ["DESK", "VAL"])
        out = self.seat("desk")
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.SEATED, "desk"))
        self.assertIsNotNone(roomconfig.current().chairs["desk"].workspace)


class Scope(Seat):
    def test_another_arcs_desk_counts_and_another_arcs_val_does_not(self):
        cfg = roomconfig.current()
        moved = {"cc1": dataclasses.replace(cfg.chairs["cc1"], arc="OTHER_ARC"),
                 "vali": roomconfig.Chair(vendor="claude", roles=("VAL",), arc="OTHER_ARC")}
        self.chairs(**moved)
        self.assertEqual(steward_seat.missing(), ["VAL"])
        self.assertEqual(self.seat("DESK")["seat"], "cc1", "the other arc's DESK is the room's DESK")
        out = self.seat("VAL", ID2)
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.SEATED, "vali2"))


class Recover(Seat):
    """orch#135(b): every holder occupied, so only the room's own proof of a dead process can free the seat."""

    def dead_oc(self, resume=True, blocked=None):
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": resume, "fresh": True, "blocked": blocked}

    def test_a_sole_holder_proved_dead_is_released_and_started_with_its_session(self):
        self.dead_oc()
        out = self.seat("OC")
        self.assertEqual((out["outcome"], out["seat"], out["how"]), (steward_seat.RECOVERED, "oc", "resume"))
        self.assertEqual(self.occ.recovered, [("oc", 2)])
        self.assertEqual((self.occ.spawned, self.occ.resumed), ([("oc", "steward", True)], ["oc"]))
        again = self.seat("OC")                                           # the same receipt: the first outcome, nothing run twice
        self.assertEqual((again["outcome"], again["repeat"]), (steward_seat.RECOVERED, True))
        self.assertEqual((len(self.occ.recovered), len(self.occ.spawned)), (1, 1))

    def test_with_no_session_to_resume_it_starts_fresh(self):
        self.dead_oc(resume=False)
        self.assertEqual(self.seat("OC")["how"], "fresh")
        self.assertEqual(self.occ.resumed, [])

    def test_a_live_or_unreadable_holder_is_not_touched_and_the_refusal_is_recorded(self):
        self.dead_oc(blocked="oc generation 2: its process is still running")
        self.refused("OC", 409, "not proved dead")
        self.assertEqual((self.occ.recovered, self.occ.spawned), ([], []))
        self.refused("OC", 409, "refused (receipt")                       # the same receipt: the recorded refusal, never a rerun
        self.assertEqual((self.occ.recovered, self.occ.spawned), ([], []))

    def test_a_proof_that_fails_under_the_lock_leaves_the_seat_alone(self):
        self.dead_oc()
        self.occ.refuse_recover = "oc generation 2: its process is still running"
        self.refused("OC", 409, "still running")
        self.assertEqual(self.occ.spawned, [])

    def test_a_role_with_two_holders_is_never_recovered(self):
        self.chairs(oc2=roomconfig.Chair(vendor="claude", roles=("OC",)))
        self.occ.busy.update(oc=["it has a current occupant"], oc2=["it has a current occupant"])
        self.refused("OC", 409, "exactly one")
        self.assertEqual((self.occ.recovered, self.occ.spawned), ([], []))

    def test_a_start_that_fails_after_the_release_says_the_seat_is_now_vacant_and_never_retries(self):
        self.dead_oc()
        self.occ.fail = RuntimeError("no slot")
        out = self.seat("OC")
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.RELEASED, "oc"))
        self.assertIn("no slot", out["reason"])
        self.occ.fail = None
        again = self.seat("OC")
        self.assertEqual((again["outcome"], again["repeat"]), (steward_seat.RELEASED, True))
        self.assertEqual((len(self.occ.recovered), self.occ.spawned), (1, []))


class StewHolder(Seat):
    """P37-28c: in the Steward room the owner seat holds STEW, not the literal OC; recover and start still find it as the OC holder
    (scoped_holders is owner-aware) and _start's lock-time guard must agree, or Stew can never be restarted."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(steward, "is_steward_room", return_value=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.chairs(oc=dataclasses.replace(roomconfig.current().chairs["oc"], roles=("STEW",)))

    def test_a_vacant_stew_holder_is_started_as_the_oc(self):
        out = self.seat("OC")
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.STARTED, "oc"))
        self.assertEqual(self.occ.spawned, [("oc", "steward", True)])

    def test_a_dead_stew_holder_is_released_and_started(self):
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": True, "fresh": True, "blocked": None}
        out = self.seat("OC")
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.RECOVERED, "oc"))
        self.assertEqual(self.occ.recovered, [("oc", 2)])
        self.assertEqual(self.occ.spawned, [("oc", "steward", True)])

    def test_a_seat_that_holds_neither_the_role_nor_the_owner_seat_is_still_refused(self):
        reason, how = steward_seat._start(self.seats, "cc1", "OC")
        self.assertIn("no longer holds OC", reason)
        self.assertEqual((how, self.occ.spawned), (None, []))


class Choice(Seat):
    def test_an_occupied_holder_refuses_and_nothing_moves(self):
        self.occ.busy["oc"] = ["it has a current occupant"]
        before = dict(roomconfig.current().chairs)
        self.refused("OC", 409, "occupied")
        self.assertEqual(roomconfig.current().chairs, before)
        self.assertEqual((self.occ.spawned, self.occ.released, self.added()), ([], [], []))

    def test_one_occupied_val_holder_refuses_and_the_stopped_one_stays(self):
        self.chairs(vali=roomconfig.Chair(vendor="claude", roles=("VAL",)),
                    vali2=roomconfig.Chair(vendor="claude", roles=("VAL",)))
        self.occ.busy["vali2"] = ["it has a current occupant"]
        self.refused("VAL", 409, "vali2")
        self.assertEqual(self.occ.spawned, [])

    def test_a_vacant_holder_is_started_and_no_seat_is_added(self):
        count = len(roomconfig.current().chairs)
        out = self.seat("OC")
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.STARTED, "oc"))
        self.assertEqual(self.occ.spawned, [("oc", "steward", True)])
        self.assertEqual(len(roomconfig.current().chairs), count)

    def test_a_missing_role_adds_exactly_one_seat_from_the_defaults(self):
        hidden_seats.set_hidden("vali", True)
        count = len(roomconfig.current().chairs)
        out = self.seat("VAL")
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.SEATED, "vali2"), "a hidden relay name is skipped")
        cfg = roomconfig.current()
        chair = cfg.chairs["vali2"]
        self.assertEqual(len(cfg.chairs), count + 1)
        self.assertEqual((chair.roles, chair.vendor, chair.workspace, chair.arc), (("VAL",), "claude", None, None))
        self.assertEqual(chair.permissions, cfg.reseed_permissions((), (), ("VAL",)))
        self.assertIn("vali2", self.on_disk())
        self.assertEqual(self.occ.spawned, [("vali2", "steward", True)])


class VacantOCChecks:
    """The same continuity and race contract for Steward -> room and room -> Steward."""
    def save_oc(self, **fields):
        return self.occ.seating.update("oc", **{"generation": 7, "session_id": "saved-session", "vacated": True,
                                               "fresh_required": False, **fields})

    def test_saved_vacant_oc_resumes_and_receipt_repeats_how_without_another_spawn(self):
        self.save_oc()
        out = self.start_oc()
        self.assertEqual((out["outcome"], out["seat"], out["how"]), (steward_seat.STARTED, "oc", "resume"))
        self.assertEqual((self.occ.attempted, self.occ.resumed, self.occ.recovered), ([("oc", True)], ["oc"], []))
        again = self.start_oc()
        self.assertEqual((again["how"], again["repeat"]), ("resume", True))
        self.assertEqual(len(self.occ.attempted), 1)

    def test_no_saved_session_starts_fresh(self):
        self.assertEqual(self.start_oc()["how"], "fresh")
        self.assertEqual(self.occ.attempted, [("oc", False)])

    def test_nonreusable_history_starts_fresh(self):
        for index, fields in enumerate(({"session_id": None}, {"fresh_required": True}), 1):
            with self.subTest(fields=fields):
                self.occ.busy.clear()
                self.save_oc(**fields)
                self.assertEqual(self.start_oc(receipt=f"{index:032x}")["how"], "fresh")
        self.assertEqual(self.occ.attempted, [("oc", False), ("oc", False)])

    def test_failed_resume_never_falls_back_and_receipt_replays_the_refusal(self):
        self.save_oc()
        self.occ.fail = RuntimeError("resume failed")
        with self.assertRaisesRegex(SeatError, "resume failed"):
            self.start_oc()
        self.occ.fail = None
        with self.assertRaisesRegex(SeatError, "recorded"):
            self.start_oc()
        self.assertEqual((self.occ.attempted, self.occ.recovered), ([("oc", True)], []))

    def test_history_changed_under_spawn_guard_refuses_without_starting(self):
        for index, change in enumerate(({"session_id": "other-session"}, {"generation": 8}, {"fresh_required": True}), 1):
            with self.subTest(change=change):
                self.save_oc()
                self.occ.before_guard = lambda: self.occ.seating.update("oc", **change)
                with self.assertRaisesRegex(SeatError, "saved session changed"):
                    self.start_oc(receipt=f"{index:032x}")
        self.assertEqual(self.occ.attempted, [])

    def test_holder_added_between_choice_and_spawn_refuses(self):
        self.save_oc()
        self.occ.before_guard = lambda: self.chairs(oc2=roomconfig.Chair(vendor="claude", roles=("OC",)))
        with self.assertRaisesRegex(SeatError, "exactly one"):
            self.start_oc()
        self.assertEqual((self.occ.attempted, self.occ.recovered), ([], []))

    def test_occupied_after_choice_refuses_without_releasing_it(self):
        self.save_oc()
        self.occ.before_guard = lambda: self.occ.busy.__setitem__("oc", ["a new occupant"])
        with self.assertRaisesRegex(SeatError, "occupied"):
            self.start_oc()
        self.assertEqual((self.occ.attempted, self.occ.recovered), ([], []))


class VacantOC(VacantOCChecks, Seat):
    def start_oc(self, receipt=ID):
        return self.seat("OC", receipt)

    def test_non_oc_roles_keep_fresh_start_behavior_even_with_saved_history(self):
        self.occ.seating.update("vali", session_id="old-val")
        with mock.patch.object(self.occ.seating, "last") as last:
            out = self.seat("VAL")
        last.assert_not_called()
        self.assertNotIn("how", out)
        self.assertEqual(self.occ.attempted, [("vali", False)])


class Fresh(Seat):
    """P36-21: an explicit fresh boolean starts the OC on a new conversation; the default asks are unchanged."""

    def save_oc(self):
        self.occ.seating.update("oc", generation=7, session_id="saved-session", vacated=True, fresh_required=False)

    def test_a_vacant_oc_with_a_saved_session_starts_fresh_when_asked_and_resumes_when_not(self):
        self.save_oc()
        out = self.seat("OC", fresh=True)
        self.assertEqual((out["outcome"], out["how"], self.occ.attempted), (steward_seat.STARTED, "fresh", [("oc", False)]))
        self.occ.busy.clear()
        self.assertEqual(self.seat("OC", receipt="b" * 32)["how"], "resume")
        self.assertEqual(self.occ.attempted, [("oc", False), ("oc", True)])

    def test_fresh_keeps_the_sole_holder_guard(self):
        self.save_oc()
        self.occ.before_guard = lambda: self.chairs(oc2=roomconfig.Chair(vendor="claude", roles=("OC",)))
        with self.assertRaisesRegex(SeatError, "exactly one"):
            self.seat("OC", fresh=True)
        self.assertEqual(self.occ.attempted, [])

    def test_a_dead_oc_with_a_session_is_released_and_started_fresh_when_asked(self):
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": True, "fresh": True, "blocked": None}
        out = self.seat("OC", fresh=True)
        self.assertEqual((out["outcome"], out["how"]), (steward_seat.RECOVERED, "fresh"))
        self.assertEqual((self.occ.recovered, self.occ.resumed, self.occ.attempted), ([("oc", 2)], [], [("oc", False)]))

    def test_fresh_is_for_the_oc_only(self):
        with self.assertRaises(SeatError) as cm:
            self.seat("VAL", fresh=True)
        self.assertEqual((cm.exception.status, self.occ.attempted, self.added()), (400, [], []))

    def test_a_replay_with_a_changed_choice_is_refused_and_a_same_choice_replay_repeats(self):
        self.seat("OC", fresh=True)
        with self.assertRaisesRegex(SeatError, "another action"):
            self.seat("OC")
        self.assertTrue(self.seat("OC", fresh=True)["repeat"])
        self.assertEqual(len(self.occ.attempted), 1)


class StopOC(Seat):
    """orch#260: Stew stops the room's OC with the cockpit Stop's fence, and nothing is started."""

    def stop(self, generation=3, receipt=ID):
        return steward_seat.stop_oc(self.seats, self.once, self.record_outcome, receipt, generation)

    def test_the_stop_is_the_cockpits_fenced_stop_and_reports_acceptance_only(self):
        out = self.stop()
        self.assertEqual((out["outcome"], out["seat"], out["generation"], out["stopping"], out["abandoned"]), ("stopping", "oc", 3, 3, None))
        self.assertEqual((self.occ.stopped, self.occ.attempted, self.occ.recovered), ([("oc", 3, True, True)], [], []))

    def test_a_repeat_answers_the_first_outcome_and_stops_once_and_a_changed_generation_is_refused(self):
        self.stop()
        self.assertTrue(self.stop()["repeat"])
        with self.assertRaisesRegex(SeatError, "another action"):
            self.stop(generation=4)
        self.assertEqual(len(self.occ.stopped), 1)

    def test_a_flight_with_no_occupant_is_abandoned_and_the_stop_returns_the_flights_generation_twice(self):
        self.occ.stop_result = {"stopping": 4, "abandoned": 4}
        out = self.stop(generation=4)
        self.assertEqual((out["outcome"], out["stopping"], out["abandoned"]), ("abandoned", 4, 4))

    def test_a_current_occupant_with_a_later_flight_stops_the_named_generation_and_abandons_the_flight(self):
        self.occ.stop_result = {"stopping": 3, "abandoned": 4}
        out = self.stop(generation=3)
        self.assertEqual((out["outcome"], out["generation"], out["stopping"], out["abandoned"]), ("abandoned", 3, 3, 4))
        self.assertEqual(self.stop(generation=3)["repeat"], True)

    def test_every_refusal_of_the_stop_is_a_409_recorded_and_replayed(self):
        for index, error in enumerate((Refused("oc has a handoff open: cancel it first"), Stale("oc is at generation 5, not 3"),
                                       BadGeneration("generation must be an integer")), 1):
            with self.subTest(error=type(error).__name__):
                self.occ.stop_error = error
                receipt = f"{index:032x}"
                with self.assertRaises(SeatError) as cm:
                    self.stop(receipt=receipt)
                self.assertEqual(cm.exception.status, 409)
                with self.assertRaisesRegex(SeatError, "recorded"):
                    self.stop(receipt=receipt)

    def test_two_holders_refuse_before_anything_is_stopped(self):
        self.chairs(oc2=roomconfig.Chair(vendor="claude", roles=("OC",)))
        with self.assertRaisesRegex(SeatError, "exactly one"):
            self.stop()
        self.assertEqual(self.occ.stopped, [])

    def test_a_holder_added_between_the_choice_and_the_locked_stop_refuses_with_nothing_stopped(self):
        self.occ.before_guard = lambda: self.chairs(oc2=roomconfig.Chair(vendor="claude", roles=("OC",)))
        with self.assertRaisesRegex(SeatError, "changed before the stop"):
            self.stop()
        self.assertEqual(self.occ.stopped, [])
        with self.assertRaisesRegex(SeatError, "recorded"):
            self.stop()

    def test_an_occupant_already_stopping_refuses_under_the_lock_so_the_flight_shape_cannot_arise(self):
        self.occ.stopping_now = True
        with self.assertRaisesRegex(SeatError, "already stopping"):
            self.stop()
        self.assertEqual(self.occ.stopped, [])

    def test_a_generation_that_is_not_a_whole_number_is_a_400_and_spends_no_receipt(self):
        for bad in (True, "3", None, 3.0):
            with self.subTest(generation=bad), self.assertRaises(SeatError) as cm:
                self.stop(generation=bad)
            self.assertEqual(cm.exception.status, 400)
        self.assertEqual(self.stop()["outcome"], "stopping")


class Once(Seat):
    def test_a_repeat_returns_the_recorded_result_and_runs_nothing(self):
        first = self.seat("VAL")
        again = self.seat("VAL")
        self.assertEqual((again["outcome"], again["seat"], again["repeat"]), (first["outcome"], first["seat"], True))
        self.assertEqual((self.added(), len(self.occ.spawned)), (["vali"], 1))
        self.log.close()
        self.log = db.Log(self.tmp / "room.db")
        self.bind()
        self.assertEqual(self.seat("VAL")["seat"], "vali", "and again after the log is reopened")
        self.assertEqual((self.added(), len(self.occ.spawned)), (["vali"], 1))

    def test_the_same_id_for_another_role_is_refused(self):
        self.seat("VAL")
        self.refused("OC", 409, "another action")
        self.assertEqual(self.occ.spawned, [("vali", "steward", True)])

    def test_an_intent_with_no_outcome_is_pending_and_never_rerun(self):
        sha = steward_link.action_sha(steward_seat.ACTION, config.PROJECT, {"role": "VAL"})
        self.assertEqual(self.once(ID, steward_seat.ACTION, sha), (steward_link.NEW, None))
        self.refused("VAL", 409, "pending")
        self.assertEqual((self.added(), self.occ.spawned), ([], []))

    def test_a_recorded_refusal_is_refused_again(self):
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.refused("OC", 409, "occupied")
        self.occ.busy.clear()
        self.refused("OC", 409, "recorded")
        self.assertEqual(self.occ.spawned, [])

    def test_an_unreadable_recorded_result_is_a_named_unknown(self):
        sha = steward_link.action_sha(steward_seat.ACTION, config.PROJECT, {"role": "VAL"})
        self.once(ID, steward_seat.ACTION, sha)
        self.record_outcome(ID, "ok", '{"outcome":"seat')
        out = self.seat("VAL")
        self.assertEqual(out["outcome"], "unknown")
        self.assertEqual((self.added(), self.occ.spawned), ([], []))

    def test_concurrent_repeats_add_and_spawn_once(self):
        barrier, results = threading.Barrier(6), []

        def go():
            barrier.wait()
            try:
                results.append(self.seat("VAL")["outcome"])
            except SeatError as e:
                results.append(e.status)
        threads = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((self.added(), len(self.occ.spawned)), (["vali"], 1))
        self.assertEqual(results.count(steward_seat.SEATED) + results.count(409), 6, results)


class Outcomes(Seat):
    def test_a_failed_spawn_after_the_save_keeps_the_seat_as_a_partial(self):
        self.occ.fail = RuntimeError("the pane did not open")
        out = self.seat("VAL")
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.PARTIAL, "vali"))
        self.assertIn("the pane did not open", out["reason"])
        self.assertIn("vali", roomconfig.current().chairs)
        again = self.seat("VAL")
        self.assertEqual(again["outcome"], steward_seat.PARTIAL, "a partial is never replayed as seated")

    def test_the_seat_cap_refuses_with_nothing_added(self):
        count = len(roomconfig.current().chairs)
        with mock.patch.object(brake, "max_chairs", return_value=count):
            self.refused("VAL", 409, "MAX_CHAIRS")
        self.assertEqual((len(roomconfig.current().chairs), self.added()), (count, []))

    def test_the_guard_refuses_a_holder_occupied_after_the_choice(self):
        self.occ.before_guard = lambda: self.occ.busy.__setitem__("oc", ["it has a current occupant"])
        self.refused("OC", 409, "not started")
        self.assertEqual(self.occ.spawned, [])

    def test_a_long_reason_still_records_readable_json_within_the_cap(self):
        self.occ.fail = RuntimeError("x\"" * 400)
        self.seat("VAL")
        again = self.seat("VAL")
        self.assertEqual(again["outcome"], steward_seat.PARTIAL)
        self.assertTrue(again["reason"].startswith('x"x"x"'), again["reason"])
        detail = self.recorded(ID)["detail"]
        self.assertLessEqual(len(detail), steward_link.DETAIL_MAX)
        self.assertEqual(json.loads(detail)["outcome"], steward_seat.PARTIAL, "stored whole, never cut mid-JSON")
        self.assertGreater(len(again["reason"]), 80, "the longest prefix that fits, not an over-cut")
        self.assertLessEqual(len(steward_link.detail(outcome=steward_seat.PARTIAL, seat="vali", reason="é\n" * 300)),
                             steward_link.DETAIL_MAX)

    def test_a_receipt_write_failure_says_the_seat_was_added(self):
        def broken(*args):
            raise OSError("disk full")
        out = self.seat("VAL", record=broken)
        self.assertEqual(out["outcome"], steward_seat.SEATED)
        self.assertIn("not recorded", out["receipt_error"])
        self.assertIn("vali", roomconfig.current().chairs)


class Act(Seat):
    """P37-21 (G89): start, stop or recover one NAMED managed seat (cxc2 is the fixture's REV, occ its QC, cc1 its ENG/DESK) through
    seats.lifecycle as the Steward."""

    def act(self, name, op, receipt=ID, **args):
        return steward_seat.act(self.seats, self.once, self.record_outcome, receipt, name, op, **args)

    def refused_act(self, name, op, status, word, receipt=ID, **args):
        with self.assertRaises(SeatError) as cm:
            self.act(name, op, receipt, **args)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)
        self.assertIn(word, cm.exception.detail)

    def test_start_is_fresh_by_default_and_resume_and_terminal_are_explicit(self):
        out = self.act("cxc2", "start")
        self.assertEqual((out["outcome"], out["seat"], out["op"]), ("started", "cxc2", "start"))
        self.assertEqual((self.occ.attempted, self.occ.terminals), ([("cxc2", False)], []))
        self.act("occ", "start", ID2, resume=True, terminal=True)
        self.assertEqual((self.occ.attempted[-1], self.occ.terminals), (("occ", True), ["occ"]))

    def test_stop_names_the_generation_and_is_acceptance_only(self):
        self.occ.busy["occ"] = ["it has a current occupant"]
        out = self.act("occ", "stop", generation=3, force=True)
        self.assertEqual((out["outcome"], out["seat"], out["op"], out["generation"]), ("stopping", "occ", "stop", 3))
        self.assertEqual(self.occ.stopped, [("occ", 3, True, True)])

    def test_recover_names_the_generation_and_the_action(self):
        out = self.act("cxc2", "recover", generation=2, action="resume")
        self.assertEqual((out["outcome"], out["seat"], out["generation"]), ("recovered", "cxc2", 2))
        self.assertEqual(self.occ.recovered_via, [("cxc2", 2, "resume", "steward")])

    def test_rename_goes_to_the_registry_as_the_steward_and_answers_the_new_name(self):
        with mock.patch.object(self.seats, "apply", return_value={}) as apply:
            out = self.act("cc1", "rename", to="engi")
        apply.assert_called_once_with("steward", "rename", {"name": "cc1", "to": "engi"})
        self.assertEqual((out["outcome"], out["seat"], out["op"], out["to"], "generation" in out), ("renamed", "cc1", "rename", "engi", False))
        with mock.patch.object(self.seats, "apply", return_value={}) as apply:
            self.assertEqual(self.act("cc1", "rename", to="engi")["repeat"], True)       # the receipt makes it once
        apply.assert_not_called()

    def test_a_rename_at_boot_answers_queued_and_repeats_at_boot_never_renamed(self):          # G113
        with mock.patch.object(self.seats, "apply", return_value={"queued": True}) as apply:
            out = self.act("oc", "rename", to="orch", at_boot=True)
        apply.assert_called_once_with("steward", "rename", {"name": "oc", "to": "orch", "at_boot": True})
        self.assertEqual((out["outcome"], out["seat"], out["op"], out["to"], out["at_boot"]), ("queued", "oc", "rename", "orch", True))
        self.assertEqual(steward_seat.outcome_word("rename", {"at_boot": False}), "renamed")          # false is the plain rename
        self.assertEqual(steward_seat.outcome_word("rename", {}), "renamed")
        self.refused_act("oc", "rename", 400, "true or false", to="orch", at_boot="yes")

    def test_rename_arguments_are_refused_by_name_before_the_receipt(self):
        for args, word in (({}, "needs to"), ({"to": ""}, "needs to"), ({"to": 3}, "needs to"), ({"to": "x", "generation": 1}, "does not take")):
            with self.subTest(args=args), mock.patch.object(self, "once") as once:
                self.refused_act("cc1", "rename", 400, word, **args)
            once.assert_not_called()
        self.refused_act("cc1", "stop", 400, "does not take", generation=1, to="x")

    def test_a_replayed_receipt_runs_nothing_again_and_a_changed_body_is_refused(self):
        self.act("occ", "stop", generation=3)
        self.assertEqual(self.act("occ", "stop", generation=3)["repeat"], True)
        self.assertEqual(len(self.occ.stopped), 1)
        self.refused_act("occ", "stop", 409, "another action", generation=4)

    def test_bad_arguments_are_refused_by_name_before_the_receipt(self):
        for (name, op, args), word in ((("occ", "restart", {}), "op is one of"), (("", "start", {}), "seat's name"),
                                       (("occ", "stop", {"resume": True}), "does not take"), (("occ", "stop", {}), "needs generation"),
                                       (("occ", "stop", {"generation": True}), "whole number"), (("occ", "recover", {"generation": 1}), "action"),
                                       (("occ", "start", {"resume": "yes"}), "true or false"), (("occ", "start", {"generation": 1}), "does not take")):
            with self.subTest(name=name, op=op, args=args), mock.patch.object(self, "once") as once:
                self.refused_act(name, op, 400, word, **args)
            once.assert_not_called()

    def test_a_refusal_of_the_lifecycle_is_recorded_and_replays(self):
        with self.assertRaises(SeatError):
            self.act("nobody", "start")
        self.refused_act("nobody", "start", 409, "recorded")
        self.assertEqual(self.occ.attempted, [])

    def test_the_steward_rooms_own_sole_oc_is_never_stopped_or_recovered_by_it_but_may_be_started(self):
        with mock.patch.object(steward, "is_steward_room", return_value=True):
            self.refused_act("oc", "stop", 409, "sole OC", generation=1)
            self.refused_act("oc", "recover", 409, "sole OC", receipt=ID2, generation=1, action="fresh")
            self.assertEqual(self.act("oc", "start", "a" * 32)["outcome"], "started")
        self.assertEqual((self.occ.stopped, self.occ.recovered_via), ([], []))
        self.assertEqual(self.act("oc", "stop", "b" * 32, generation=1)["outcome"], "stopping")      # another room's OC stays in scope


class Pick(Seat):
    """P37-19: a vendor/models pick on room_seat. The fixture's REV is codex and its OC claude, so a codex OC would make a
    same-vendor pair; `rev_claude` moves the REV to claude for the cases that must succeed."""

    def rev_claude(self):
        self.chairs(cxc2=roomconfig.Chair(vendor="claude", roles=("REV",)))

    def pick(self, role, receipt=ID, reqs=None, **kw):
        return steward_seat.seat(self.seats, self.once, self.record_outcome, receipt, role, reqs=reqs, **kw)

    def live_oc(self, **kw):
        self.occ.busy["oc"] = ["it has a current occupant"]
        calls = []
        self.reqs = mock.Mock(open_for=lambda chair: kw.get("open", []), target_for=lambda chair: kw.get("pending"),
                              set_target=lambda *a, **k: (calls.append((a, k)), {"rev": 7})[1])
        self.targets = calls

    def refused_pick(self, role, status, word, receipt=ID, **kw):
        with self.assertRaises(SeatError) as cm:
            self.pick(role, receipt, **kw)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)
        self.assertIn(word, cm.exception.detail)

    def test_bad_picks_are_refused_by_name_before_the_receipt(self):
        for kw, word in (({"vendor": "gpt"}, "vendor is one of"), ({"models": {"codex": "x"}}, "models needs a vendor"),
                         ({"vendor": "codex", "models": {"claude": "x"}}, "selected vendor only"),
                         ({"vendor": "codex", "models": {"codex": ""}}, "selected vendor only"), ({"vendor": "codex", "models": "x"}, "selected vendor only")):
            with self.subTest(kw=kw), mock.patch.object(self, "once") as once:
                self.refused_pick("VAL", 400, word, **kw)
            once.assert_not_called()

    def test_a_missing_seat_is_added_on_the_named_vendor_and_the_answer_repeats_it(self):
        out = self.pick("VAL", vendor="codex")
        self.assertEqual((out["outcome"], out["vendor"]), (steward_seat.SEATED, "codex"))
        self.assertEqual(roomconfig.current().chairs[out["seat"]].vendor, "codex")
        again = self.pick("VAL", vendor="codex")
        self.assertEqual((again["repeat"], again["vendor"]), (True, "codex"))

    def test_a_bad_model_adds_nothing(self):
        with self.assertRaises(SeatError):
            self.pick("VAL", vendor="codex", models={"codex": "no-such-model"})
        self.assertEqual((self.added(), self.occ.spawned), ([], []))

    def test_a_vacant_oc_is_switched_to_the_vendor_and_started_fresh(self):
        self.rev_claude()
        out = self.pick("OC", vendor="codex")
        self.assertEqual((out["outcome"], out["seat"], out["how"], out["vendor"]), (steward_seat.STARTED, "oc", "fresh", "codex"))
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "codex")
        self.assertEqual(self.occ.attempted, [("oc", False)])

    def test_naming_the_vendor_a_vacant_seat_already_has_changes_nothing_and_starts_it(self):
        out = self.pick("OC", vendor="claude")
        self.assertEqual((out["outcome"], out["vendor"]), (steward_seat.STARTED, "claude"))
        self.assertNotIn("seat_vendor", [m.get("event") for _, _, m in self.rows])

    def test_a_pick_that_would_pair_the_reviewer_with_the_oc_is_refused_and_changes_nothing(self):
        self.refused_pick("OC", 409, "cross-model", vendor="codex")
        self.assertEqual((roomconfig.current().chairs["oc"].vendor, self.occ.spawned), ("claude", []))
        self.refused_pick("OC", 409, "recorded", vendor="codex")           # the same receipt: the recorded refusal

    def test_a_switch_whose_start_fails_is_kept_and_named(self):
        self.rev_claude()
        self.occ.fail = RuntimeError("no slot")
        out = self.pick("OC", vendor="codex")
        self.assertEqual((out["outcome"], out["seat"], out["vendor"]), (steward_seat.RECONFIGURED, "oc", "codex"))
        self.assertIn("no slot", out["reason"])
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "codex")

    def test_a_proved_dead_oc_is_released_switched_and_started_fresh(self):
        self.rev_claude()
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": True, "fresh": True, "blocked": None}
        out = self.pick("OC", vendor="codex")
        self.assertEqual((out["outcome"], out["how"], out["vendor"]), (steward_seat.RECOVERED, "fresh", "codex"))
        self.assertEqual((roomconfig.current().chairs["oc"].vendor, self.occ.resumed), ("codex", []))

    def test_a_live_oc_gets_a_steward_target_that_never_says_the_owner_picked_it(self):
        self.rev_claude()
        self.live_oc()
        out = self.pick("OC", reqs=self.reqs, vendor="codex")
        self.assertEqual((out["outcome"], out["seat"], out["vendor"]), (steward_seat.TARGETED, "oc", "codex"))
        (args, kwargs), = self.targets
        self.assertEqual((args[0], args[1], kwargs["by"]), ("oc", "codex", "steward"))
        self.assertTrue(kwargs["note"].startswith("The Steward, on the owner's direction, picked codex"), kwargs["note"])
        self.assertNotIn("the owner picked", kwargs["note"])
        self.assertEqual((roomconfig.current().chairs["oc"].vendor, self.occ.spawned, self.occ.recovered), ("claude", [], []))
        self.assertEqual(self.pick("OC", reqs=self.reqs, vendor="codex")["repeat"], True)
        self.assertEqual(len(self.targets), 1)

    def test_a_live_oc_target_is_refused_without_ordering_when_a_fence_holds(self):
        self.rev_claude()
        for label, kw, reqs, word in (("no service", {}, "none", "request service"),
                                      ("pending", {"pending": {"vendor": "claude"}}, None, "pending target"),
                                      ("open handoff", {"open": [{"target": {"vendor": "claude"}}]}, None, "already open"),
                                      ("same vendor and model", {}, None, "already runs")):
            with self.subTest(label):
                self.occ.busy.clear()
                self.live_oc(**kw)
                vendor = "claude" if label == "same vendor and model" else "codex"
                self.refused_pick("OC", 409, word, receipt=f"{len(label):032x}", reqs=None if reqs == "none" else self.reqs, vendor=vendor)
                self.assertEqual(self.targets, [])

    def test_a_live_oc_target_that_would_pair_the_reviewer_is_refused(self):
        self.live_oc()
        self.refused_pick("OC", 409, "cross-model", reqs=self.reqs, vendor="codex")
        self.assertEqual(self.targets, [])

    def test_f1_a_vendor_pick_on_a_vacant_seat_clears_the_stewards_stale_target_and_never_the_owners(self):
        """fable 881064 F1: otherwise the next handoff freezes the old target and boots the OLD pick."""
        self.rev_claude()
        cleared = []
        reqs = mock.Mock(target_for=lambda chair: {"by": "steward", "rev": 7}, clear_target=lambda *a, **k: cleared.append((a, k)))
        self.assertEqual(self.pick("OC", reqs=reqs, vendor="codex")["outcome"], steward_seat.STARTED)
        self.assertEqual([(a[0], k["rev"]) for a, k in cleared], [("oc", 7)])
        cleared.clear()
        self.occ.busy.clear()
        owners = mock.Mock(target_for=lambda chair: {"by": "jake", "rev": 9}, clear_target=lambda *a, **k: cleared.append(a))
        self.refused_pick("OC", 409, "not the Steward's", receipt=ID2, reqs=owners, vendor="claude")
        self.assertEqual((cleared, roomconfig.current().chairs["oc"].vendor), ([], "codex"), "nothing cleared, nothing switched")

    def test_f1_a_no_change_pick_on_a_vacant_or_dead_seat_also_clears_the_stewards_stale_target(self):
        """qc_a 881676: target, stop without handoff, then the Steward names the seat's CURRENT vendor: the old target must not survive."""
        cleared = []
        reqs = mock.Mock(target_for=lambda chair: {"by": "steward", "rev": 5}, clear_target=lambda *a, **k: cleared.append((a[0], k["rev"])))
        self.assertEqual(self.pick("OC", reqs=reqs, vendor="claude")["outcome"], steward_seat.STARTED)       # vacant, claude already
        self.assertEqual(cleared, [("oc", 5)])
        cleared.clear()
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": True, "fresh": True, "blocked": None}
        self.assertEqual(self.pick("OC", ID2, reqs=reqs, vendor="claude")["outcome"], steward_seat.RECOVERED)
        self.assertEqual(cleared, [("oc", 5)])

    def test_f2_a_stopping_oc_is_not_ordered_to_hand_off(self):
        self.rev_claude()
        self.live_oc()
        self.occ.stopping_now = True
        self.refused_pick("OC", 409, "is stopping", reqs=self.reqs, vendor="codex")
        self.assertEqual(self.targets, [])

    def test_f3_a_dead_oc_with_a_pick_that_changes_nothing_resumes_its_session_as_the_vacant_path_does(self):
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": True, "fresh": True, "blocked": None}
        out = self.pick("OC", vendor="claude")
        self.assertEqual((out["outcome"], out["how"], out["vendor"]), (steward_seat.RECOVERED, "resume", "claude"))
        self.assertEqual(self.occ.resumed, ["oc"])

    def test_a_live_desk_or_val_is_never_switched(self):
        self.occ.busy["cc1"] = ["it has a current occupant"]
        self.refused_pick("DESK", 409, "not proved dead", vendor="codex")
        self.assertEqual((roomconfig.current().chairs["cc1"].vendor, self.occ.spawned, self.occ.recovered), ("claude", [], []))

    def test_a_proved_dead_desk_is_released_switched_and_started_fresh(self):
        self.occ.busy["cc1"] = ["it has a current occupant"]
        self.occ.dead["cc1"] = {"generation": 4, "resume": True, "fresh": True, "blocked": None}
        out = self.pick("DESK", vendor="codex")
        self.assertEqual((out["outcome"], out["seat"], out["how"], out["vendor"]), (steward_seat.RECOVERED, "cc1", "fresh", "codex"))
        self.assertEqual((roomconfig.current().chairs["cc1"].vendor, self.occ.recovered, self.occ.resumed), ("codex", [("cc1", 4)], []))

    def test_a_dead_release_whose_switch_is_refused_reports_no_vendor_and_the_old_one_stays(self):
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": True, "fresh": True, "blocked": None}
        out = self.pick("OC", vendor="codex")                   # the fixture's REV is codex: the pair is refused
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.RELEASED, "oc"))
        self.assertIn("cross-model", out["reason"])
        self.assertNotIn("vendor", out, "the answer must not repeat a vendor the registry did not take")
        self.assertEqual((roomconfig.current().chairs["oc"].vendor, self.occ.spawned), ("claude", []))

    def test_the_receipt_is_bound_to_the_pick_and_a_default_ask_hashes_as_before(self):
        self.pick("VAL", vendor="codex")
        self.refused_pick("VAL", 409, "another action")                    # the same id without the pick
        self.refused_pick("VAL", 409, "another action", vendor="claude")
        self.assertEqual(self.recorded_pick()["outcome"], "ok")

    def recorded_pick(self):
        state, result = self.once(ID, steward_seat.ACTION, steward_link.action_sha(steward_seat.ACTION, config.PROJECT,
                                                                                   {"role": "VAL", "vendor": "codex"}))
        self.assertEqual(state, steward_link.SAME_DONE)
        return result


if __name__ == "__main__":
    unittest.main()
