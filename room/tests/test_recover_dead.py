"""Recovering a dead seat (oc#218, P19-9): Occupancy.dead_proof, recovery, recover_dead, recover and POST /api/chair/recover.
A seat is released as dead only on PROOF its process is gone: a handle whose recorded process has exited, or, for a Codex
chair with no handle, a boot sweep on record that read its ledger and left no orphan of that chair running.

    python -m unittest room.tests.test_recover_dead
"""
import contextlib
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import steward_heal
from room.adapter import AdapterError
from room.occupancy import BadGeneration, Flight, OccupantRef, Refused, SPAWN_DEADLINE_S, Stale
from room.server import make_server
from room.tests.test_stop import Adapter as StopAdapter, Rig

ARC = "T_arc"
ORIGIN = "http://127.0.0.1:1"
GONE_PID = 4000000004                    # no such process: OpenProcess fails with ERROR_INVALID_PARAMETER


class Adapter(StopAdapter):
    """test_stop's adapter, plus `exited`: a handle's recorded process is gone once the fake marks it dead."""

    pid = 1

    def exited(self, h):
        return not h.alive

    def spawn(self, req):
        echo, h = super().spawn(req)
        echo["pid"] = self.pid
        return echo, h


class Base(Rig):
    def setUp(self):
        super().setUp()
        self.a = Adapter(self.ws)
        self.occ = self.occupancy()

    def dead(self):
        cur = self.seated()
        cur.handle.alive = False
        return cur

    def untouched(self, cur):
        self.assertIs(self.occ.ref("x1"), cur)
        self.assertFalse(cur.stopping)
        self.assertEqual(self.chairs.generations("x1"), {cur.generation})
        self.assertEqual(self.events("occupant_stopping"), [])
        self.assertEqual(self.events("occupant_vacated"), [])


class Refusals(Base):
    """Every refusal leaves the seat exactly as it was."""

    def refused(self, cur, text):
        with self.assertRaises(Refused) as cm:
            self.occ.recover_dead("x1", cur.generation)
        self.assertIn(text, str(cm.exception))
        self.untouched(cur)

    def test_a_process_still_alive_is_refused_even_when_the_roster_says_detached(self):
        cur = self.seated()
        self.seating.witness = lambda chair: "gone"            # a stale or wrong pane witness
        self.assertEqual(self.row()["state"], "detached")
        self.refused(cur, "its process is still running")

    def test_a_busy_seat_is_refused(self):
        cur = self.seated()
        self.a.states[id(cur.handle)] = "busy"
        self.refused(cur, "still running")

    def test_a_slow_starting_seat_is_refused(self):
        cur = self.dead()
        self.occ._flights["x1"] = Flight(cur.generation, "resume", time.time(), None)
        self.refused(cur, "in flight")

    def test_a_handoff_open_is_refused(self):
        cur = self.dead()
        self.occ._set("x1", "candidate", OccupantRef("x1", cur.generation + 1, None, None, {}, role="candidate"))
        self.refused(cur, "handoff open")
        self.occ._set("x1", "candidate", None)
        self.occ._set("x1", "prev", OccupantRef("x1", cur.generation - 1, None, None, {}, role="prev"))
        self.refused(cur, "handoff open")

    def test_a_migrating_chair_is_refused(self):
        cur = self.dead()
        with mock.patch.object(self.occ, "migrating", return_value=True):
            self.refused(cur, "migrating")

    def test_an_open_stop_claim_or_a_stopping_occupant_is_refused(self):
        cur = self.dead()
        cur.stopping = True
        with self.assertRaises(Refused) as cm:
            self.occ.recover_dead("x1", cur.generation)
        self.assertIn("already claimed", str(cm.exception))
        cur.stopping = False
        self.chairs.claim_stop("x1", cur.generation)
        with self.assertRaises(Refused) as cm:
            self.occ.recover_dead("x1", cur.generation)
        self.assertIn("already claimed", str(cm.exception))
        self.assertIs(self.occ.ref("x1"), cur)
        self.assertEqual(self.events("occupant_vacated"), [])

    def test_a_stale_or_malformed_generation_is_refused(self):
        cur = self.dead()
        with self.assertRaises(Stale):
            self.occ.recover_dead("x1", cur.generation + 1)
        for bad in ("1", 1.0, True, None):
            with self.assertRaises(BadGeneration):
                self.occ.recover_dead("x1", bad)
        self.untouched(cur)

    def test_a_chair_with_no_occupant_is_refused(self):
        with self.assertRaises(Refused):
            self.occ.recover_dead("x1", 1)


class NoProof(Base):
    """A missing handle proves nothing except a Codex chair's, and only against a clean sweep."""

    def codexed(self):
        cur = self.seated()
        cur.handle = None
        self.a.resumes_at_boot = True
        return cur

    def test_a_claude_seat_with_no_handle_is_never_proven(self):
        cur = self.seated()
        cur.handle = None
        self.occ.swept([])
        self.assertFalse(self.occ.dead_proof("x1", cur)[0])
        with self.assertRaises(Refused):
            self.occ.recover_dead("x1", cur.generation)
        self.untouched(cur)

    def test_a_codex_seat_with_no_sweep_on_record_is_not_proven(self):
        cur = self.codexed()
        ok, why = self.occ.dead_proof("x1", cur)
        self.assertFalse(ok)
        self.assertIn("no boot sweep", why)

    def test_a_codex_seat_whose_ledger_was_unreadable_is_not_proven(self):
        cur = self.codexed()
        self.assertEqual(self.occ.swept(None), {})
        ok, why = self.occ.dead_proof("x1", cur)
        self.assertFalse(ok)
        self.assertIn("could not read", why)

    def test_a_codex_seat_with_an_unresolved_sweep_row_is_not_proven(self):
        cur = self.codexed()
        self.occ.swept([{"chair": "x1", "generation": 1, "pid": 99, "boot_id": "b", "result": "NOT stopped: access denied"}])
        ok, why = self.occ.dead_proof("x1", cur)
        self.assertFalse(ok)
        self.assertIn("still running", why)
        with self.assertRaises(Refused):
            self.occ.recover_dead("x1", cur.generation)
        self.untouched(cur)

    def late_exit_row(self):
        return [{"chair": "x1", "generation": 1, "pid": 99, "created": 5, "boot_id": "b",
                 "result": "NOT stopped: still running 5.0s after TerminateProcess"}]

    def test_a_row_whose_process_exited_after_the_boot_wait_is_proven_gone(self):
        """orch#114: the boot's 5 s wait timed out on a process still tearing down; the row is re-read now, so a late
        exit (or a pid another process holds) clears it. The re-read is read-only: nothing is ended."""
        for state in ("gone", "reused"):
            with self.subTest(state=state):
                cur = self.codexed()
                self.occ.swept(self.late_exit_row())
                with mock.patch("room.room_stop.identity_state", return_value=state) as read:
                    self.assertTrue(self.occ.dead_proof("x1", cur)[0])
                read.assert_called_once_with(99, 5)

    def test_a_row_still_live_or_unreadable_stays_blocked(self):
        for state in ("live", "unreadable"):
            with self.subTest(state=state):
                cur = self.codexed()
                self.occ.swept(self.late_exit_row())
                with mock.patch("room.room_stop.identity_state", return_value=state):
                    ok, why = self.occ.dead_proof("x1", cur)
                self.assertFalse(ok)
                self.assertIn("still running", why)

    def test_another_chairs_unresolved_row_does_not_block_this_one(self):
        cur = self.codexed()
        self.occ._sweep = [{"chair": "other", "generation": 1, "pid": 99, "result": "NOT stopped: x"}]
        self.assertTrue(self.occ.dead_proof("x1", cur)[0])

    def test_an_adapter_that_cannot_prove_an_exit_proves_nothing(self):
        cur = self.dead()
        with mock.patch.object(Adapter, "exited", None):
            self.assertIn("cannot prove", self.occ.dead_proof("x1", cur)[1])
        with mock.patch.object(Adapter, "exited", side_effect=OSError("denied")):
            ok, why = self.occ.dead_proof("x1", cur)
        self.assertFalse(ok)
        self.assertIn("denied", why)


class Proof(Base):
    def assert_vacated(self, cur):
        self.assertIsNone(self.occ.ref("x1"))
        self.assertEqual(self.chairs.generations("x1"), set(), "its credential is revoked")
        self.assertEqual(self.chairs.claims(), {})
        self.assertEqual(self.events("occupant_stopping")[-1]["meta"]["how"], "recover dead")
        vac = self.events("occupant_vacated")[-1]["meta"]
        self.assertEqual((vac["generation"], vac["why"], vac["how"]), (cur.generation, "process gone", "recover dead"))
        self.assertEqual(self.row()["state"], "vacant")

    def test_a_handle_whose_process_exited_is_released_then_a_vacant_only_start_takes_a_new_generation(self):
        cur = self.dead()
        self.assertEqual(self.occ.recover_dead("x1", cur.generation), {"recovered": cur.generation})
        self.assert_vacated(cur)
        echo = self.occ.spawn("x1", ORIGIN, vacant_only=True)
        self.assertEqual(echo["generation"], cur.generation + 1)

    def test_a_codex_seat_with_no_handle_and_a_clean_sweep_is_released(self):
        cur = self.seated()
        cur.handle = None
        self.a.resumes_at_boot = True
        self.occ.swept([{"chair": "x1", "generation": 1, "pid": 9, "boot_id": "b", "result": "gone"}])
        self.assertEqual(self.occ.recover_dead("x1", cur.generation), {"recovered": cur.generation})
        self.assert_vacated(cur)

    def test_the_release_is_finished_before_it_returns_even_with_a_threaded_stopper(self):
        cur = self.dead()
        self.occ = self.occupancy(hold=True)
        self.occ._set("x1", "current", cur)
        self.occ.recover_dead("x1", cur.generation)
        self.assertEqual(self.held, [], "nothing was handed to the stopper thread")
        self.assertIsNone(self.occ.ref("x1"))

    def test_a_flight_past_the_deadline_is_abandoned_and_the_release_goes_on(self):
        cur = self.dead()
        self.occ._flights["x1"] = Flight(cur.generation, "resume", time.time() - SPAWN_DEADLINE_S - 1, None)
        self.occ.recover_dead("x1", cur.generation)
        self.assertEqual(self.events("occupant_spawn_abandoned")[-1]["meta"]["generation"], cur.generation)
        self.assertNotIn("x1", self.occ._flights)
        self.assert_vacated(cur)

    def test_a_release_whose_stop_does_not_prove_leaves_the_seat_current(self):
        cur = self.dead()
        self.a.refuse_stop = "the pane would not die"
        with self.assertRaises(Refused) as cm:
            self.occ.recover_dead("x1", cur.generation)
        self.assertIn("did not prove", str(cm.exception))
        self.assertIs(self.occ.ref("x1"), cur)
        self.assertFalse(cur.stopping)
        self.assertEqual(self.events("occupant_vacated"), [])


class StreamOrigin(Base):
    """orch#238: an ex-stream occupant now under a pane adapter holds a handle the adapter cannot read or stop. The room's own
    spawn record ("... stream up, pid N") plus a pid that is NOT FOUND proves it gone; adapter.stop is then never called."""

    def stream_seat(self, pid=GONE_PID, host="stream"):
        """Seated while the adapter reports `host` (the spawn event says "<host> up"), then it reads as a pane adapter again."""
        self.a.host, self.a.pid = host, pid
        cur = self.seated()
        self.a.host = "app-server"
        return cur

    def refused(self, cur, text):
        with mock.patch.object(Adapter, "stop") as stop, self.assertRaises(Refused) as cm:
            self.occ.recover_dead("x1", cur.generation)
        self.assertIn(text, str(cm.exception))
        stop.assert_not_called()
        self.untouched(cur)

    def test_a_stream_proven_gone_pid_is_released_with_adapter_stop_never_called(self):
        cur = self.stream_seat()
        with mock.patch.object(Adapter, "stop") as stop:
            self.assertEqual(self.occ.recover_dead("x1", cur.generation), {"recovered": cur.generation})
        stop.assert_not_called()
        self.assertIsNone(self.occ.ref("x1"))
        self.assertEqual(self.chairs.generations("x1"), set(), "its credential is revoked")
        vac = self.events("occupant_vacated")[-1]["meta"]
        self.assertEqual(vac["result"], {"stopped": cur.generation, "gone_by_pid": GONE_PID, "proven": True})
        self.assertEqual(self.row()["state"], "vacant")

    def test_a_live_pid_is_refused(self):
        cur = self.stream_seat(pid=os.getpid())                  # positive control for the proof: a live process
        self.refused(cur, "still running")

    def test_an_unreadable_pid_is_refused(self):
        cur = self.stream_seat()
        with mock.patch("room.room_stop.pid_state", return_value="unreadable"):
            self.refused(cur, "still running")

    def test_a_legacy_pane_row_with_no_stream_record_is_refused(self):
        cur = self.stream_seat(host="app-server")                # its spawn event says "app-server up": no stream origin
        self.refused(cur, "still running")

    def test_a_newer_spawn_event_for_the_same_generation_outranks_the_stream_one(self):
        cur = self.stream_seat()
        self.occ._event("x1", "spawn", f"resume x1: app-server up, pid {GONE_PID}, session abc, generation {cur.generation}",
                        action="resume", pid=GONE_PID, generation=cur.generation)
        self.refused(cur, "still running")

    def test_another_pid_in_the_event_is_refused(self):
        cur = self.stream_seat()
        cur.echo["pid"] = GONE_PID - 1                           # the row and the stream record no longer agree
        self.refused(cur, "still running")

    def test_a_row_with_a_runtime_is_a_pane_not_a_stream_row(self):
        cur = self.stream_seat()
        cur.echo["runtime"] = "pane"
        self.refused(cur, "still running")

    def test_a_stream_adapter_itself_still_stops_through_its_adapter(self):
        cur = self.stream_seat()
        self.a.host = "stream"                                   # the adapter can read its own handle: the normal stop runs
        with mock.patch.object(Adapter, "stop", wraps=self.a.stop) as stop:
            self.occ.recover_dead("x1", cur.generation)
        stop.assert_called_once()
        self.assertIsNone(self.occ.ref("x1"))


class Recovery(Base):
    """The one predicate the roster reads."""

    def test_a_proven_dead_seat_offers_both_verbs(self):
        cur = self.dead()
        self.assertEqual(self.occ.recovery("x1"), {"generation": cur.generation, "resume": True, "fresh": True, "blocked": None})
        self.untouched(cur)                                    # read-only

    def test_a_live_seat_offers_neither_and_says_why(self):
        cur = self.seated()
        got = self.occ.recovery("x1")
        self.assertEqual((got["resume"], got["fresh"]), (False, False))
        self.assertIn("still running", got["blocked"])
        self.untouched(cur)

    def test_a_seat_with_no_session_offers_only_fresh(self):
        cur = self.dead()
        cur.session_id = None
        got = self.occ.recovery("x1")
        self.assertEqual((got["resume"], got["fresh"], got["blocked"]), (False, True, None))

    def test_an_old_flight_does_not_block_the_read_and_is_not_abandoned_by_it(self):
        cur = self.dead()
        self.occ._flights["x1"] = Flight(cur.generation, "resume", time.time() - SPAWN_DEADLINE_S - 1, None)
        self.assertIsNone(self.occ.recovery("x1")["blocked"])
        self.assertIn("x1", self.occ._flights)

    def test_a_chair_mid_transition_reads_blocked_without_waiting(self):
        cur = self.dead()
        got = []
        with self.occ._chair("x1"):
            t = threading.Thread(target=lambda: got.append(self.occ.recovery("x1")))
            t.start()
            t.join(5)
        self.assertFalse(t.is_alive(), "the read never waited on the chair's lock")
        self.assertIn("changing", got[0]["blocked"])

    def test_a_vacant_chair_has_no_occupant_to_recover(self):
        self.assertIn("no occupant", self.occ.recovery("x1")["blocked"])


class SeatState(Base):
    """seat_state (orch#137): the one guarded read behind the Steward's down alarm; only "up" is evidence a seat came back."""

    def test_the_four_answers(self):
        self.assertEqual(self.occ.seat_state("x1"), "vacant")
        cur = self.dead()
        self.assertEqual(self.occ.seat_state("x1"), "dead")
        self.untouched(cur)                                    # read-only
        self.assertEqual(self.occ.seat_state("x1"), "dead")

    def test_a_live_process_is_up(self):
        self.seated()
        self.assertEqual(self.occ.seat_state("x1"), "up")

    def test_no_exit_proof_is_not_a_live_proof(self):
        """A handle whose process identity is unavailable reads exited() False ("proves nothing") while its adapter reports no live word:
        that is unknown, never up, so it cannot end a down episode."""
        cur = self.seated()
        for word in (None, "unreadable", "gone"):
            with self.subTest(word=word):
                self.a.states[id(cur.handle)] = word
                self.assertIsNone(self.occ.seat_state("x1"))
        self.a.states[id(cur.handle)] = "busy"
        self.assertEqual(self.occ.seat_state("x1"), "up")

    def test_a_chair_mid_transition_is_unknown_without_waiting(self):
        self.dead()
        got = []
        with self.occ._chair("x1"):
            t = threading.Thread(target=lambda: got.append(self.occ.seat_state("x1")))
            t.start()
            t.join(5)
        self.assertFalse(t.is_alive(), "the read never waited on the chair's lock")
        self.assertEqual(got, [None])

    def test_a_spawn_in_flight_is_not_vacant(self):
        self.occ._flights["x1"] = Flight(1, "spawn", time.time(), None)
        self.assertIsNone(self.occ.seat_state("x1"))


class Verbs(Base):
    def test_fresh_takes_the_next_generation(self):
        cur = self.dead()
        echo = self.occ.recover("x1", cur.generation, "fresh", ORIGIN)
        self.assertEqual((echo["generation"], echo["action"]), (cur.generation + 1, "spawn"))

    def test_resume_keeps_the_generation_and_the_session(self):
        cur = self.dead()
        echo = self.occ.recover("x1", cur.generation, "resume", ORIGIN)
        self.assertEqual((echo["generation"], echo["action"], echo["session_id"]), (cur.generation, "resume", cur.session_id))

    def test_resume_with_no_session_is_refused_before_anything_is_released(self):
        cur = self.dead()
        cur.session_id = None
        with self.assertRaises(Refused) as cm:
            self.occ.recover("x1", cur.generation, "resume", ORIGIN)
        self.assertIn("no session", str(cm.exception))
        self.untouched(cur)

    def test_a_failed_resume_leaves_the_chair_vacant_and_never_starts_fresh(self):
        cur = self.dead()
        spawned = len(self.a.spawned)
        self.a.fail = "the thread would not load"
        with self.assertRaises(AdapterError):
            self.occ.recover("x1", cur.generation, "resume", ORIGIN)
        self.assertEqual(len(self.a.spawned), spawned, "no second process was started")
        self.assertIsNone(self.occ.ref("x1"))
        self.assertEqual(self.row()["state"], "vacant")

    def test_a_failed_resume_then_the_vacant_only_retry_never_moves_the_stop_epoch(self):
        """P23-235: the self-heal's act is exactly this pair; neither is a stop, so neither cancels its own episode."""
        cur = self.dead()
        self.a.fail = "the thread would not load"
        with self.assertRaises(AdapterError):
            self.occ.recover("x1", cur.generation, "resume", ORIGIN)
        self.a.fail = None
        echo = self.occ.spawn("x1", ORIGIN, resume=True, by="room", vacant_only=True)
        self.assertEqual((echo["action"], echo["generation"]), ("resume", cur.generation))
        self.assertEqual(self.occ.stop_epoch("x1"), 0)

    def test_an_unknown_action_is_refused_and_touches_nothing(self):
        cur = self.dead()
        with self.assertRaises(Refused):
            self.occ.recover("x1", cur.generation, "reboot", ORIGIN)
        self.untouched(cur)


class SelfHeal(Base):
    """P23-235: steward_heal.Heal's act through the REAL Occupancy: a Stop between the heal's last read and Occupancy's admission is
    refused by the guard under the chair's lock, a failed resume's vacancy is retried, and a Stop on it keeps it down."""

    def heal(self, during=None):
        self.clk, self.rows = [1000.0], []

        def act(oc, guard):
            if during:
                during()
            return steward_heal.resume(self.occ, ORIGIN, oc, guard)
        return steward_heal.Heal(act, self.occ.stop_epoch, lambda text, meta: self.rows.append(text), clock=lambda: self.clk[0])

    def test_a_stop_between_the_last_read_and_admission_vacates_and_starts_nothing(self):
        cur = self.dead()
        spawned = len(self.a.spawned)

        def stop():
            with contextlib.suppress(Refused):                   # the stop's own verdict is not the point: its bump is
                self.occ.stop("x1", cur.generation, exact_current=True)
        h = self.heal(stop)
        self.assertFalse(h.step("x1", "dead"))
        self.assertEqual(len(self.a.spawned), spawned, "the guard refused before anything was started")
        self.assertIsNone(self.occ.ref("x1"))
        self.assertIsNone(h.ep)
        self.assertIn("a stop landed during the attempt (Fenced)", self.rows[-1])

    def test_a_failed_resume_s_vacancy_is_retried_through_the_real_occupancy(self):
        cur = self.dead()
        self.a.fail = "the thread would not load"
        h = self.heal()
        self.assertTrue(h.step("x1", "dead"))
        self.assertIsNone(self.occ.ref("x1"))
        self.a.fail = None
        self.clk[0] += 60
        self.assertTrue(h.step("x1", "vacant"))
        ref = self.occ.ref("x1")
        self.assertEqual((ref.generation, ref.session_id), (cur.generation, cur.session_id))
        self.assertTrue(h.ep["started"])

    def test_a_stop_on_the_vacancy_its_failed_resume_left_keeps_the_seat_down(self):
        cur = self.dead()
        self.a.fail = "the thread would not load"
        h = self.heal()
        h.step("x1", "dead")
        spawned = len(self.a.spawned)
        self.a.fail = None
        with self.assertRaises(Refused):                         # nothing to stop, but the owner's click on this generation counts
            self.occ.stop("x1", cur.generation, exact_current=True)
        self.clk[0] += 60
        self.assertFalse(h.step("x1", "vacant"))
        self.assertEqual((len(self.a.spawned), self.occ.ref("x1")), (spawned, None))
        self.assertIsNone(h.ep)

    def restarted(self, swept=()):
        """A daemon restart: a fresh Occupancy over the same durable rows, its boot sweep read back (`swept`: rows, or None unreadable),
        and a fresh Heal that knows nothing of any earlier episode."""
        self.occ = self.occupancy()
        self.occ.restore()
        self.occ.swept(None if swept is None else list(swept))
        h = self.heal()
        h.left_vacant = self.occ.own_vacancy
        return h

    def test_p38_23_a_seat_a_recover_left_vacant_is_started_after_a_restart_with_no_episode(self):
        cur = self.dead()
        self.occ.recover_dead("x1", cur.generation, resume=True)       # the 11-30 shape: vacated "recover dead", nothing started
        self.assertEqual(self.seating.last("x1")["vacated"]["how"], "recover dead")
        h = self.restarted()
        self.assertTrue(h.step("x1", "vacant"))
        ref = self.occ.ref("x1")
        self.assertEqual((ref.generation, ref.session_id), (cur.generation, cur.session_id))
        self.assertTrue(h.ep["started"])

    def test_p38_23_an_explicit_stop_before_the_restart_keeps_the_seat_down(self):
        cur = self.seated()
        self.occ.stop("x1", cur.generation)
        self.assertEqual(self.seating.last("x1")["vacated"]["how"], "stop")
        spawned = len(self.a.spawned)
        h = self.restarted()
        self.assertFalse(h.step("x1", "vacant"))
        self.assertEqual((len(self.a.spawned), self.occ.ref("x1")), (spawned, None))

    def test_p38_23_a_stop_after_the_restart_fences_the_start_under_the_chair_lock(self):
        cur = self.dead()
        self.occ.recover_dead("x1", cur.generation, resume=True)
        spawned = len(self.a.spawned)
        h = self.restarted()
        self.occ._stops["x1"] = 1                                       # what Occupancy.stop bumps for a stop naming this chair
        self.assertFalse(h.step("x1", "vacant"), "epoch moved since the last up read (0): no episode")
        self.assertEqual(len(self.a.spawned), spawned)

    def test_p38_23_own_vacancy_needs_a_clean_sweep_that_ran(self):
        cur = self.dead()
        self.occ.recover_dead("x1", cur.generation, resume=True)
        self.occ = self.occupancy()
        self.occ.restore()
        self.assertFalse(self.occ.own_vacancy("x1"), "no sweep on record (_sweep False)")
        self.occ.swept(None)
        self.assertFalse(self.occ.own_vacancy("x1"), "the ledger was unreadable (_sweep None)")
        live = {"chair": "x1", "generation": 1, "pid": 99, "boot_id": "b", "result": "NOT stopped: access denied"}
        with mock.patch("room.room_stop.identity_state", return_value="live"):
            self.occ.swept([live])
            self.assertFalse(self.occ.own_vacancy("x1"), "an app-server of it is still running")
        with mock.patch("room.room_stop.identity_state", return_value="gone"):
            self.assertTrue(self.occ.own_vacancy("x1"), "the identity re-read finds it gone")
        self.occ.swept([])
        self.assertTrue(self.occ.own_vacancy("x1"))

    def test_p38_23_a_failed_resume_recover_keeps_the_intent_and_restarts(self):
        cur = self.dead()
        self.a.fail = "the thread would not load"
        with self.assertRaises(AdapterError):
            self.occ.recover("x1", cur.generation, "resume", ORIGIN)
        self.a.fail = None
        self.assertIs(self.seating.last("x1")["vacated"]["resume"], True)
        self.assertTrue(self.restarted().step("x1", "vacant"))
        self.assertEqual(self.occ.ref("x1").session_id, cur.session_id)

    def test_p38_23_a_failed_fresh_recover_is_never_resumed_after_a_restart(self):
        """F2: the owner chose fresh, the start failed; the heal must not fall back to the session he abandoned."""
        cur = self.dead()
        self.a.fail = "the vendor ceiling"
        with self.assertRaises(AdapterError):
            self.occ.recover("x1", cur.generation, "fresh", ORIGIN)
        self.a.fail = None
        self.assertIs(self.seating.last("x1")["vacated"]["resume"], False)
        spawned = len(self.a.spawned)
        self.assertFalse(self.restarted().step("x1", "vacant"))
        self.assertEqual((len(self.a.spawned), self.occ.ref("x1")), (spawned, None))

    def test_p38_23_a_stop_on_the_vacancy_survives_a_restart(self):
        """F1: the stop bumps only the in-memory epoch; its durable record is the row, so a fresh Heal at epoch 0 still starts nothing."""
        cur = self.dead()
        self.a.fail = "the thread would not load"
        with self.assertRaises(AdapterError):
            self.occ.recover("x1", cur.generation, "resume", ORIGIN)
        self.a.fail = None
        with self.assertRaises(Refused):                         # nothing to stop, but the owner's click on this generation counts
            self.occ.stop("x1", cur.generation, exact_current=True)
        self.assertIs(self.seating.last("x1")["vacated"]["resume"], False)
        spawned = len(self.a.spawned)
        h = self.restarted()
        self.assertEqual(self.occ.stop_epoch("x1"), 0, "the restart forgot the epoch")
        self.assertFalse(h.step("x1", "vacant"))
        self.assertEqual((len(self.a.spawned), self.occ.ref("x1")), (spawned, None))

    def test_p38_23_a_stop_that_abandons_the_heals_flight_survives_a_restart(self):
        """F1's own path: the resume is in flight when the owner stops that generation; stop() returns on the abandon branch, not the refusal one."""
        cur = self.dead()
        self.occ.recover_dead("x1", cur.generation, resume=True)
        self.occ._flights["x1"] = Flight(cur.generation, "resume", time.time(), None)
        self.assertEqual(self.occ.stop("x1", cur.generation), {"stopping": cur.generation, "abandoned": cur.generation})
        self.assertIs(self.seating.last("x1")["vacated"]["resume"], False)
        spawned = len(self.a.spawned)
        self.assertFalse(self.restarted().step("x1", "vacant"))
        self.assertEqual((len(self.a.spawned), self.occ.ref("x1")), (spawned, None))

    def test_p38_23_a_stop_while_the_release_has_dropped_the_lock_is_not_published_over(self):
        """The gap between _begin_stop and _finish_stop: the row is not vacated yet, so the stop's own flip finds nothing to write."""
        cur = self.dead()
        finish = self.occ._finish_stop

        def stop_in_the_gap(*args, **kwargs):
            with contextlib.suppress(Refused):                   # already stopping: refused, but its epoch bump counts
                self.occ.stop("x1", cur.generation, exact_current=True)
            return finish(*args, **kwargs)
        with mock.patch.object(self.occ, "_finish_stop", stop_in_the_gap):
            self.occ.recover_dead("x1", cur.generation, resume=True)
        self.assertIs(self.seating.last("x1")["vacated"]["resume"], False)
        spawned = len(self.a.spawned)
        self.assertFalse(self.restarted().step("x1", "vacant"))
        self.assertEqual(len(self.a.spawned), spawned)

    def test_p38_23_a_vendor_changed_seat_and_an_older_row_without_the_key_do_not_refill(self):
        cur = self.dead()
        self.occ.recover_dead("x1", cur.generation, resume=True)
        self.occ.swept([])
        self.assertTrue(self.occ.own_vacancy("x1"))
        self.seating.update("x1", fresh_required=True)
        self.assertFalse(self.occ.own_vacancy("x1"), "spawn refuses its resume by name: the alarm, not a retry loop")
        self.seating.update("x1", fresh_required=None)
        vacated = dict(self.seating.last("x1")["vacated"])
        del vacated["resume"]
        self.seating.update("x1", vacated=vacated)
        self.assertFalse(self.occ.own_vacancy("x1"), "a row written before the flag has no recorded intent")

    def test_p38_23_a_live_occupant_or_a_never_seated_chair_is_not_an_own_vacancy(self):
        self.assertFalse(self.occ.own_vacancy("x1"), "never seated: the existing alarm")
        self.seated()
        self.occ.swept([])
        self.assertFalse(self.occ.own_vacancy("x1"), "a live occupant")


class Route(Base):
    """POST /api/chair/recover over HTTP: browser token, {chair, generation, action} exactly."""

    def setUp(self):
        super().setUp()
        self.srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs,
                               seating=self.seating, adapters={"x1": self.a}, occupancy=self.occ)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, body, token="browser-token"):
        req = urllib.request.Request(self.url + "/api/chair/recover", method="POST", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **({"X-Room-Token": token} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def job(self, body):
        """POST a body that passes the route's own checks -> 202, then the job's terminal row from GET /api/spawns."""
        status, out = self.post(body)
        self.assertEqual(status, 202, out)
        end = time.monotonic() + 10
        while time.monotonic() < end:
            row = self.srv.spawnjobs.report()["latest"].get(out["chair"]) or {}
            if row.get("id") == out["accepted"] and row.get("state") != "running":
                return row
            time.sleep(0.01)
        self.fail("the recover job never ended")

    def test_the_route(self):
        cur = self.seated()
        g = cur.generation
        ok = {"chair": "x1", "generation": g, "action": "fresh"}
        self.assertEqual(self.post(ok, token=None)[0], 403)
        self.assertEqual(self.post({"chair": "x1", "generation": g})[0], 400)
        self.assertEqual(self.post(dict(ok, extra=1))[0], 400)
        self.assertEqual(self.post(dict(ok, action="reboot"))[0], 400)
        self.assertEqual(self.post(dict(ok, generation="1"))[0], 400)
        self.assertEqual(self.post(dict(ok, chair="nobody"))[0], 404)
        # What reaches occupancy.recover is ADMITTED (oc#242): 202, and a refusal is the job's one result with its status.
        row = self.job(dict(ok, generation=g + 1))
        self.assertEqual((row["ok"], row["status"]), (False, 409))
        row = self.job(ok)                                       # alive: no proof
        self.assertEqual((row["ok"], row["status"]), (False, 409))
        self.assertIn("still running", row["detail"])
        self.untouched(cur)
        cur.handle.alive = False
        row = self.job(ok)
        self.assertEqual((row["ok"], row["echo"]["generation"], row["echo"]["action"]), (True, g + 1, "spawn"))


if __name__ == "__main__":
    unittest.main()
