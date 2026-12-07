"""orch#105 / P23-43: the wake_held instrument (occupancy.Occupancy._wake_held, bridge.waiting_mail, adapter.pane_drawn).

One row says why a chair with old waiting mail was not woken this pass, from each early return in Occupancy.pass_. It is
metadata only: a system event with no refs, so it is not mail, wakes nobody and opens no gate. Nothing here changes a wake.

    python -m unittest room.tests.test_wake_held
"""
import json
import pathlib
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

from room import adapter, agenthours, bridge, db, roomconfig
from room.occupancy import QUIET_WAKE_S, WAKE_HELD_MIN_S, WAKE_HELD_SCAN_S, WAKE_HELD_THROTTLE_S, Occupancy
from room.store import Store

ARC = "T_arc"
FLOOR = 1.0


class WakeHeld(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self._tmp = tempfile.TemporaryDirectory()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.log.close)
        self.now = time.time()
        self.seat = {"session_id": "S1", "generation": 1}
        seating = types.SimpleNamespace(last=lambda chair: self.seat)
        room = types.SimpleNamespace(store=self.store, log=self.log, _arc=lambda chair: ARC)
        self.relay = False
        self.occ = Occupancy(seating, {}, None, room, clock=lambda: self.now, relay_seated=lambda chair: self.relay)
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex")}))
        self.addCleanup(roomconfig.freeze, was)
        self.waker = types.SimpleNamespace(pass_=Mock(return_value=None))
        floor = patch("room.occupancy.bridge.mail_floor", return_value=FLOOR)
        floor.start()
        self.addCleanup(floor.stop)

    def mail(self, to="x1", frm="oc", kind="say"):
        return db.record(self.log, self.store, frm=frm, to=[to], kind=kind, arc=ARC, body="held")

    def run_pass(self, seen="idle", pending=False, wakeable=True, generation=1):
        """One pass_ with the lifecycle upkeep stubbed and the chair's state as given. generation=None: no occupant."""
        current = None if generation is None else types.SimpleNamespace(generation=generation, session_id="S1", handle=None, since=0)
        upkeep = dict.fromkeys(("_sync_migration", "_bridge_mail", "_check_submitted", "_check_wake_submitted", "_watch_boot",
                                "_advance", "_promote_waiting", "ignite"), Mock())
        with patch.multiple(self.occ, state=Mock(return_value=seen), pending=Mock(return_value=pending),
                            wakeable=Mock(return_value=wakeable), ref=Mock(side_effect=lambda chair, role="current": current if role == "current" else None), _codex=Mock(return_value=False),
                            since_of=Mock(return_value=0), **upkeep):
            self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)

    def rows(self):
        with self.store.lock:
            evs = sorted(self.store.events.values(), key=lambda e: e["seq"])
        return [e for e in evs if (e.get("meta") or {}).get("event") == "wake_held"]

    def old(self):
        """Mail, then the clock past the age floor."""
        self.mail()
        self.now = time.time() + WAKE_HELD_MIN_S + 30

    # ---- every early return, with old mail ---------------------------------------------------------
    def test_relay_seated_pending_not_live_not_wakeable_and_waker_none_each_say_their_reason(self):
        self.old()
        self.relay = True
        with patch.object(self.occ, "room_owned", return_value=False):      # a declaration only counts before room admission
            self.run_pass()
        self.relay = False
        self.run_pass(seen="gone")
        self.run_pass(seen=None)
        self.run_pass(seen="idle", pending=True)
        self.run_pass(seen="busy", wakeable=False)
        self.run_pass(seen="idle", wakeable=True)
        self.assertEqual([r["meta"]["reason"] for r in self.rows()],
                         ["relay_seated", "state_gone", "state_none", "pending_ignition", "not_wakeable", "waker_none"])

    def test_row_carries_the_chair_generation_state_wakeable_quiet_unread_and_age(self):
        self.old()
        self.run_pass(seen="busy", wakeable=False)
        (row,) = self.rows()
        meta = row["meta"]
        self.assertEqual((meta["chair"], meta["held_generation"], meta["state"], meta["wakeable"], meta["unread"]),
                         ("x1", 1, "busy", False, 1))
        self.assertNotIn("generation", meta)                  # agenthours folds that key into a lifecycle start
        self.assertGreaterEqual(meta["oldest_age_s"], WAKE_HELD_MIN_S)
        self.assertIn("quiet_s", meta)

    def test_state_row_carries_the_raw_state_and_drawn_beside_it(self):
        self.old()
        with patch.object(self.occ, "_pane_drawn", return_value=False):
            self.run_pass(seen="starting", wakeable=False)          # `starting` is LIVE: it reaches the wake branch
            self.run_pass(seen="unreadable")
        starting, unreadable = self.rows()
        self.assertEqual(("not_wakeable", "starting", False),
                         (starting["meta"]["reason"], starting["meta"]["state"], starting["meta"]["drawn"]))
        self.assertEqual(("state_unreadable", "unreadable", False),
                         (unreadable["meta"]["reason"], unreadable["meta"]["state"], unreadable["meta"]["drawn"]))

    # ---- silence ------------------------------------------------------------------------------------
    def test_no_mail_and_young_mail_record_nothing(self):
        self.run_pass(seen="busy", wakeable=False)
        self.mail()
        self.now = time.time() + WAKE_HELD_MIN_S - 30
        self.run_pass(seen="busy", wakeable=False)
        self.assertEqual(self.rows(), [])

    def test_a_throttled_repeat_is_silent_until_the_window_passes_and_a_new_reason_or_generation_speaks(self):
        self.old()
        self.run_pass(seen="busy", wakeable=False)
        self.run_pass(seen="busy", wakeable=False)
        self.assertEqual(len(self.rows()), 1)
        self.run_pass(seen="gone")
        self.assertEqual(len(self.rows()), 2)
        self.run_pass(seen="busy", wakeable=False, generation=2)
        self.assertEqual(self.rows()[-1]["meta"]["held_generation"], 2)
        self.now += WAKE_HELD_THROTTLE_S + 1
        self.run_pass(seen="busy", wakeable=False)
        self.assertEqual(len(self.rows()), 4)

    def test_mail_to_another_chair_is_not_this_chairs_waiting_mail(self):
        self.mail(to="other")
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.run_pass(seen="busy", wakeable=False)
        self.assertEqual(self.rows(), [])

    # ---- the row is not mail and the pass is unchanged ----------------------------------------------
    def test_the_row_is_system_without_refs_so_it_is_no_mail_and_no_gate_key(self):
        self.old()
        before = self.store.key_revision(("mail_to", ARC, "x1"), ("mail",))
        self.run_pass(seen="busy", wakeable=False)
        (row,) = self.rows()
        self.assertEqual((row["kind"], row.get("refs") or []), ("system", []))
        self.assertEqual(self.store.key_revision(("mail_to", ARC, "x1"), ("mail",)), before)
        self.assertNotIn(row["id"], [e["id"] for e in bridge.unread(self.store, "x1", FLOOR)])

    def test_the_wake_path_is_called_with_the_same_arguments_and_its_result_is_not_touched(self):
        self.old()
        self.waker.pass_.return_value = "typed"
        self.run_pass(seen="busy", wakeable=False)
        (call,) = self.waker.pass_.call_args_list
        self.assertEqual((call.kwargs["idle"], call.kwargs["since"], call.kwargs["generation"], call.kwargs["session"]),
                         (False, FLOOR, 1, "S1"))
        self.assertEqual(self.rows(), [])                     # a wake that typed is not a held chair

    def test_a_failing_recorder_never_stops_the_pass(self):
        self.old()
        with patch("room.occupancy.bridge.waiting_mail", side_effect=RuntimeError("boom")):
            self.run_pass(seen="busy", wakeable=False)
        self.waker.pass_.assert_called_once()
        self.assertEqual(self.rows(), [])
        self.assertIn("wake_held:x1", self.store.errors)

    # ---- the f-r remedies (qc_a 584562) ---------------------------------------------------------------
    def test_f1_an_empty_or_young_look_backs_off_30s_and_the_age_floor_still_decides(self):
        with patch("room.occupancy.bridge.waiting_mail", wraps=bridge.waiting_mail) as scan:
            for _ in range(5):
                self.run_pass(seen="busy", wakeable=False)
            self.assertEqual(scan.call_count, 1)                    # no mail: one look, then quiet
            self.mail()
            self.now = time.time() + WAKE_HELD_SCAN_S + 1
            self.run_pass(seen="busy", wakeable=False)
            self.assertEqual((scan.call_count, self.rows()), (2, []))   # young mail: looked, nothing to say
            self.now += WAKE_HELD_MIN_S
            self.run_pass(seen="busy", wakeable=False)
            self.assertEqual((scan.call_count, len(self.rows())), (3, 1))   # old now, and the row lands

    def test_f2_no_occupant_means_no_scan_and_no_row(self):
        self.old()
        with patch("room.occupancy.bridge.waiting_mail") as scan:
            self.run_pass(seen=None, generation=None)          # a chair with no occupant reads state None
            self.occ._wake_held("x1", self.store, "relay_seated")      # and so does the relay-seated branch's call
        scan.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_f3_the_row_never_seeds_a_lifecycle_start_in_the_tracker_live_or_on_replay(self):
        path = pathlib.Path(self._tmp.name) / "arc.json"
        db.record(self.log, self.store, frm="room", to=["x1"], kind="system", arc=ARC, body="control",
                  meta={"event": "probe", "chair": "x1", "generation": 7})     # any system row with chair+generation
        self.assertIn((ARC, "x1", 7), agenthours.Tracker(self.log, path).starts)    # the instrument sees a producer
        self.old()
        self.run_pass(seen="busy", wakeable=False)
        (row,) = self.rows()
        tracker = agenthours.Tracker(self.log, path)                                # the boot replay of the real log
        self.assertNotIn((ARC, "x1", 1), tracker.starts)
        tracker._fold(row["source"]["rowid"] + 1, row["ts"], ARC, row["meta"])      # and the live fold
        self.assertNotIn((ARC, "x1", 1), tracker.starts)

    def test_f4_a_clean_pass_clears_only_its_own_chairs_error(self):
        self.old()
        self.store.set_error("wake_held:y1", "RuntimeError: other chair")
        with patch("room.occupancy.bridge.waiting_mail", side_effect=RuntimeError("boom")):
            self.run_pass(seen="busy", wakeable=False)
        self.assertIn("wake_held:x1", self.store.errors)
        self.run_pass(seen="busy", wakeable=False)
        self.assertEqual(sorted(k for k in self.store.errors if k.startswith("wake_held")), ["wake_held:y1"])
        self.assertEqual(len(self.rows()), 1)

    def test_f5_a_failed_write_keeps_the_row_pending_and_does_not_spend_the_throttle(self):
        self.old()
        with patch.object(self.occ, "_event", side_effect=OSError("disk")):
            self.run_pass(seen="busy", wakeable=False)
        self.assertEqual(self.rows(), [])
        self.assertIn("wake_held:x1", self.store.errors)
        self.run_pass(seen="busy", wakeable=False)               # same clock: the retry is not held back
        self.assertEqual(len(self.rows()), 1)
        self.run_pass(seen="busy", wakeable=False)               # and now the 300 s throttle holds
        self.assertEqual(len(self.rows()), 1)

    # ---- P19-93: the predecessor's wake row -----------------------------------------------------------
    def prev_pass(self, state="busy", pending=True, outcome="not_idle", typed=None, generation=3, quiet=None, adapter=None,
                  steer_wanted=False):
        """One pass_ whose current chair is quiet and whose predecessor (x1.prev, generation 3) is in `state`, its exchange pending or not.
        quiet=None: wakeable is stubbed to the idle gate. quiet=<seconds>: the real Occupancy.wakeable, with the predecessor's
        occupant seated that long ago and `adapter` (default a Claude one) as its vendor; steer_wanted flags the CURRENT chair's steer."""
        self.seat["prev"] = {"generation": generation, "lease_open": True, **({"exchange": {"status": "pending"}} if pending else {})}
        self.waker.pass_.return_value = typed
        self.waker.outcome = {"x1.prev": outcome}
        current = types.SimpleNamespace(generation=1, session_id="S1", handle=None, since=0)
        prev = types.SimpleNamespace(generation=generation, session_id="P1", handle=None,
                                     since=0 if quiet is None else self.now - quiet)
        upkeep = dict.fromkeys(("_sync_migration", "_bridge_mail", "_check_submitted", "_check_wake_submitted", "_watch_boot",
                                "_advance", "_promote_waiting", "ignite"), Mock())
        if quiet is None:
            upkeep["wakeable"] = Mock(side_effect=lambda address, seen: seen == "idle")
        else:
            self.occ._started = 0
            upkeep["_ad"] = Mock(return_value=adapter or types.SimpleNamespace(vendor="claude"))
        if steer_wanted:
            self.occ._steer_wanted.add("x1")
        with patch.multiple(self.occ, state=Mock(side_effect=lambda address: state if address == "x1.prev" else "idle"),
                            pending=Mock(return_value=False), _codex=Mock(return_value=False),
                            ref=Mock(side_effect=lambda chair, role="current": current if role == "current" else prev),
                            since_of=Mock(return_value=FLOOR), **upkeep):
            self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)

    def prev_idle_args(self):
        """The `idle` the Waker was handed for x1.prev, one per pass."""
        return [c.kwargs["idle"] for c in self.waker.pass_.call_args_list if c.args[2] == "x1.prev"]

    def prev_rows(self):
        return [r for r in self.rows() if r["meta"].get("slot") == "prev"]

    def test_a_non_idle_predecessor_with_an_old_prompt_gets_a_row_with_its_state_and_the_wakers_reason(self):
        self.mail(to="x1.prev")
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.prev_pass(state="busy", outcome="not_idle")
        (row,) = self.prev_rows()
        meta = row["meta"]
        self.assertEqual((meta["address"], meta["held_generation"], meta["reason"], meta["state"], meta["idle"], meta["waker"], meta["unread"]),
                         ("x1.prev", 3, "prev_not_typed", "busy", False, "not_idle", 1))
        self.assertNotIn("generation", meta)
        self.assertEqual((row["kind"], row.get("refs") or []), ("system", []))
        for key in ("mode", "quiet_s", "oldest_age_s"):
            self.assertIn(key, meta)
        # The body carries the deciding fields too: no chair's log reader serves system meta (G111).
        self.assertEqual(row["body"], f"x1.prev holds 1 unread, oldest {meta['oldest_age_s']}s: not typed into "
                                      f"(state busy, idle False, waker not_idle, mode {meta['mode']}, quiet {meta['quiet_s']}s)")

    def test_an_idle_predecessor_that_was_not_typed_into_shows_the_waker_branch_not_the_gate(self):
        self.mail(to="x1.prev")
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.prev_pass(state="idle", outcome="no_new_mail")
        (row,) = self.prev_rows()
        self.assertEqual((row["meta"]["state"], row["meta"]["idle"], row["meta"]["waker"]), ("idle", True, "no_new_mail"))

    def test_a_dormant_room_with_an_old_room_authored_prompt_gets_one_row_with_the_actual_mode_and_the_wakers_reason(self):
        self.occ.mode = lambda: "dormant"
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.prev_pass(state="idle", outcome="no_new_mail")      # no pending mail: silent
        self.assertEqual(self.prev_rows(), [])
        self.mail(to="x1.prev", frm="room")                    # the exchange prompt is the room's own, which Dormant's filter drops
        self.now += WAKE_HELD_SCAN_S + 1 + WAKE_HELD_MIN_S
        self.prev_pass(state="idle", outcome="no_new_mail")
        self.prev_pass(state="idle", outcome="no_new_mail")
        (row,) = self.prev_rows()
        self.assertEqual((row["meta"]["mode"], row["meta"]["waker"], row["meta"]["unread"]), ("dormant", "no_new_mail", 1))

    def test_the_predecessor_row_is_silent_when_typed_young_unpending_or_throttled_and_the_wake_call_is_unchanged(self):
        self.mail(to="x1.prev")
        self.prev_pass(state="busy")                                  # the prompt is young: no row
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.prev_pass(state="idle", outcome="typed", typed="typed")   # typed: not a held predecessor
        self.prev_pass(state="busy", pending=False)                    # no pending exchange: nothing to explain
        self.assertEqual(self.prev_rows(), [])
        self.prev_pass(state="busy")
        self.prev_pass(state="busy")                                  # the same window: one row
        self.assertEqual(len(self.prev_rows()), 1)
        call = [c for c in self.waker.pass_.call_args_list if c.args[2] == "x1.prev"][-1]
        self.assertEqual((call.kwargs["idle"], call.kwargs["since"], call.kwargs["generation"], call.kwargs["session"]),
                         (False, FLOOR, 3, "P1"))

    # ---- G111 / P28-2: a busy predecessor is woken by the current chair's rule --------------------------
    def test_a_busy_predecessor_quiet_past_the_grace_is_handed_to_the_waker_as_wakeable_and_starts_a_new_epoch(self):
        self.mail(to="x1.prev")
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.prev_pass(state="busy", quiet=QUIET_WAKE_S + 1, typed="typed")
        self.assertEqual(self.prev_idle_args(), [True])
        self.assertEqual(self.occ._active["x1.prev"], self.now)

    def test_a_busy_predecessor_inside_the_grace_or_not_typed_into_is_not_wakeable_and_opens_no_epoch(self):
        self.mail(to="x1.prev")
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.prev_pass(state="busy", quiet=QUIET_WAKE_S - 1)
        self.assertEqual(self.prev_idle_args(), [False])
        self.prev_pass(state="busy", quiet=QUIET_WAKE_S + 1, typed=None)      # wakeable, but the Waker typed nothing
        self.assertEqual(self.prev_idle_args(), [False, True])
        self.assertNotIn("x1.prev", self.occ._active)

    def test_a_busy_predecessor_is_force_woken_once_per_quiet_epoch(self):
        self.mail(to="x1.prev")
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.prev_pass(state="busy", quiet=QUIET_WAKE_S + 1, typed="typed")
        self.now += 5                                                       # same seating, five seconds on: the epoch restarted
        self.prev_pass(state="busy", quiet=QUIET_WAKE_S + 6, typed="typed")
        self.now += QUIET_WAKE_S                                            # a whole grace of silence: the next epoch's wake
        self.prev_pass(state="busy", quiet=2 * QUIET_WAKE_S + 6, typed="typed")
        self.assertEqual(self.prev_idle_args(), [True, False, True])

    def test_an_idle_predecessor_is_wakeable_and_opens_no_epoch(self):
        self.mail(to="x1.prev")
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        self.prev_pass(state="idle", quiet=1, typed="typed")
        self.assertEqual(self.prev_idle_args(), [True])
        self.assertNotIn("x1.prev", self.occ._active)

    def test_the_current_chairs_steer_flag_does_not_wake_a_busy_codex_predecessor(self):
        self.mail(to="x1.prev")
        self.now = time.time() + WAKE_HELD_MIN_S + 30
        codex = types.SimpleNamespace(vendor="codex", wake_busy="steer")
        self.prev_pass(state="busy", quiet=1, adapter=codex, steer_wanted=True)
        self.assertEqual(self.prev_idle_args(), [False])

    # ---- waiting_mail and pane_drawn ----------------------------------------------------------------
    def test_waiting_mail_counts_addressed_mail_and_dormant_keeps_only_the_owners(self):
        mine, theirs, owner_msg = self.mail(), self.mail(to="other"), self.mail(frm="jake")
        live = bridge.waiting_mail(self.store, "x1", FLOOR, 1, "live")
        self.assertEqual(set(live), {mine["id"], owner_msg["id"]})
        self.assertNotIn(theirs["id"], live)
        self.assertEqual(set(bridge.waiting_mail(self.store, "x1", FLOOR, 1, "dormant")), {owner_msg["id"]})

    def test_pane_drawn_is_none_without_a_report_and_reads_the_status_line_with_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(adapter.pane_drawn(tmp))
            pathlib.Path(tmp, "shim.json").write_text(json.dumps({"argv": ["--session-id", "S1"], "started_at": 1.0}))
            self.assertIs(adapter.pane_drawn(tmp), False)         # no status.json yet: not drawn
            pathlib.Path(tmp, "status.json").write_text(json.dumps({"session_id": "S1"}))
            self.assertIs(adapter.pane_drawn(tmp), True)
            pathlib.Path(tmp, "shim.json").write_text("{not json")
            self.assertIsNone(adapter.pane_drawn(tmp))


if __name__ == "__main__":
    unittest.main()
