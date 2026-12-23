"""W1, the occupant generation and the handoff lease (occupancy.py; cxc `_29` as cut by oc `_324`/`_327`/`_336`).

Phase 4 row 4's five steps are the first five tests: the barrier and the ordered cutover; mail to the chair reaching
only the successor and to `<chair>.prev` only the predecessor; the lease denying everything but its own surface;
wrap closing it and stopping the predecessor; and a stale credential refused loudly on every surface, the ladder
never reached. Then the refusals, a failed candidate, the restart that fails closed, and the generation's rules.

The Codex lane runs on fake_codex_app_server.py, so both occupants are live processes with real handles. The room
is real (Chairs, Room, Seating, Approvals, the log) in a temp root; nothing here touches live state.

    python -m unittest discover -s room/tests -t .
"""
import http.client
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

from room import batches, bridge, codex, config, db, mcp, roomconfig, rules
from room import occupancy as occupancy_mod
from room.adapter import AdapterError, ClaudeAdapter
from room.approve import Approvals
from room.bridge import Waker
from room.occupancy import QUIET_WAKE_S, SPAWN_DEADLINE_S, Flight, Occupancy, OccupantRef, Principal, Refused, Stale
from room.seating import Seating, generation_of
from room.server import make_server
from room.store import Store
from room.tests.test_codex import FAKE, wait_for

ARC = "T_arc"


class Rig(unittest.TestCase):
    """A room with one Codex chair, x1, on the fake app-server."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.approvals = Approvals(self.room, rules.Rules(config.RULES), workspace_of=self.seating.workspace)
        self.decided = []
        real_decide = self.approvals.decide

        def decide(chair, payload, generation=None):
            self.decided.append((chair, payload.get("tool_name")))
            return real_decide(chair, payload, generation=generation)
        self.approvals.decide = decide
        self.gate = threading.Event()
        self.gate.set()
        self.occ = None

        def judge(chair, tool, tool_input, cwd, item, generation=None, session=None, *,
                  action_context=None, policy_deny=None):
            # __main__'s judge, as the daemon wires it
            refused = self.occ.guard(chair, generation, tool) if generation is not None else None
            if refused:
                return refused
            self.gate.wait(10)
            return {"decision": "allow", "rung": "L1"}
        env = dict(os.environ, FAKE_LOG=str(self.dir / "fake.jsonl"), CODEX_HOME=str(self.dir / "codex_home"))

        def factory(chair, cwd, room_url, token, judge, **kw):
            kw.update(validate=False, env=env,
                      popen=lambda argv, **k: subprocess.Popen([sys.executable, str(FAKE), *argv[1:]], **k))
            return codex.CodexChair(chair, cwd, room_url, token, judge, **kw)
        self.ws = self.dir / "x1" / "work"
        self.seating.workspace = lambda chair: str(self.ws)
        self.fleet = codex.Fleet(("x1",), lambda chair: self.ws, judge, factory=factory, validate=False,
                                 model_of=lambda chair: "gpt-5.6-sol")
        self.adapters = {"x1": self.fleet.adapter("x1")}
        self.seating.adapters = self.adapters
        self.delivered = []
        a = self.adapters["x1"]
        real_deliver = a.deliver

        def deliver(handle, text):
            self.delivered.append((handle.thread_id if handle else None, id(handle), text))
            return real_deliver(handle, text)
        a.deliver = deliver
        self.occ = self.make_occupancy()
        self.waker = Waker(lambda address, text: self.occ.deliver(address, text))

    def make_occupancy(self):
        occ = Occupancy(self.seating, self.adapters, self.chairs, self.room, self.approvals,
                        ignition=lambda chair, cwd: f"IGNITION {chair}", stopper=lambda fn: fn())
        self.room.occupancy = occ
        self.room.since_of = lambda address: occ.since_of(address, self.store)
        self.seating.witness = occ.state
        return occ

    def tearDown(self):
        self.gate.set()
        self.fleet.stop_all()
        self.log.close()
        self._tmp.cleanup()

    # ---- helpers ------------------------------------------------------------------------------------
    def events(self, name=None):
        with self.store.lock:
            evs = sorted(self.store.events.values(), key=lambda e: e["seq"])
        return [e for e in evs if name is None or (e.get("meta") or {}).get("event") == name]

    def seat(self):
        echo = self.occ.spawn("x1", "http://127.0.0.1:1")
        self.assertTrue(wait_for(lambda: self.occ.state("x1") == "idle"))
        return echo

    def doc(self, name="handoff.md", text="where I am, what is next"):
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / name).write_text(text, encoding="utf-8")
        return name

    def hand_off(self):
        self.seat()
        return self.occ.handoff("x1", "http://127.0.0.1:1", self.doc())

    def prev(self):
        return Principal("x1", self.occ.ref("x1", "prev").generation, "prev")

    def current(self):
        return Principal("x1", self.occ.generation("x1"), "current")


class IdleResume(Rig):
    def test_idle_suspension_exits_the_appserver_without_archiving_the_session(self):
        echo = self.seat()
        handle = self.occ.ref("x1").handle
        archived = Mock()
        self.occ.archive_codex = archived
        self.occ.suspend_idle("x1", echo["generation"], lambda: None)
        self.assertTrue(self.occ.idle_vacancy("x1"))
        self.assertIsNotNone(handle.rpc.proc.poll())
        archived.assert_not_called()
        resumed = self.occ.spawn("x1", "http://127.0.0.1:1", resume=True, vacant_only=True)
        self.assertEqual((resumed["generation"], resumed["session_id"]), (echo["generation"], echo["session_id"]))
        self.assertIsNot(self.occ.ref("x1").handle, handle)

    def test_idle_guard_and_current_generation_are_checked_before_stopping(self):
        echo = self.seat()
        original = self.occ.ref("x1")
        with self.assertRaises(Stale):
            self.occ.suspend_idle("x1", echo["generation"] + 1, lambda: None)

        def guard():
            raise Refused("new work arrived")
        with self.assertRaisesRegex(Refused, "new work"):
            self.occ.suspend_idle("x1", echo["generation"], guard)
        self.assertIs(self.occ.ref("x1"), original)
        self.assertIsNone(original.handle.rpc.proc.poll())


class SeatLifecycle(Rig):
    def test_fresh_start_archives_a_prior_codex_thread_after_success(self):
        self.seating.update("x1", generation=1, session_id="prior-codex-thread", vendor="codex", fresh_required=True)
        archived = []
        self.occ.archive_codex = lambda chair, tid, handle, later: archived.append((chair, tid, handle, later))
        self.seat()
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0][:2], ("x1", "prior-codex-thread"))
        self.assertIs(archived[0][2], self.occ.ref("x1").handle)
        self.assertFalse(archived[0][3])

    def test_a_prior_session_is_archived_only_when_its_own_record_says_codex(self):
        """A legacy row has no vendor, and a Claude row can sit under a chair now seated on Codex: neither is proof."""
        for vendor in (None, "claude"):
            with self.subTest(vendor=vendor):
                self.seating.update("x1", generation=1, session_id="prior-thread", vendor=vendor, fresh_required=True)
                archived = []
                self.occ.archive_codex = lambda *args: archived.append(args)
                self.seat()
                self.assertEqual(archived, [])
                self.occ.stop("x1", self.occ.generation("x1"), exact_current=True)

    def bind_like_runtime(self):
        """runtime.py's wiring: the fleet's held set is the occupancy's (persisted ids included), the guard is the fleet's active read."""
        self.fleet.live_threads, self.occ.active_threads = self.occ.live_thread_ids, self.fleet.active_threads
        archived = []
        self.occ.archive_codex = lambda chair, tid, handle, later: archived.append((chair, tid))
        return archived

    def test_ordinary_stop_archives_the_stopped_thread_even_though_the_seating_row_still_names_it(self):
        first = self.seat()
        archived = self.bind_like_runtime()
        self.occ.stop("x1", first["generation"], exact_current=True)
        self.assertEqual(archived, [("x1", first["session_id"])])
        self.assertIn(first["session_id"], self.occ.live_thread_ids())     # persisted history, so this read could never have been the guard

    def test_a_stop_that_does_not_prove_itself_archives_nothing(self):
        first = self.seat()
        archived = self.bind_like_runtime()
        with patch.object(self.adapters["x1"], "stop", return_value={"proven": False}):
            self.occ.stop("x1", first["generation"], exact_current=True)
        self.assertEqual(archived, [])

    def test_the_archive_guard_skips_current_prev_and_in_flight_threads_but_not_history(self):
        first = self.seat()
        archived = self.bind_like_runtime()
        self.occ.archive_terminal("x1", first["session_id"])                # the current occupant's thread
        self.fleet._starting["resuming"] += 1
        self.occ.archive_terminal("x1", "resuming")                         # an in-flight resume
        self.fleet._starting["resuming"] -= 1
        self.seating.update("x1", session_id="history-only")
        self.occ.archive_terminal("x1", "history-only")                     # only the seating row names it
        self.assertEqual(archived, [("x1", "history-only")])

    def test_a_fresh_replacement_archives_the_replaced_thread_whether_or_not_the_new_launch_comes_up(self):
        first = self.seat()
        archived = self.bind_like_runtime()
        with patch.object(self.adapters["x1"], "spawn", side_effect=AdapterError("new launch failed")):
            with self.assertRaises(AdapterError):
                self.occ.spawn("x1", "http://127.0.0.1:1")
        self.assertEqual(archived, [("x1", first["session_id"])])       # the old session closed for good, the new launch never came up
        archived.clear()
        self.seat()                                                     # a successful replacement archives the thread it replaced, once
        self.assertEqual(archived, [("x1", first["session_id"])])

    def test_only_the_exact_stopped_ref_is_exempt_not_another_ref_with_the_same_chair_generation_and_thread(self):
        self.seat()
        archived = self.bind_like_runtime()
        stopped = OccupantRef("x1", 7, "same-thread", None, {}, role="current")
        newer = OccupantRef("x1", 7, "same-thread", None, {}, role="current")      # a newer resume's ref, same chair, generation and thread
        self.occ._refs["x1"]["current"] = stopped
        self.occ.archive_terminal("x1", "same-thread", closing=stopped)            # only the stopped object sits in the slot: archived
        self.occ._refs["x1"]["current"] = newer
        self.occ.archive_terminal("x1", "same-thread", closing=stopped)            # a different live ref holds it: spared
        self.assertEqual(archived, [("x1", "same-thread")])

    def test_a_resume_of_the_same_thread_never_archives_it(self):
        self.seat()
        archived = self.bind_like_runtime()
        self.occ.spawn("x1", "http://127.0.0.1:1", resume=True)
        self.assertTrue(wait_for(lambda: self.occ.state("x1") == "idle"))
        self.assertEqual(archived, [])

    def test_the_archive_guard_skips_a_prev_occupants_thread(self):
        self.hand_off()
        archived = self.bind_like_runtime()
        prev = self.occ.ref("x1", "prev")
        self.assertIsNotNone(prev)
        self.occ.archive_terminal("x1", prev.session_id)
        self.assertEqual(archived, [])

    def test_a_failed_candidate_and_a_late_return_archive_what_they_started(self):
        archived = self.bind_like_runtime()
        a = self.adapters["x1"]
        cand = OccupantRef("x1", 7, "cand-thread", None, {}, role="candidate")
        with patch.object(self.occ, "_stop", return_value={"proven": True}):
            self.occ._stop_failed("x1", a, cand)
            flight = Flight(8, "spawn", 0.0, None)
            self.occ._flights["x1"] = flight
            with self.assertRaises(AdapterError):
                self.occ._returned_late("x1", a, flight, {"session_id": "late-thread"}, None)
            self.fleet._starting["held-by-newer"] += 1                      # a newer resume holds this one: never archived
            with self.assertRaises(AdapterError):
                self.occ._returned_late("x1", a, Flight(9, "resume", 0.0, None), {"session_id": "held-by-newer"}, None)
        self.assertEqual(archived, [("x1", "cand-thread"), ("x1", "late-thread")])

    def test_a_stopped_chair_can_restart_while_its_answered_allow_is_unreported(self):
        first = self.seat()
        self.approvals._remember("answered-ask", "x1", "Bash", "L3", "allow")
        self.assertEqual(self.approvals.outstanding("x1"), 1)
        self.occ.stop("x1", first["generation"], exact_current=True)
        self.assertEqual(self.occ.vacancy("x1"), [])
        self.occ.spawn("x1", "http://127.0.0.1:1", vacant_only=True)

    def test_vacant_start_never_replaces_an_occupant_and_stop_requires_exact_generation(self):
        first = self.seat()
        with self.assertRaises(AdapterError) as cm:
            self.occ.spawn("x1", "http://127.0.0.1:1", vacant_only=True)
        self.assertIn("not vacant", str(cm.exception))
        self.assertEqual(self.occ.generation("x1"), first["generation"])
        with self.assertRaises(Stale):
            self.occ.stop("x1", first["generation"] + 1, exact_current=True, protect_handoff=True)
        self.assertEqual(self.occ.generation("x1"), first["generation"])
        self.occ.stop("x1", first["generation"], idle_only=True, protect_handoff=True, exact_current=True)
        self.assertEqual(self.occ.vacancy("x1"), [])
        with self.assertRaises(Refused):
            self.occ.stop("x1", first["generation"], protect_handoff=True, exact_current=True)
        self.occ._flights["x1"] = Flight(first["generation"] + 1, "spawn", self.occ.clock())
        try:
            with self.assertRaises(Stale):
                self.occ.stop("x1", first["generation"], protect_handoff=True, exact_current=True)
            self.assertEqual(self.occ._flights["x1"].generation, first["generation"] + 1)
        finally:
            del self.occ._flights["x1"]

    def test_stop_epoch_moves_only_for_a_stop_naming_the_chairs_own_generation(self):
        """P23-235: the one fence a self-heal reads. A stale or mistyped stop never moves it; a valid one does even if refused."""
        first = self.seat()
        g = first["generation"]
        self.assertEqual(self.occ.stop_epoch("x1"), 0)
        with self.assertRaises(Stale):
            self.occ.stop("x1", g + 1, exact_current=True)
        with self.assertRaises(occupancy_mod.BadGeneration):
            self.occ.stop("x1", str(g), exact_current=True)
        self.assertEqual(self.occ.stop_epoch("x1"), 0, "an old click aimed elsewhere cancels nothing")
        self.occ.stop("x1", g, exact_current=True)
        self.assertEqual(self.occ.stop_epoch("x1"), 1)
        with self.assertRaises(Refused):                                 # the seat is down: a click on its generation still counts
            self.occ.stop("x1", g, exact_current=True)
        self.assertEqual(self.occ.stop_epoch("x1"), 2)
        self.assertEqual(self.occ.stop_epoch("another"), 0, "per chair")

    def test_vacate_moves_the_epoch_only_when_it_has_an_occupant(self):
        self.seat()
        self.assertIsNone(self.occ.vacate("nobody", "abort"))
        self.assertEqual(self.occ.stop_epoch("nobody"), 0)
        self.occ.vacate("x1", "abort")
        self.assertEqual(self.occ.stop_epoch("x1"), 1)

    def test_default_stop_refuses_busy_and_approval_pending_while_force_keeps_handoff_fence(self):
        first = self.seat()
        a = self.adapters["x1"]
        with patch.object(a, "state", return_value="busy"):
            with self.assertRaises(Refused) as cm:
                self.occ.stop("x1", first["generation"], idle_only=True, protect_handoff=True,
                              exact_current=True)
            self.assertIn("busy with 0 approval", str(cm.exception))
        with patch.object(self.approvals, "outstanding", return_value=1):
            with self.assertRaises(Refused) as cm:
                self.occ.stop("x1", first["generation"], idle_only=True, protect_handoff=True,
                              exact_current=True)
            self.assertIn("1 approval", str(cm.exception))
        self.occ._set("x1", "candidate", OccupantRef("x1", first["generation"] + 1, None, None, {}))
        with self.assertRaises(Refused) as cm:
            self.occ.stop("x1", first["generation"], protect_handoff=True, exact_current=True)
        self.assertIn("handoff open", str(cm.exception))
        self.occ._set("x1", "candidate", None)
        self.occ.stop("x1", first["generation"], protect_handoff=True, exact_current=True)
        self.assertEqual(self.occ.vacancy("x1"), [])


class BridgeMailGate(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self._tmp = tempfile.TemporaryDirectory()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.log.close)
        self.seat = {"session_id": "S1", "generation": 1}
        seating = types.SimpleNamespace(last=lambda chair: self.seat)
        self.occ = Occupancy(seating, {}, None, None)
        enqueue_patch = patch("room.occupancy.bridge.enqueue")
        settle_patch = patch("room.occupancy.bridge.settle")
        self.enqueue, self.settle = enqueue_patch.start(), settle_patch.start()
        self.enqueue.return_value = []                         # nothing made, unless a test says so
        self.addCleanup(settle_patch.stop)
        self.addCleanup(enqueue_patch.stop)

    def pass_(self):
        self.occ._bridge_mail("x1", self.store, self.log, ARC, None, 123.0, self.seat)

    def test_first_pass_then_new_mail_late_relay_and_marker_or_move(self):
        self.pass_()
        self.pass_()
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (1, 1))
        db.record(self.log, self.store, frm="oc", to=["x1"], kind="say", arc=ARC, body="new mail")
        self.pass_()
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (2, 1))     # new mail alone: no settle walk
        relay = {"id": "relay:T_arc/from_oc_to_x1_1.md", "arc": ARC, "source": {"type": "relay_file", "folder": "inbox"},
                 "read_by": []}
        self.store.upsert_event(relay)                         # late relay file
        self.pass_()
        self.store.upsert_event(dict(relay, read_by=["x1"]))   # marker on the same event id
        self.pass_()
        self.store.upsert_event(dict(relay, source={"type": "relay_file", "folder": "read"}))
        self.pass_()
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (5, 4))

    def test_settle_runs_on_first_pass_a_non_mail_change_or_made_events_and_not_on_mail_alone(self):
        self.pass_()                                                                     # first pass
        self.assertEqual(self.settle.call_count, 1)
        db.record(self.log, self.store, frm="oc", to=["x1"], kind="say", arc=ARC, body="m1")
        self.pass_()                                                                     # mail alone
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (2, 1))
        self.enqueue.return_value = ["relay:T_arc/from_oc_to_x1_1.md"]
        db.record(self.log, self.store, frm="oc", to=["x1"], kind="say", arc=ARC, body="m2")
        self.pass_()                                                                     # mail, but enqueue made an event
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (3, 2))
        self.enqueue.return_value = []
        db.record(self.log, self.store, frm="room", to=["x1"], kind="system", arc=ARC, body="spawn",
                  meta={"event": "spawn", "chair": "x1"})
        self.pass_()                                                                     # a non-mail group changed
        self.assertEqual(self.settle.call_count, 3)
        self.seat = {"session_id": "S2", "generation": 2}
        self.pass_()                                                                     # seating
        self.assertEqual(self.settle.call_count, 4)

    def test_unrelated_mail_skips_but_direct_room_and_current_role_mail_work(self):
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("ENG",))}))
        self.addCleanup(roomconfig.freeze, was)
        self.pass_()
        db.record(self.log, self.store, frm="oc", to=["other"], kind="say", arc=ARC, body="other")
        self.pass_()
        self.assertEqual(self.enqueue.call_count, 1)
        for target in ("x1", "room", "@ENG"):
            db.record(self.log, self.store, frm="oc", to=[target], kind="say", arc=ARC, body=target)
            self.pass_()
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (4, 1))     # mail alone: enqueue, no settle

    def test_role_transfer_and_changed_address_republish_reopen_the_right_gate(self):
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex")}))
        self.addCleanup(roomconfig.freeze, was)
        self.pass_()
        db.record(self.log, self.store, frm="oc", to=["@ENG"], kind="say", arc=ARC, body="role")
        self.pass_()
        self.assertEqual(self.enqueue.call_count, 1)
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("ENG",))}))
        self.pass_()
        self.assertEqual(self.enqueue.call_count, 2)
        moved = db.record(self.log, self.store, frm="oc", to=["other"], kind="say", arc=ARC, body="move")
        self.pass_()
        self.assertEqual(self.enqueue.call_count, 2)
        self.store.upsert_event(dict(moved, to=["x1"]))
        self.pass_()
        self.assertEqual(self.enqueue.call_count, 3)

    def test_unseated_chair_skips_only_bridge_mail(self):
        self.seat = None
        previous = types.SimpleNamespace(generation=1, session_id="S1")
        waker = types.SimpleNamespace(pass_=Mock())
        with patch.object(self.occ, "_sync_migration") as sync, patch.object(self.occ, "_bridge_mail") as mail, \
             patch.object(self.occ, "_watch_boot") as watch, patch.object(self.occ, "_advance") as advance, \
             patch.object(self.occ, "_promote_waiting") as promote, \
             patch.object(self.occ, "ref", return_value=previous), \
             patch.object(self.occ, "state", side_effect=lambda address: "idle" if address == "x1.prev" else "gone"), \
             patch.object(self.occ, "since_of", return_value=0):
            self.occ.pass_("x1", self.store, self.log, ARC, None, waker)
        sync.assert_called_once()
        mail.assert_not_called()
        watch.assert_called_once_with("x1")
        advance.assert_called_once_with("x1")
        promote.assert_called_once_with("x1")
        waker.pass_.assert_called_once()

    def test_seating_carry_and_role_changes_reopen_the_gate(self):
        self.pass_()
        self.seat = {"session_id": "S2", "generation": 2}
        self.pass_()
        db.record(self.log, self.store, frm="room", to=["x1"], kind="system", arc=ARC, body="carry",
                  meta={"event": "carry_over", "chair": "x1"})
        self.pass_()
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("ENG",))}))
        self.addCleanup(roomconfig.freeze, was)
        self.pass_()
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (4, 4))

    def test_a_failed_pass_retries_and_unrelated_system_events_do_not_trigger_it(self):
        self.settle.side_effect = RuntimeError("retry")
        with self.assertRaisesRegex(RuntimeError, "retry"):
            self.pass_()
        self.settle.side_effect = None
        self.pass_()
        self.pass_()
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (2, 2))
        db.record(self.log, self.store, frm="room", to=["x1"], kind="system", arc=ARC, body="ack",
                  meta={"event": "delivered", "chair": "x1"})
        self.pass_()
        self.assertEqual((self.enqueue.call_count, self.settle.call_count), (2, 2))

    def test_gate_counts_every_changed_group_and_keeps_failed_work_retryable(self):
        self.pass_()
        self.pass_()
        db.record(self.log, self.store, frm="oc", to=["x1"], kind="say", arc=ARC, body="mail")
        db.record(self.log, self.store, frm="room", to=["x1"], kind="system", arc=ARC, body="spawn",
                  meta={"event": "spawn", "chair": "x1"})
        self.settle.side_effect = RuntimeError("retry")
        with self.assertRaisesRegex(RuntimeError, "retry"):
            self.pass_()
        self.settle.side_effect = None
        self.pass_()
        self.pass_()
        row = self.occ.bridge_gate_status()["chairs"]["x1"]
        self.assertEqual((row["work"], row["skip"], row["fail"]), (3, 2, 1))
        self.assertEqual(row["changed"]["initial"], 1)
        self.assertEqual((row["changed"]["mail"], row["changed"]["spawn"]), (2, 2))
        self.occ.bridge_pass_done(0.125)
        self.assertEqual((self.occ.bridge_gate_status()["passes"], self.occ.bridge_gate_status()["last_ms"]),
                         (1, 125.0))

    def test_prev_lease_cutoff_excludes_old_mail_and_keeps_opening_second_ack(self):
        opened = bridge.epoch_of({"ts": "2026-09-26T20:00:00Z"})
        old = db.record(self.log, self.store, frm="oc", to=["x1.prev"], kind="say", arc=ARC, body="old lease")
        ack = db.record(self.log, self.store, frm="x1", to=["x1.prev"], kind="say", arc=ARC, body="fresh ack")
        self.store.events[old["id"]]["ts"] = "2026-09-26T19:59:59Z"
        self.store.events[ack["id"]]["ts"] = "2026-09-26T20:00:00Z"
        self.seat["prev"] = {"generation": 7, "lease_open": True, "at": opened + .8}
        typed = []
        waker = Waker(lambda chair, text: typed.append(text) or {})
        ref = types.SimpleNamespace(generation=7)
        with patch.object(self.occ, "ref", side_effect=lambda chair, role: ref):
            since = self.occ.since_of("x1.prev", self.store)
            self.assertEqual(since, opened)
            self.assertEqual([e["id"] for e in bridge.unread(self.store, "x1.prev", since)], [ack["id"]])
            self.assertEqual(batches.make(self.store, self.log, "x1.prev", ARC, since, 7, None, "nudge")["ids"], [ack["id"]])
            waker.pass_(self.store, self.log, "x1.prev", ARC, True, since, generation=7)
            self.assertEqual((len(typed), self.store.bucket(("event", "woke"))[-1]["refs"]), (1, [ack["id"]]))
            later = db.record(self.log, self.store, frm="x1", to=["x1.prev"], kind="say", arc=ARC, body="new ack")
            self.store.events[later["id"]]["ts"] = "2026-09-26T20:01:00Z"
            self.seat["prev"] = {"generation": 8, "lease_open": True, "at": opened + 60.6}
            ref.generation = 8
            since = self.occ.since_of("x1.prev", self.store)
            self.assertEqual([e["id"] for e in bridge.unread(self.store, "x1.prev", since)], [later["id"]])
            waker.pass_(self.store, self.log, "x1.prev", ARC, True, since, generation=8)
            self.assertEqual((len(typed), self.store.bucket(("event", "woke"))[-1]["refs"]), (2, [later["id"]]))
            self.seat["prev"]["lease_open"] = False
            self.assertIsNone(self.occ.since_of("x1.prev", self.store))
            self.seat["prev"]["lease_open"] = True
            ref.generation = 9
            self.assertIsNone(self.occ.since_of("x1.prev", self.store))


@patch.object(bridge, "WAKE_FYI_HOLD_S", 0)    # these wake on FYI says; the bundling hold is test_bridge's
class RowFour(Rig):
    def test_1_the_barrier_holds_a_busy_chair_and_the_cutover_is_ordered(self):
        """Step 1: occupant_candidate(g+1), then occupant_activated(g+1) + handoff_lease_granted(g), after an idle,
        no-pending-approval barrier."""
        self.seat()
        doc = self.doc()
        self.gate.clear()
        self.occ.deliver("x1", "WAIT_APPROVAL")               # a turn held on an approval
        self.assertTrue(wait_for(lambda: self.occ.state("x1") == "waiting-approval"))
        with self.assertRaises(Refused) as cm:
            self.occ.handoff("x1", "http://127.0.0.1:1", doc)
        self.assertIn("handoff busy", str(cm.exception))
        self.assertEqual(self.occ.generation("x1"), 1)       # the predecessor stays current
        self.assertEqual(self.events("handoff_refused")[-1]["meta"]["why"], str(cm.exception))
        self.gate.set()
        self.assertTrue(wait_for(lambda: self.occ.state("x1") == "idle"))
        self.occ.handoff("x1", "http://127.0.0.1:1", doc)
        order = [e["meta"]["event"] for e in self.events()
                 if e["meta"].get("event") in ("occupant_candidate", "occupant_activated", "handoff_lease_granted")]
        self.assertEqual(order, ["occupant_candidate", "occupant_activated", "handoff_lease_granted"])
        cand = self.events("occupant_candidate")[-1]["meta"]
        self.assertEqual(self.events("occupant_activated")[-1]["meta"]["vendor"], "codex")     # what Agent Hours bills it to
        self.assertEqual((cand["generation"], cand["predecessor"]), (2, 1))
        self.assertIn("rollout", cand)               # the session's rollout rides on the candidate event (a successor has no spawn)
        self.assertEqual(cand["sha256"], __import__("hashlib").sha256(b"where I am, what is next").hexdigest())
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "prev").generation), (2, 1))
        # the successor's first delivery is its ignition, naming the predecessor's document
        first = [t for _, h, t in self.delivered if h == id(self.occ.ref("x1").handle)][0]
        self.assertIn("IGNITION x1", first)
        self.assertIn("You succeed generation 1", first)

    def test_2_mail_to_the_chair_reaches_only_the_successor_and_to_prev_only_the_predecessor(self):
        self.hand_off()
        self.room._say("oc", {"to": "room", "body": "TO-EVERYONE"})    # room-wide mail is the chair's, not the lease's
        tag_chair = self.room._say("oc", {"to": "x1", "body": "TAG-CHAIR"})["id"]
        tag_prev = self.room._say("oc", {"to": "x1.prev", "body": "TAG-PREV"})["id"]
        succ_ids = [e["id"] for e in self.room.call(self.current(), "inbox", {})["events"]]
        prev_ids = [e["id"] for e in self.room.call(self.prev(), "inbox", {})["events"]]
        self.assertIn(tag_chair, succ_ids)
        self.assertNotIn(tag_prev, succ_ids)
        self.assertEqual(prev_ids, [tag_prev])
        # and the wakes go to the right process
        self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)
        before = self.occ.bridge_gate_status()["chairs"]["x1"]["work"]
        self.room._say("oc", {"to": "x1.prev", "body": "TAG-PREV-2"})
        self.assertTrue(wait_for(lambda: self.occ.state("x1.prev") == "idle"))
        self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)
        self.assertEqual(self.occ.bridge_gate_status()["chairs"]["x1"]["work"], before)
        prev_handle = id(self.occ.ref("x1", "prev").handle)
        self.assertTrue(any(h == prev_handle and "#room" in t for _, h, t in self.delivered))

    def test_3_the_lease_denies_everything_but_its_own_surface(self):
        self.chairs.mint("oc")             # P49-40: the release bridge is off, so mail goes only to chairs the room has
        self.hand_off()
        prev = self.prev()
        for act in (lambda: self.room.call(prev, "say", {"to": "room", "body": "hi all"}),
                    lambda: self.room.call(prev, "ask", {"to": "oc", "items": ["D1: may I?"]}),
                    lambda: self.room.call(prev, "answer", {"ref": "room:1", "disposition": "approve"})):
            with self.subTest(act=act), self.assertRaises(mcp.ToolError) as cm:
                act()
            self.assertIn("handoff lease denies", str(cm.exception))
        self.assertTrue(self.room.call(prev, "say", {"to": "x1", "body": "here is where I stopped"})["id"])
        self.assertTrue(self.room.call(prev, "say", {"to": "oc", "body": "wrapping"})["id"])
        said = [e for e in self.events() if e.get("from") == "x1.prev" and e.get("kind") == "say"]
        self.assertEqual(len(said), 2)                        # the stream says who spoke: the predecessor
        # the Codex callback: a shell and a patch from the predecessor's own app-server, denied before the ladder
        n = len(self.decided)
        for tool in ("PowerShell", "Write"):
            v = self.fleet.judge("x1", tool, {}, str(self.ws), "i1", generation=prev.generation)
            self.assertEqual((v["decision"], v["rung"]), ("deny", "lease"))
        self.assertEqual(len(self.decided), n)                # the ladder was never asked
        self.assertGreaterEqual(len(self.events("lease_denied")), 5)

    def test_4_wrap_closes_the_lease_and_stops_the_predecessor(self):
        self.hand_off()
        prev_ref = self.occ.ref("x1", "prev")
        self.occ.ref("x1").session_id = "successor-thread"     # the fake app-server names EVERY thread thr-1; the guard rightly spares a thread a successor holds
        archived = []
        self.occ.archive_codex = lambda chair, tid, handle, later: archived.append((chair, tid, handle, later))
        out = self.room.call(self.prev(), "wrap", {})
        self.assertEqual((out["closed"], out["why"]), (1, "wrap"))
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertEqual(self.adapters["x1"].state(prev_ref.handle), "gone")
        self.assertEqual(self.occ.state("x1"), "idle")        # the successor is untouched
        closed = self.events("handoff_lease_closed")[-1]["meta"]
        self.assertEqual((closed["generation"], closed["why"]), (1, "wrap"))
        self.assertIn("stopped", json.dumps(self.events("occupant_stopped")[-1]["meta"]["stop"]))
        self.assertFalse(self.seating.last("x1")["prev"]["lease_open"])
        self.assertEqual([(chair, tid) for chair, tid, _, _ in archived], [("x1", prev_ref.session_id)])
        with self.assertRaises(mcp.ToolError):
            self.room.call(self.current(), "wrap", {})        # only a predecessor wraps

    def test_5_a_stale_credential_is_refused_loudly_on_every_surface(self):
        self.seat()
        g1_token = self.chairs.mint("x1", 1)
        self.occ.handoff("x1", "http://127.0.0.1:1", self.doc())
        self.room.call(self.prev(), "wrap", {})
        with self.assertRaises(Stale):
            self.occ.principal("x1", g1_token)
        # ...and over HTTP, on each route a chair calls
        srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs,
                          approvals=self.approvals, seating=self.seating, adapters=self.adapters, occupancy=self.occ)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        srv.origin = f"http://127.0.0.1:{port}"
        try:
            n = len(self.decided)
            for path, body in (("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
                               ("/api/approve", {"tool_name": "Write", "tool_input": {"file_path": "x"}}),
                               ("/api/chair/posttool", {"tool_use_id": "t"})):
                with self.subTest(path=path):
                    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST", data=json.dumps(body).encode(),
                                               headers={"Content-Type": "application/json", "X-Room-Chair": "x1",
                                                        "Authorization": f"Bearer {g1_token}"})
                    with self.assertRaises(urllib.error.HTTPError) as cm:
                        urllib.request.urlopen(r)
                    self.assertEqual(cm.exception.code, 409)
                    self.assertIn("stale occupant: x1 generation 1; current 2", json.loads(cm.exception.read())["detail"])
            v = self.fleet.judge("x1", "PowerShell", {}, str(self.ws), "i2", generation=1)   # the Codex callback
            self.assertEqual((v["decision"], v["rung"]), ("deny", "stale"))
            self.assertEqual(len(self.decided), n)             # the ladder was never reached
            self.assertGreaterEqual(len(self.events("stale_occupant_refused")), 5)
        finally:
            srv.shutdown(); srv.server_close()


class ClaudeGate(Rig):
    def test_the_hook_s_gate_holds_a_predecessor_to_its_lease(self):
        """A Claude pane asks /api/approve from its PreToolUse hook: a predecessor's room tools pass to the room's own
        gate, and everything else is denied before the ladder, by name."""
        self.hand_off()
        prev_token = self.chairs.mint("x1", 1)
        srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs,
                          approvals=self.approvals, seating=self.seating, adapters=self.adapters, occupancy=self.occ)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        srv.origin = f"http://127.0.0.1:{port}"

        def post(path, body):
            r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST", data=json.dumps(body).encode(),
                                       headers={"Content-Type": "application/json", "X-Room-Chair": "x1",
                                                "Authorization": f"Bearer {prev_token}"})
            with urllib.request.urlopen(r) as resp:
                return json.loads(resp.read())
        try:
            n = len(self.decided)
            for tool in ("Write", "Bash", "Edit"):
                with self.subTest(tool=tool):
                    v = post("/api/approve", {"tool_name": tool, "tool_input": {}})
                    self.assertEqual((v["decision"], v["rung"]), ("deny", "lease"))
                    self.assertIn("handoff lease denies", v["reason"])
            v = post("/api/approve", {"tool_name": "mcp__room__say", "tool_input": {}})
            self.assertEqual(v["decision"], "allow")
            self.assertEqual(len(self.decided), n)              # the ladder never ran for a predecessor
            out = post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "say", "arguments": {"to": "room", "body": "all of you"}}})
            self.assertTrue(out["result"]["isError"])
            self.assertIn("handoff lease denies", out["result"]["content"][0]["text"])
            self.assertIsNone(post("/api/chair/posttool", {"tool_use_id": "t"})["nudge"])   # no orders for it
        finally:
            srv.shutdown(); srv.server_close()

    def test_a_predecessor_may_load_a_tool_schema_and_nothing_it_finds(self):
        """P23-166: a Claude predecessor's room tools are deferred, so it ToolSearches to reach `wrap`; the lease denied that.
        ToolSearch only loads a schema, and every tool it finds meets the lease at its own call. The candidate's door is pinned in
        test_cutover (test_h_a_booting_candidate_may_load_a_tool_schema_but_nothing_it_finds); this rig's successor is already current."""
        self.hand_off()
        prev_token = self.chairs.mint("x1", 1)
        srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs,
                          approvals=self.approvals, seating=self.seating, adapters=self.adapters, occupancy=self.occ)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        srv.origin = f"http://127.0.0.1:{port}"

        def post(path, body):
            r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST", data=json.dumps(body).encode(),
                                       headers={"Content-Type": "application/json", "X-Room-Chair": "x1",
                                                "Authorization": f"Bearer {prev_token}"})
            with urllib.request.urlopen(r) as resp:
                return json.loads(resp.read())
        search = {"tool_name": "ToolSearch", "tool_input": {"query": "select:mcp__room__wrap"}}
        try:
            n = len(self.decided)
            v = post("/api/approve", search)
            self.assertEqual((v["decision"], v["rung"], v["rule"]), ("allow", "lease", "lease"))
            for tool in ("Write", "Bash"):
                self.assertEqual(post("/api/approve", {"tool_name": tool, "tool_input": {}})["decision"], "deny")
            out = post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "answer", "arguments": {}}})
            self.assertTrue(out["result"]["isError"])
            self.assertIn("handoff lease denies", out["result"]["content"][0]["text"])
            self.assertEqual(len(self.decided), n)              # the ladder never ran for a predecessor
        finally:
            srv.shutdown(); srv.server_close()


class MidRequest(Rig):
    """R18 (P36-7): /mcp gates before it reads the body, so a stalled body read let a credential be revoked, or the occupant
    replaced, and the tool still ran under the earlier answer. The gate now runs again just before each dispatch."""
    CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "say", "arguments": {"to": "room", "body": "x"}}}

    def serve(self):
        srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs,
                          approvals=self.approvals, seating=self.seating, adapters=self.adapters, occupancy=self.occ)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        srv.origin = f"http://127.0.0.1:{srv.server_address[1]}"
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return srv.server_address[1]

    def post(self, port, token, body, stall=lambda: None):
        """POST /mcp with the body in two sends and `stall()` between them, after the room has gated the headers. -> (status, detail)."""
        raw = json.dumps(body).encode()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(conn.close)
        conn.putrequest("POST", "/mcp")
        for k, v in (("Content-Type", "application/json"), ("Content-Length", str(len(raw))), ("X-Room-Chair", "x1"),
                     ("Authorization", f"Bearer {token}")):
            conn.putheader(k, v)
        conn.endheaders()
        conn.send(raw[:5])
        time.sleep(0.2)                                   # the handler is now blocked in the body read, past its first gate
        stall()
        conn.send(raw[5:])
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"null")
        return resp.status, (data.get("detail") if isinstance(data, dict) else data)

    def test_a_credential_revoked_during_the_body_read_is_refused_by_name_and_no_tool_runs(self):
        self.seat()
        token = self.chairs.mint("x1", 1)
        port = self.serve()
        with patch.object(mcp, "handle", return_value={"jsonrpc": "2.0", "id": 1, "result": {}}) as handle:
            status, _ = self.post(port, token, self.CALL)                       # control: the same request, nothing revoked
            self.assertEqual((status, handle.call_count), (200, 1))
            status, detail = self.post(port, token, self.CALL, stall=lambda: self.chairs.revoke("x1", 1))
        self.assertEqual(status, 409)
        self.assertIn("credential no longer valid during the request", detail)
        self.assertIn("stale occupant", detail)
        self.assertEqual(handle.call_count, 1)                                 # the revoked request never reached the tool

    def test_an_occupant_replaced_during_the_body_read_is_refused_by_name(self):
        self.seat()
        token = self.chairs.mint("x1", 1)
        port = self.serve()
        with patch.object(mcp, "handle", return_value={"jsonrpc": "2.0", "id": 1, "result": {}}) as handle:
            status, detail = self.post(port, token, self.CALL,
                                       stall=lambda: self.occ.handoff("x1", "http://127.0.0.1:1", self.doc()))   # now a predecessor
        self.assertEqual(status, 409)
        self.assertIn("occupant changed during the request: x1 generation 1", detail)
        handle.assert_not_called()

    def test_a_batch_is_re_gated_before_each_item_so_a_revocation_between_items_stops_the_second(self):
        self.seat()
        token = self.chairs.mint("x1", 1)
        port = self.serve()

        def first_item_revokes(room, who, msg):
            if msg["id"] == 1:
                self.chairs.revoke("x1", 1)
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
        with patch.object(mcp, "handle", side_effect=first_item_revokes) as handle:
            status, detail = self.post(port, token, [self.CALL, dict(self.CALL, id=2)])
        self.assertEqual(status, 409)
        self.assertIn("credential no longer valid during the request", detail)
        self.assertEqual([c.args[2]["id"] for c in handle.call_args_list], [1])      # item 2 never ran


class Refusals(Rig):
    def test_a_missing_or_foreign_document_is_refused_and_the_predecessor_stays(self):
        self.seat()
        for doc, why in (("nope.md", "handoff document missing"), (None, "no path given"),
                         (str(self.dir / "outside.md"), "own workspace")):
            if doc and doc.endswith("outside.md"):
                (self.dir / "outside.md").write_text("x", encoding="utf-8")
            with self.subTest(doc=doc), self.assertRaises(Refused) as cm:
                self.occ.handoff("x1", "http://127.0.0.1:1", doc)
            self.assertIn(why, str(cm.exception))
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "candidate")), (1, None))

    def test_a_second_handoff_while_a_lease_is_open_is_refused(self):
        self.hand_off()
        self.assertTrue(wait_for(lambda: self.occ.state("x1") == "idle"))
        with self.assertRaises(Refused) as cm:
            self.occ.handoff("x1", "http://127.0.0.1:1", self.doc())
        self.assertIn("already open", str(cm.exception))

    def test_a_legacy_claude_occupant_cannot_be_handed_off(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "c1").mkdir()
            (root / "c1" / "shim.json").write_text(json.dumps({"shim_pid": os.getpid()}), encoding="utf-8")
            seat = Seating(root / "s.json", chairs=("c1",), arc=ARC)
            seat.record({"chair": "c1", "session_id": "s", "workspace": str(root)})    # a row from before generations
            a = ClaudeAdapter("c1", root=root, launch=lambda spec: None)
            a.state = lambda handle: "idle"
            occ = Occupancy(seat, {"c1": a}, self.chairs, self.room, self.approvals)
            occ.restore()
            (root / "doc.md").write_text("d", encoding="utf-8")
            with self.assertRaises(Refused) as cm:
                occ.handoff("c1", "http://127.0.0.1:1", "doc.md")
            self.assertIn("legacy occupant", str(cm.exception))

    def test_a_failed_candidate_burns_its_number_and_leaves_the_predecessor(self):
        self.seat()
        a = self.adapters["x1"]
        real = a.spawn

        def refusing(req):
            raise AdapterError("the pinned codex is not at X")
        a.spawn = refusing
        with self.assertRaises(AdapterError):
            self.occ.handoff("x1", "http://127.0.0.1:1", self.doc())
        self.assertEqual(self.occ.generation("x1"), 1)
        self.assertEqual(self.events("occupant_candidate_failed")[-1]["meta"]["generation"], 2)
        self.assertNotIn(2, self.chairs.generations("x1"))
        a.spawn = real
        self.occ.handoff("x1", "http://127.0.0.1:1", self.doc())
        self.assertEqual(self.occ.generation("x1"), 3)       # 2 stays burned: generations only move up

    def test_cancel_closes_an_open_lease(self):
        self.hand_off()
        self.assertEqual(self.occ.cancel("x1")["why"], "cancel")
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertEqual(self.events("handoff_lease_closed")[-1]["meta"]["why"], "cancel")

    def test_the_predecessor_exiting_closes_the_lease(self):
        self.hand_off()
        self.occ.ref("x1", "prev").handle.stop()             # it dies on its own
        self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertEqual(self.events("handoff_lease_closed")[-1]["meta"]["why"], "prev exited")


class FakeHandle:
    def __init__(self, g):
        self.generation, self.alive = g, True


class FakeAdapter:
    """An adapter whose spawn can be held on a gate and whose occupants' states are set by the test."""
    host, vendor, lane, seat = "app-server", "fake", "H", "CX"

    def __init__(self, ws):
        self.ws, self.gate, self.spawned, self.states, self.lock = ws, None, [], {}, threading.Lock()
        self.new_state, self.fail = "idle", None

    def spawn(self, req):
        if self.gate is not None:
            self.gate.wait(10)
        if self.fail:
            raise AdapterError(self.fail, status=502)
        h = FakeHandle(req.generation)
        with self.lock:
            self.spawned.append(h)
            self.states[id(h)] = self.new_state
        return ({"chair": req.chair, "action": "resume" if req.resume else "spawn", "session_id": f"session-{req.generation}-full-id",
                 "workspace": str(self.ws), "pid": 1, "at": "t"}, h)

    def state(self, h):
        if h is None:
            return None
        return "gone" if not h.alive else self.states.get(id(h), "idle")

    def stop(self, h, others=()):
        h.alive = False
        return {"stopped": h.generation}

    def deliver(self, h, text):
        return {"ok": 1}

    def handle_of(self, row):
        return None

    def capabilities(self):
        return {}


class VendorSwapGuard(unittest.TestCase):
    """oc#246 (REV room:276804): a vendor swap marks the seating row fresh-required. A resume is refused before anything is
    minted, stopped or started, the mark is on disk across a daemon restart, a failed fresh start leaves it, and the next
    successful spawn replaces the row, so a same-vendor resume is allowed again."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.ws = self.dir / "work"
        self.ws.mkdir()
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.a = FakeAdapter(self.ws)
        self.occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, stopper=lambda fn: fn())
        self.room.occupancy = self.occ
        self.occ.spawn("x1", "http://o")                      # generation 1, session s1
        self.occ.stop("x1", 1, why="test", idle_only=False)   # dead and released, as a recover leaves it
        self.seating.update("x1", fresh_required=True)        # what the vendor swap writes
        self.spawned = len(self.a.spawned)

    def refused_resume(self):
        with self.assertRaises(AdapterError) as cm:
            self.occ.spawn("x1", "http://o", resume=True)
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("vendor changed", str(cm.exception))
        self.assertEqual(len(self.a.spawned), self.spawned, "nothing was started")

    def test_a_resume_after_the_swap_is_refused_with_zero_spawns(self):
        self.refused_resume()
        self.assertEqual(self.chairs.generations("x1"), set(), "no credential was minted")

    def test_the_refusal_survives_a_daemon_restart(self):
        """A new Occupancy over a Seating reloaded from disk, as a restarted daemon builds them."""
        seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        seating.workspace = lambda chair: str(self.ws)
        self.assertTrue(seating.last("x1")["fresh_required"])
        self.occ = Occupancy(seating, {"x1": self.a}, self.chairs, self.room, stopper=lambda fn: fn())
        self.refused_resume()

    def test_a_failed_fresh_start_leaves_the_resume_refused(self):
        self.a.fail = "the new vendor would not start"
        with self.assertRaises(AdapterError):
            self.occ.spawn("x1", "http://o")
        self.a.fail = None
        self.refused_resume()

    def test_a_successful_fresh_start_clears_the_mark_and_a_same_vendor_resume_works(self):
        self.occ.spawn("x1", "http://o")
        self.assertNotIn("fresh_required", self.seating.last("x1"))
        self.occ.stop("x1", 2, why="test", idle_only=False)
        self.assertEqual(self.occ.spawn("x1", "http://o", resume=True)["generation"], 2)


class Lifecycle(unittest.TestCase):
    """cxc `_34` / oc `_354`: every lifecycle transition is single-winner. Each race runs on real threads released
    together, and the invariant is checked after it: the live credentials are exactly current (+ prev while a lease
    is open, + the candidate), prev is older than current, the seating row agrees, and there is one activation."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.ws = self.dir / "work"
        self.ws.mkdir()
        (self.ws / "handoff.md").write_text("h", encoding="utf-8")
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.a = FakeAdapter(self.ws)
        self.now = [1000.0]
        self.occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, clock=lambda: self.now[0],
                             stopper=lambda fn: fn())
        self.room.occupancy = self.occ

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def count(self, name):
        with self.store.lock:
            return sum(1 for e in self.store.events.values() if (e.get("meta") or {}).get("event") == name)

    def invariant(self):
        cur, prev, cand = (self.occ.ref("x1", r) for r in ("current", "prev", "candidate"))
        expected = {cur.generation} | ({prev.generation} if prev else set()) | ({cand.generation} if cand else set())
        self.assertEqual(self.chairs.generations("x1"), expected)
        if prev is not None:
            self.assertLess(prev.generation, cur.generation)
        self.assertEqual(self.seating.last("x1")["generation"], cur.generation)
        self.assertLessEqual(self.count("occupant_activated"), 1)

    def test_a_failed_fresh_spawn_burns_its_generation_so_the_next_spawn_is_higher(self):
        """P37-1 #1 (R25, 10-c1cc-A-F2): a fresh spawn whose adapter fails left no trace of its number, so the retry reused it.
        The burn is written after the failed credential is revoked, as a handoff's candidate burns its own."""
        self.a.fail = "the app-server would not start"
        with self.assertRaises(AdapterError):
            self.occ.spawn("x1", "http://o")
        self.assertEqual(self.seating.last("x1")["generation_high"], 1)
        self.assertEqual(self.chairs.generations("x1"), set())               # the failed attempt holds no credential
        self.a.fail = None
        self.occ.spawn("x1", "http://o")
        self.assertEqual(self.occ.generation("x1"), 2)

    def pending(self):
        """g1 seated and idle; a handoff whose candidate g2 is up but not yet ready."""
        self.occ.spawn("x1", "http://o")
        self.a.new_state = "starting"
        self.occ.handoff("x1", "http://o", "handoff.md")
        cand = self.occ.ref("x1", "candidate")
        self.assertIsNotNone(cand)
        return cand

    def race(self, *fns):
        start, errors = threading.Barrier(len(fns)), []

        def run(fn):
            start.wait()
            try:
                fn()
            except (Refused, AdapterError) as e:
                errors.append(e)
        ts = [threading.Thread(target=run, args=(fn,)) for fn in fns]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        return errors

    def test_cxc_s_reproducer_a_stale_second_activation_writes_nothing(self):
        cand = self.pending()
        self.a.states[id(cand.handle)] = "idle"
        self.assertTrue(self.occ._activate("x1", cand))
        self.assertFalse(self.occ._activate("x1", cand))           # the stale contender
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "prev").generation), (2, 1))
        self.invariant()

    def test_a_cancelled_candidate_s_stale_activation_writes_nothing(self):
        cand = self.pending()
        self.a.states[id(cand.handle)] = "idle"
        self.occ.cancel("x1")
        self.assertFalse(self.occ._activate("x1", cand))           # it holds the ref, not the claim
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "prev")), (1, None))
        self.assertEqual(self.count("occupant_activated"), 0)
        self.invariant()

    def test_a_timed_out_candidate_s_stale_activation_writes_nothing(self):
        cand = self.pending()
        self.now[0] += 10_000
        self.occ._advance("x1")                                    # the timeout wins
        self.a.states[id(cand.handle)] = "idle"                    # ready, too late
        self.assertFalse(self.occ._activate("x1", cand))
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "prev")), (1, None))
        self.assertEqual(self.count("occupant_activated"), 0)
        self.invariant()

    def test_the_generation_claim_refuses_a_candidate_not_newer_than_current(self):
        # Not reachable through the public verbs (a spawn waits out a candidate); the fence holds anyway.
        cand = self.pending()
        self.a.states[id(cand.handle)] = "idle"
        newer = OccupantRef("x1", 3, "s3", FakeHandle(3), {})
        self.occ._set("x1", "current", newer)
        row = dict(self.seating.last("x1"))
        self.assertFalse(self.occ._activate("x1", cand))
        self.assertIs(self.occ.ref("x1"), newer)
        self.assertEqual(self.seating.last("x1"), row)
        self.assertEqual(self.count("occupant_activated"), 0)

    def test_every_transition_waits_on_the_chair_s_lock(self):
        # Deterministic, where the races above are timing: while one transition holds the chair, no other one moves.
        cand = self.pending()
        self.a.states[id(cand.handle)] = "idle"
        verbs = {"cancel": lambda: self.occ.cancel("x1"), "advance": lambda: self.occ._advance("x1"),
                 "activate": lambda: self.occ._activate("x1", cand), "close_lease": lambda: self.occ.close_lease("x1", "x"),
                 "spawn": lambda: self._try(lambda: self.occ.spawn("x1", "http://o")),
                 "handoff": lambda: self._try(lambda: self.occ.handoff("x1", "http://o", "handoff.md"))}
        for name, fn in verbs.items():
            with self.subTest(verb=name):
                lock = self.occ._chair("x1")
                lock.acquire()
                try:
                    t = threading.Thread(target=fn)
                    t.start()
                    t.join(0.3)
                    self.assertTrue(t.is_alive(), f"{name} did not wait for the chair's lock")
                    self.assertIs(self.occ.ref("x1", "candidate"), cand)
                finally:
                    lock.release()
                t.join(10)
                self.tearDown()
                self.setUp()
                cand = self.pending()
                self.a.states[id(cand.handle)] = "idle"

    def test_activation_races_activation(self):
        cand = self.pending()
        self.a.states[id(cand.handle)] = "idle"
        self.race(*([lambda: self.occ._advance("x1")] * 4 + [lambda: self.occ._activate("x1", cand)] * 4))
        self.assertEqual(self.count("occupant_activated"), 1)
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "prev").generation), (2, 1))
        self.invariant()

    def test_activation_races_cancel(self):
        for _ in range(15):
            with self.subTest(round=_):
                self.tearDown()
                self.setUp()
                cand = self.pending()
                self.a.states[id(cand.handle)] = "idle"
                self.race(lambda: self.occ._advance("x1"), lambda: self.occ.cancel("x1"))
                activated, cancelled = self.count("occupant_activated"), self.count("occupant_candidate_failed")
                self.assertEqual(activated + cancelled, 1)               # one winner, never both
                self.invariant()

    def test_activation_races_the_timeout(self):
        for _ in range(15):
            with self.subTest(round=_):
                self.tearDown()
                self.setUp()
                cand = self.pending()
                self.now[0] += 10_000                                    # past HANDOFF_START_S, still starting
                self.race(lambda: self.occ._advance("x1"), lambda: self.occ._activate("x1", cand))
                self.assertEqual(self.count("occupant_activated") + self.count("occupant_candidate_failed"), 1)
                self.invariant()

    def test_duplicate_handoffs_race_and_one_starts(self):
        self.occ.spawn("x1", "http://o")
        self.a.gate = threading.Event()
        before = len(self.a.spawned)
        results = []

        def start():
            try:
                results.append(self.occ.handoff("x1", "http://o", "handoff.md"))
            except Refused as e:
                results.append(e)
        ts = [threading.Thread(target=start) for _ in range(4)]
        for t in ts:
            t.start()
        self.assertTrue(wait_for(lambda: sum(isinstance(r, Refused) for r in results) == 3))
        self.a.gate.set()
        for t in ts:
            t.join(10)
        self.assertEqual(len(self.a.spawned) - before, 1)               # one candidate process, never two
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1)
        self.invariant()

    def test_a_cancel_while_the_candidate_starts_wins_and_the_late_candidate_is_stopped(self):
        self.occ.spawn("x1", "http://o")
        self.a.gate = threading.Event()
        out = []
        t = threading.Thread(target=lambda: out.append(self._try(lambda: self.occ.handoff("x1", "http://o", "handoff.md"))))
        t.start()
        self.assertTrue(wait_for(lambda: self.occ.ref("x1", "candidate") is not None))   # reserved, spawning
        self.assertEqual(self.occ.cancel("x1")["cancelled"], 2)
        self.a.gate.set()
        t.join(10)
        self.assertIsInstance(out[0], Refused)
        self.assertIn("cancelled while it started", str(out[0]))
        self.assertFalse(self.a.spawned[-1].alive)                       # the late candidate was stopped
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "candidate")), (1, None))
        self.invariant()

    def test_a_start_that_fails_after_a_cancel_won_writes_no_second_record(self):
        self.occ.spawn("x1", "http://o")
        self.a.gate, self.a.fail = threading.Event(), "boom"
        out = []
        t = threading.Thread(target=lambda: out.append(self._try(lambda: self.occ.handoff("x1", "http://o", "handoff.md"))))
        t.start()
        self.assertTrue(wait_for(lambda: self.occ.ref("x1", "candidate") is not None))
        self.occ.cancel("x1")
        self.a.gate.set()
        t.join(10)
        self.assertIsInstance(out[0], AdapterError)
        self.assertEqual(self.count("occupant_candidate_failed"), 1)       # the cancel's, and only it
        self.invariant()

    def test_a_plain_spawn_waits_out_a_handoff_and_closes_a_lease_on_the_record(self):
        cand = self.pending()
        with self.assertRaises(AdapterError) as cm:
            self.occ.spawn("x1", "http://o")
        self.assertIn("candidate is starting", cm.exception.detail)
        self.a.states[id(cand.handle)] = "idle"
        self.occ._advance("x1")                                          # g2 current, g1 on its lease
        self.occ.spawn("x1", "http://o")
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertEqual(self.count("handoff_lease_closed"), 1)          # closed on the record, not just revoked
        self.invariant()

    def test_two_lease_closes_race_and_one_writes(self):
        cand = self.pending()
        self.a.states[id(cand.handle)] = "idle"
        self.occ._advance("x1")
        prev = Principal("x1", 1, "prev")
        self.race(lambda: self.occ.wrap(prev), lambda: self.occ.cancel("x1"), lambda: self.occ.close_lease("x1", "x"))
        self.assertEqual(self.count("handoff_lease_closed"), 1)
        self.invariant()

    # ---- P23-269 S2b: a generation's temp root is retired only where its process is PROVEN gone ----
    def ends(self):
        """Patch chair_tmp.retire; -> the calls it will have recorded as (chairs root, chair, generation)."""
        calls = []
        patcher = patch("room.chair_tmp.retire", side_effect=lambda *args: calls.append(args) or True)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_a_fresh_spawn_over_a_live_occupant_retires_its_root_once_the_new_one_is_recorded(self):
        calls = self.ends()
        self.occ.spawn("x1", "http://o")
        self.assertEqual(calls, [])
        self.occ.spawn("x1", "http://o")
        self.assertEqual(calls, [(config.CHAIRS_ROOT, "x1", 1)])
        self.assertEqual(self.occ.generation("x1"), 2)

    def test_a_resume_retires_nothing(self):
        calls = self.ends()
        self.occ.spawn("x1", "http://o")
        self.occ.spawn("x1", "http://o", resume=True)
        self.assertEqual(calls, [])

    def test_a_plain_stop_retires_nothing_and_the_next_fresh_spawn_retires_the_vacated_generation(self):
        calls = self.ends()
        self.occ.spawn("x1", "http://o")
        self.occ.stop("x1", 1, why="test", idle_only=False)
        self.assertEqual(calls, [])
        self.occ.spawn("x1", "http://o")
        self.assertEqual(calls, [(config.CHAIRS_ROOT, "x1", 1)])

    def test_a_failed_fresh_launch_keeps_the_old_root_until_a_replacement_is_recorded(self):
        calls = self.ends()
        self.occ.spawn("x1", "http://o")
        self.a.fail = "the app-server would not start"
        with self.assertRaises(AdapterError):
            self.occ.spawn("x1", "http://o")
        self.assertEqual(calls, [])
        self.a.fail = None
        self.occ.spawn("x1", "http://o")
        self.assertEqual(calls, [(config.CHAIRS_ROOT, "x1", 1)])

    def test_a_cancelled_candidate_with_a_proven_stop_retires_its_root(self):
        calls = self.ends()
        cand = self.pending()
        self.occ.cancel("x1")
        self.assertEqual(calls, [(config.CHAIRS_ROOT, "x1", cand.generation)])

    def test_an_unproven_stop_retires_nothing(self):
        calls = self.ends()
        cand = self.pending()
        self.a.stop = Mock(side_effect=AdapterError("would not stop", status=502))
        self.occ.cancel("x1")
        self.assertEqual(calls, [])
        self.assertIsNotNone(cand)

    def test_a_lease_close_retires_the_predecessor_root_but_the_successor_going_current_does_not(self):
        calls = self.ends()
        cand = self.pending()
        self.a.states[id(cand.handle)] = "idle"
        self.occ._advance("x1")
        self.assertEqual(calls, [])                                       # the successor being current is not the end of the predecessor
        self.occ.close_lease("x1", "x")
        self.assertEqual(calls, [(config.CHAIRS_ROOT, "x1", 1)])

    # ---- oc#104 slice 1: the chair's lock is not held while the adapter starts a process ----
    def in_flight(self, **kw):
        """g1 seated; then a spawn (or resume) held in the adapter on a gate, on its own thread. -> (thread, out)."""
        self.occ.spawn("x1", "http://o")
        self.a.gate, out = threading.Event(), []
        t = threading.Thread(target=lambda: out.append(self._try(lambda: self.occ.spawn("x1", "http://o", **kw))))
        t.start()
        self.assertTrue(wait_for(lambda: "x1" in self.occ._flights))
        return t, out

    def test_a_second_resume_while_one_is_in_flight_is_a_409_not_a_queue(self):
        """room:45542/45548: a resume POST queued ~128 s behind the boot resume on the chair's lock, then stopped the
        app-server that resume had just started. Now it is refused at once, and so is a handoff."""
        t, out = self.in_flight(resume=True)
        with self.assertRaises(AdapterError) as cm:
            self.occ.spawn("x1", "http://o", resume=True)             # returns at once: nothing waits on the lock
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("in flight", cm.exception.detail)
        with self.assertRaises(Refused):
            self.occ.handoff("x1", "http://o", "handoff.md")
        self.a.gate.set()
        t.join(10)
        self.assertEqual(out[0]["action"], "resume")
        self.assertEqual(len(self.a.spawned), 2)                         # g1's, and the one resume: never a third
        self.assertIs(self.occ.ref("x1").handle, self.a.spawned[-1])
        self.assertEqual(self.occ._flights, {})
        self.invariant()

    def test_a_stop_during_a_spawn_returns_at_once_and_the_late_return_is_stopped(self):
        """oc g63 room:45789: a stop is never refused by a spawn in flight; it supersedes it."""
        t, out = self.in_flight()                                        # a fresh spawn of g2
        self.assertEqual(self.occ.stop("x1", 1), {"stopping": 1, "abandoned": 2})
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        self.a.gate.set()
        t.join(10)
        self.assertIsInstance(out[0], AdapterError)
        self.assertEqual(out[0].status, 409)
        self.assertFalse(self.a.spawned[-1].alive)                       # what the late start started was stopped
        self.assertEqual((self.count("occupant_spawn_abandoned"), self.count("occupant_spawn_returned_late")), (1, 1))
        self.assertIsNone(self.occ.ref("x1"))                            # g1 vacated, as a stop does
        self.assertEqual(self.chairs.generations("x1"), set())           # and no credential outlives either

    def test_a_stop_during_a_resume_flight_moves_the_stop_epoch_and_the_late_return_is_refused(self):
        """P23-235: an owner stop landing in a self-heal's own resume flight is what cancels the heal (it reads this epoch)."""
        t, out = self.in_flight(resume=True)
        self.assertEqual(self.occ.stop_epoch("x1"), 0)
        self.occ.stop("x1", 1)
        self.assertEqual(self.occ.stop_epoch("x1"), 1)
        self.a.gate.set()
        t.join(10)
        self.assertIsInstance(out[0], AdapterError)
        self.assertEqual(out[0].status, 409)

    def test_a_spawn_in_flight_past_the_deadline_is_superseded(self):
        t1, out1 = self.in_flight(resume=True)
        self.now[0] += SPAWN_DEADLINE_S
        out2 = []
        t2 = threading.Thread(target=lambda: out2.append(self._try(lambda: self.occ.spawn("x1", "http://o",
                                                                                           resume=True))))
        t2.start()
        self.assertTrue(wait_for(lambda: self.count("occupant_spawn_abandoned") == 1))
        self.a.gate.set()
        t1.join(10)
        t2.join(10)
        self.assertIsInstance(out1[0], AdapterError)                     # the dead one, whenever it returns
        self.assertEqual(out2[0]["action"], "resume")
        cur = self.occ.ref("x1")
        self.assertEqual([h for h in self.a.spawned if h.alive], [cur.handle])   # one live process: the winner's
        self.assertEqual(self.chairs.generations("x1"), {1})           # a resume keeps its number: never revoked
        self.assertEqual(self.occ.stop_epoch("x1"), 0, "a superseded flight is not a stop")
        self.invariant()

    @staticmethod
    def _try(fn):
        try:
            return fn()
        except (Refused, AdapterError) as e:
            return e


@patch.object(bridge, "WAKE_FYI_HOLD_S", 0)
class QuietWake(unittest.TestCase):
    """oc#81 (cc6 after R5, 9-25; measured 9-26 in _scratch/probes/oc81_selfprobe.txt): a Claude turn that ends with a
    background task still running reads `busy` to the vendor for as long as the task lives, so the Waker, which types
    only into an idle chair, never woke it. A Claude chair the vendor calls busy that has made no tool call, and had no
    forced wake, for QUIET_WAKE_S is woken anyway. Its state stays the vendor's word (cxc2 room:32536)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.ws = self.dir / "work"
        self.ws.mkdir()
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.now = [1000.0]
        self.typed = []
        self.waker = Waker(lambda address, text: self.typed.append(text) or {"ok": 1})

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def seat(self, vendor="claude"):
        """x1 seated at now, then busy by the vendor's word."""
        self.a = FakeAdapter(self.ws)
        self.a.vendor = vendor
        self.occ = self.occupancy()
        self.occ.spawn("x1", "http://o")
        self.a.states[id(self.occ.ref("x1").handle)] = "busy"

    def occupancy(self):
        """A daemon started at now."""
        occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, clock=lambda: self.now[0],
                        stopper=lambda fn: fn())
        self.room.occupancy = occ
        return occ

    def mail(self, body="an order"):
        self.room._say("oc", {"to": "x1", "body": body})

    def after(self, s):
        """s seconds on, then one bridge pass. -> the number of wakes typed so far."""
        self.now[0] += s
        self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)
        return len(self.typed)

    def test_a_busy_claude_chair_quiet_past_the_grace_is_woken_once_and_stays_busy(self):
        self.seat()
        self.mail()
        self.assertEqual(self.after(QUIET_WAKE_S - 1), 0)          # inside the grace: a turn may be thinking
        self.assertEqual(self.after(2), 1)
        self.assertEqual(self.after(QUIET_WAKE_S + 1), 1)          # the same batch is never announced twice
        self.assertEqual(self.occ.state("x1"), "busy")             # the vendor's word is not relabelled

    def test_a_tool_call_on_either_hook_resets_the_quiet_clock(self):
        self.seat()
        self.mail()
        srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs, seating=self.seating,
                          adapters={"x1": self.a}, occupancy=self.occ,
                          approvals=types.SimpleNamespace(decide=lambda chair, body, generation=None: {"decision": "allow"}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        srv.origin = f"http://127.0.0.1:{port}"
        token = self.chairs.mint("x1", self.occ.generation("x1"))

        def post(path, body):
            r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST", data=json.dumps(body).encode(),
                                       headers={"Content-Type": "application/json", "X-Room-Chair": "x1",
                                                "Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(r) as resp:
                return json.loads(resp.read())
        try:
            for path, body in (("/api/approve", {"tool_name": "Bash", "tool_input": {}}),     # PreToolUse: a long tool starts
                               ("/api/chair/posttool", {"tool_use_id": "t"})):                # PostToolUse: it ends
                with self.subTest(path=path):
                    self.now[0] += QUIET_WAKE_S - 10
                    post(path, body)
                    self.assertEqual(self.after(QUIET_WAKE_S - 1), 0, f"{path} did not reset the quiet clock")
            self.assertEqual(self.after(2), 1)
        finally:
            srv.shutdown(); srv.server_close()

    def test_a_forced_wake_starts_a_new_quiet_epoch(self):
        self.seat()
        self.mail("one")
        self.assertEqual(self.after(QUIET_WAKE_S + 1), 1)
        self.mail("two")                                           # new mail, still busy
        self.assertEqual(self.after(QUIET_WAKE_S - 1), 1)          # one forced wake per quiet epoch, not one per poll
        self.assertEqual(self.after(2), 2)

    def test_a_restart_gives_every_busy_chair_the_grace_again(self):
        self.seat()
        self.now[0] += 10_000                                      # seated long ago, quiet ever since
        ref = self.occ.ref("x1")
        self.occ = self.occupancy()                                # the daemon restarts...
        self.occ._set("x1", "current", ref)                        # ...and restores the same occupant
        self.mail()
        self.assertEqual(self.after(QUIET_WAKE_S - 1), 0)
        self.assertEqual(self.after(2), 1)

    def test_a_busy_codex_chair_is_never_quiet_woken(self):
        """Codex's busy is the room's own turn tracking (codex.py), not a vendor guess."""
        self.seat(vendor="codex")
        self.mail()
        self.assertEqual(self.after(10 * QUIET_WAKE_S), 0)

    def test_an_idle_chair_is_still_woken_at_once(self):
        self.seat()
        self.a.states[id(self.occ.ref("x1").handle)] = "idle"
        self.mail()
        self.assertEqual(self.after(1), 1)


@patch.object(bridge, "WAKE_FYI_HOLD_S", 0)
class Generations(Rig):
    def test_a_restart_fails_closed(self):
        """An open lease never survives a boot: the predecessor's credential is revoked and the close recorded."""
        self.hand_off()
        prev_token = self.chairs.mint("x1", 1)
        self.fleet.stop_all()                                # the old daemon's app-servers die with it
        occ = self.make_occupancy()
        occ.restore()
        self.assertIsNone(self.chairs.verify("x1", prev_token))
        with self.assertRaises(Stale):                        # and a caller still holding it is told so, by name
            occ.principal("x1", prev_token)
        self.assertEqual(self.events("handoff_lease_closed")[-1]["meta"]["why"], "daemon restart")
        self.assertFalse(self.seating.last("x1")["prev"]["lease_open"])
        self.assertEqual(self.chairs.generations("x1"), {2})

    def test_the_generation_only_moves_up(self):
        self.seat()
        self.assertEqual(self.occ.generation("x1"), 1)
        self.occ.spawn("x1", "http://127.0.0.1:1", resume=True)
        self.assertEqual(self.occ.generation("x1"), 1)       # a resume is the same occupant
        self.occ.spawn("x1", "http://127.0.0.1:1")
        self.assertEqual(self.occ.generation("x1"), 2)       # a fresh spawn is the next
        self.assertEqual(self.chairs.generations("x1"), {2})  # and every older credential is revoked
        self.seating.update("x1", generation_high=5)          # a burned candidate's number
        self.occ.spawn("x1", "http://127.0.0.1:1", resume=True)
        self.assertEqual(self.seating.last("x1")["generation_high"], 5)   # survives a resume's record
        self.occ.spawn("x1", "http://127.0.0.1:1")
        self.assertEqual(self.occ.generation("x1"), 6)

    def test_the_spawn_event_is_in_the_log_before_the_seating_record(self):
        """oc#221 f-r F1: a bridge pass that sees the chair seated must already see its spawn (bridge.mail_floor reads it),
        or it falls back to the record's time and settles the mail the empty chair was owed as history."""
        seen, real = [], self.seating.record

        def record(echo):
            seen.append((echo.get("session_id"), [e["meta"].get("session_id") for e in self.events("spawn")]))
            return real(echo)

        self.seating.record = record
        self.seat()
        self.occ.spawn("x1", "http://127.0.0.1:1")
        self.assertEqual(len(seen), 2)
        for sid, spawned in seen:
            self.assertIn(sid, spawned)

    def test_a_fresh_chair_s_first_delivery_is_its_ignition_and_a_resume_gets_none(self):
        """p1 §2.1, both lanes the same way: the room delivers it, and nothing reaches the chair first."""
        self.seat()
        self.room._say("oc", {"to": "x1", "body": "an order"})
        self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)
        self.assertTrue(wait_for(lambda: len(self.delivered) >= 2))
        texts = [t for _, _, t in self.delivered]
        self.assertTrue(texts[0].startswith("IGNITION x1"))
        n = len(self.delivered)
        self.occ.spawn("x1", "http://127.0.0.1:1", resume=True)
        self.assertTrue(wait_for(lambda: self.occ.state("x1") == "idle"))
        self.assertFalse(any(t.startswith("IGNITION") for _, _, t in self.delivered[n:]))
        self.assertEqual(len(self.events("ignition")), 1)

    def test_a_row_from_before_generations_reads_as_g1_and_its_token_as_g1(self):
        legacy = self.chairs.mint("x1")                       # the chair-wide token of today's chairs
        self.seating.record({"chair": "x1", "session_id": "s"})
        self.occ.restore()
        self.assertEqual(self.occ.generation("x1"), 1)
        self.assertEqual(self.occ.principal("x1", legacy), Principal("x1", 1, "current"))

    def test_a_burned_number_alone_is_no_occupant_after_a_restart(self):
        """orch#412: a first spawn that failed leaves {chair, generation_high} and no session. restore() made it a current
        occupant, so the seat read 'has a current occupant' forever. It is vacant, and the next spawn takes the next number."""
        self.seating.update("x1", generation_high=1)           # what spawn's failure path writes for a chair with no row
        occ = self.make_occupancy()
        occ.restore()
        self.assertIsNone(occ.ref("x1"))
        self.assertEqual(occ.vacancy("x1"), [])
        self.assertEqual(occ.spawn("x1", "http://127.0.0.1:1", vacant_only=True)["generation"], 2)


class GenerationRule(unittest.TestCase):
    """occ D2 + Fable F1: ONE owner (seating.generation_of) of "0 unseated, 1 for a record from before generations",
    and one for a token key's generation (mcp.Chairs._generation). Every other reader calls them."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.occ = Occupancy(self.seating, {"x1": FakeAdapter(self.dir)}, self.chairs, self.room, stopper=lambda fn: fn())

    def test_the_owner_unseated_is_0_a_legacy_record_is_1_else_its_own(self):
        self.assertEqual([generation_of(r) for r in (None, {}, {"chair": "x1"}, {"chair": "x1", "generation": 7})],
                         [0, 0, 1, 7])

    def test_occupancy_and_the_roster_read_the_same_number(self):
        for rec in ({"chair": "x1", "session_id": "s"}, {"chair": "x1", "session_id": "s", "generation": 5}):
            with self.subTest(rec=rec):
                self.seating.record(rec)
                self.assertEqual(self.occ.generation("x1"), self.seating.merge([])[0]["generation"])

    def test_record_carries_generation_high_by_the_same_rule(self):
        """Fable seating F1: record's high-water mark reads a row's generation through generation_of, never its own
        inline `or 0`, so a legacy row (no generation) counts as 1 in both."""
        self.seating.update("x1", generation_high=3)
        for gen in (None, 1, 5):
            with self.subTest(gen=gen):
                self.seating.update("x1", generation_high=3)
                row = self.seating.record({"chair": "x1", "session_id": "s", "generation": gen})
                self.assertEqual(row["generation_high"], max(3, generation_of(row)))

    def test_the_next_generation_of_an_unseated_chair_is_1_and_of_a_legacy_one_2(self):
        self.assertEqual(self.occ._next_generation("x1"), 1)
        self.seating.record({"chair": "x1", "session_id": "s"})
        self.assertEqual(self.occ._next_generation("x1"), 2)

    def test_a_stale_token_on_an_empty_chair_says_it_is_empty_not_generation_1(self):
        tok = self.chairs.mint("x1", 3)
        self.chairs.revoke("x1", 3)
        with self.assertRaises(Stale) as cm:
            self.occ.principal("x1", tok)
        self.assertIn("current none (the chair is empty)", str(cm.exception))

    def test_a_bare_token_key_is_generation_1_and_a_generation_key_its_own(self):
        self.chairs.mint("x1")
        self.chairs.mint("x1", 4)
        self.assertEqual(self.chairs.generations("x1"), {1, 4})
        self.assertEqual(self.chairs.verify("x1", self.chairs.mint("x1")), 1)


class BootResume(unittest.TestCase):
    """oc `_677` (cc5's (c)): an app-server dies with the daemon, its thread does not. At boot each chair whose vendor
    cannot outlive the daemon, and that the last run left up, is resumed; everything else stays as it was."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.ws = self.dir / "work"
        self.ws.mkdir()
        self.log = db.Log(self.dir / "room.db")
        self.a = FakeAdapter(self.ws)
        self.a.resumes_at_boot = True
        self.run_ = self.new_run()

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def new_run(self, adapters=None):
        """One daemon run on the same disk: a fresh store, room and occupancy, its boot recorded, then restore."""
        self.store = Store()
        db.replay(self.log, self.store)
        chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        room = mcp.Room(self.store, self.log, ARC, chairs=chairs)
        seating = Seating(self.dir / "seating.json", chairs=tuple(adapters or ("x1",)), arc=ARC)
        seating.workspace = lambda chair: str(self.ws)
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", body="boot", meta={"event": "boot"})
        occ = Occupancy(seating, adapters or {"x1": self.a}, chairs, room, stopper=lambda fn: fn())
        room.occupancy = occ
        occ.restore()
        return occ

    def spawns(self):
        with self.store.lock:
            evs = sorted(self.store.events.values(), key=lambda e: e["source"]["rowid"])
        return [e["meta"] for e in evs if (e.get("meta") or {}).get("event") == "spawn"]

    def test_a_chair_the_last_run_left_up_is_resumed_on_its_thread_by_the_room(self):
        self.run_.spawn("x1", "http://o")
        occ = self.new_run()
        out = occ.resume_at_boot("http://o")
        self.assertEqual(out["x1"]["action"], "resume")
        self.assertEqual(self.spawns()[-1]["action"], "resume")
        self.assertEqual(self.spawns()[-1]["by"], "room")
        self.assertEqual(occ.ref("x1").generation, 1)                  # a resume keeps the generation

    def test_it_chains_a_boot_resume_is_itself_left_up_for_the_next_boot(self):
        self.run_.spawn("x1", "http://o")
        self.new_run().resume_at_boot("http://o")
        out = self.new_run().resume_at_boot("http://o")
        self.assertEqual(out["x1"]["action"], "resume")

    def test_a_chair_left_down_a_run_ago_stays_down(self):
        self.run_.spawn("x1", "http://o")
        self.new_run()                                                   # a run that never resumed it (x1 today)
        self.assertEqual(self.new_run().resume_at_boot("http://o"), {})

    def test_a_durable_vacated_or_stopping_row_vetoes_boot_resume_whatever_the_log_says(self):
        """cxc2 F1 re-review: the daemon dies after `vacated` (or `stopping`) is written and before occupant_vacated is
        logged, so the log still ends at `spawn`; the stopped chair is not resumed."""
        for mark in ("vacated", "stopping"):
            with self.subTest(mark=mark):
                self.run_.spawn("x1", "http://o")
                self.run_.seating.update("x1", **{mark: {"generation": self.run_.generation("x1"), "why": "crash window",
                                                          "how": "stop"}})
                occ = self.new_run()
                self.assertEqual(occ.resume_at_boot("http://o"), {})
                self.run_ = occ

    def test_a_stop_during_the_boot_resume_resumes_no_later_chair(self):
        """P37-1 #5 (R25 shutdown vs boot resume). Bound: the check runs between chairs, so it keeps LATER chairs down; a
        resume already in flight when the stop arrives still finishes (a separate residual, P37-11)."""
        a1, a2 = self.refusing(), self.refusing()
        run = self.new_run({"x1": a1, "x2": a2})
        run.spawn("x1", "http://o")
        run.spawn("x2", "http://o")
        occ = self.new_run({"x1": a1, "x2": a2})
        stop, before, real = threading.Event(), len(a2.spawned), a1.spawn

        def spawn(req):
            out = real(req)
            stop.set()                                      # the daemon is told to stop while the first chair resumes
            return out
        a1.spawn = spawn
        out = occ.resume_at_boot("http://o", stop=stop)
        self.assertEqual(list(out), ["x1"])
        self.assertEqual(len(a2.spawned), before)           # x2 was never started

    def refusing(self):
        """The fake adapter, with a stop that fails the way a pane that will not die does, and resumes at boot."""
        a = FakeAdapter(self.ws)
        a.resumes_at_boot, a.refuse = True, None

        def stop(h, others=()):
            if a.refuse:
                raise AdapterError(a.refuse)
            h.alive = False
            return {"stopped": h.generation}
        a.stop = stop
        return a

    def test_a_chair_whose_stop_failed_is_still_up_and_resumed_at_boot(self):
        """Fable F4 on 9320b18 (oc room:6019): a failed stop leaves the occupant current, so the last run left it UP.
        Its log ends occupant_stopping -> occupant_stop_failed; reading that as down seated it at boot and never
        resumed it, on a handle whose app-server died with the old daemon."""
        a = self.refusing()
        run = self.new_run({"x1": a})
        run.spawn("x1", "http://o")
        a.refuse = "the pane would not die"
        run.stop("x1", run.generation("x1"))
        self.assertIsNotNone(run.ref("x1"), "a failed stop keeps the occupant current")
        occ = self.new_run({"x1": a})
        self.assertIn("x1", occ.left_up())
        out = occ.resume_at_boot("http://o")
        self.assertEqual(out["x1"]["action"], "resume")

    def hand_off(self):
        """x1 spawned in one run, then handed off in the next, whose window holds no spawn event of its own (qc_a's shape: its
        occupant came to the run live, as a pane does). The successor, generation 2, is current with occupant_activated only."""
        (self.ws / "handoff.md").write_text("where I am, what is next", encoding="utf-8")
        self.run_.spawn("x1", "http://o")
        self.a.handle_of = lambda row: FakeHandle(1)
        self.run_ = self.new_run()
        self.run_.handoff("x1", "http://o", "handoff.md")
        self.assertEqual(self.run_.generation("x1"), 2)
        with self.store.lock:
            evs = sorted(self.store.events.values(), key=lambda e: e["source"]["rowid"])
        last_boot = max(i for i, e in enumerate(evs) if (e.get("meta") or {}).get("event") == "boot")
        self.assertNotIn("spawn", [(e.get("meta") or {}).get("event") for e in evs[last_boot:]])

    def test_a_chair_made_current_by_a_handoff_is_left_up_and_resumed_at_boot(self):
        """P23-222 (qc_a, 10-28): a handoff successor has no spawn event of its own, only occupant_activated, so the next
        boot read it as down and never resumed it, with nothing said."""
        self.hand_off()
        occ = self.new_run()
        self.assertIn("x1", occ.left_up())
        out = occ.resume_at_boot("http://o")
        self.assertEqual((out["x1"]["action"], out["x1"]["generation"]), ("resume", 2))

    def test_a_handed_off_chair_that_was_vacated_afterwards_stays_down(self):
        self.hand_off()
        self.run_.vacate("x1", "test")
        occ = self.new_run()
        self.assertNotIn("x1", occ.left_up())
        self.assertEqual(occ.resume_at_boot("http://o"), {})

    def test_a_handed_off_chair_that_was_stopped_afterwards_stays_down(self):
        self.hand_off()
        self.run_.close_lease("x1", "wrap")                      # a stop is refused while the predecessor's lease is open
        self.run_.stop("x1", 2, why="test", idle_only=False)
        occ = self.new_run()
        self.assertNotIn("x1", occ.left_up())
        self.assertEqual(occ.resume_at_boot("http://o"), {})

    def test_a_spawn_or_resume_over_an_unproven_stop_launches_nothing(self):
        """R15 (cold review 3-c1cx-F1, 10-c1cc-A-F1): the old occupant still holds its process and credential, so a new one
        beside it is refused by name before a credential is minted or a candidate reserved. Both verbs."""
        for resume in (False, True):
            with self.subTest(resume=resume):
                a = self.refusing()
                run = self.new_run({"x1": a})
                run.spawn("x1", "http://o")
                old, held = run.ref("x1"), run.chairs.generations("x1")
                a.refuse = "the pane would not die"
                with self.assertRaises(AdapterError) as cm:
                    run.spawn("x1", "http://o", resume=resume)
                self.assertEqual(cm.exception.status, 409)
                self.assertIn("not proven stopped", cm.exception.detail)
                self.assertEqual(len(a.spawned), 1, "a process was launched beside the unstopped one")
                self.assertIs(run.ref("x1"), old)
                self.assertEqual(run.chairs.generations("x1"), held, "a credential was minted or revoked")
                self.assertIsNone(run.ref("x1", "candidate"))
                self.assertEqual(run._flights, {})
                a.refuse = None
                self.assertEqual(run.spawn("x1", "http://o", resume=resume)["generation"], run.generation("x1"))   # proven: goes on

    def test_the_orphan_sweep_marks_what_it_finds_on_disk(self):
        """R13a: the orphan sweep's runtime carries orphan=True, so shim.stop never force-ends the pid a disk report names."""
        a = self.refusing()
        a.host, a.root = "pane", str(self.ws)
        run = self.new_run({"x1": a})
        gdir = self.ws / "x1" / "g7"
        gdir.mkdir(parents=True)
        report = {"shim_pid": 1, "shim_created": 2, "child_pid": 3, "child_created": 4, "started_at": 0, "exit_code": None}
        seen = []
        run.stopper = lambda fn: fn()
        with patch.object(occupancy_mod.shim, "live_reports", return_value=[(7, report, gdir)]), \
                patch.object(run, "_stop_kept", side_effect=lambda chair, ad, kept, why, **m: seen.append(kept)):
            run._reap_orphans()
        self.assertEqual([k["generation"] for k in seen], [7])
        self.assertIs(seen[0]["runtime"].get("orphan"), True)

    def test_a_stop_that_failed_and_then_succeeded_stays_down(self):
        a = self.refusing()
        run = self.new_run({"x1": a})
        run.spawn("x1", "http://o")
        a.refuse = "the pane would not die"
        run.stop("x1", run.generation("x1"))
        a.refuse = None
        run.stop("x1", run.generation("x1"))                             # the retry, proven
        self.assertEqual(self.new_run({"x1": a}).resume_at_boot("http://o"), {})

    def test_a_chair_the_last_run_vacated_stays_down(self):
        self.run_.spawn("x1", "http://o")
        self.run_.vacate("x1", "test")
        self.assertEqual(self.new_run().resume_at_boot("http://o"), {})

    def test_a_failed_boot_resume_is_recorded_and_the_next_boot_leaves_it_down(self):
        self.run_.spawn("x1", "http://o")
        self.a.fail = "app-server would not start"
        out = self.new_run().resume_at_boot("http://o")
        self.assertIn("would not start", out["x1"]["error"])
        with self.store.lock:
            failed = [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "boot_resume_failed"]
        self.assertEqual(len(failed), 1)
        self.a.fail = None
        self.assertEqual(self.new_run().resume_at_boot("http://o"), {})

    def test_a_chair_whose_orphan_could_not_be_stopped_is_not_resumed_and_oc_is_told(self):
        """oc#104 slice 2, cxc2 room:46742 #1: resuming beside a live orphan on the same thread is the duplicate the
        sweep exists to prevent. That chair is skipped this boot, recorded and told; an orphan proven stopped is not."""
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("REV",)),
                                                              "oc": roomconfig.Chair("claude", roles=("OC",))}))
        self.addCleanup(roomconfig.freeze, was)
        self.run_.spawn("x1", "http://o")
        occ = self.new_run()
        before = len(self.a.spawned)
        skip = occ.swept([{"chair": "x1", "generation": 1, "pid": 50668, "boot_id": "b0",
                           "result": "NOT stopped: still running 5.0s after TerminateProcess"},
                          {"chair": "x9", "generation": 2, "pid": 64608, "boot_id": "b0", "result": "stopped"}])
        out = occ.resume_at_boot("http://o", skip=skip)
        self.assertIn("could not be stopped", out["x1"]["error"])
        self.assertEqual(len(self.a.spawned), before)                    # no second app-server on that thread
        with self.store.lock:
            evs = [e["meta"] for e in self.store.events.values() if e.get("meta")]
        self.assertEqual([m["event"] for m in evs if m["event"].startswith("codex_orphan")],
                         ["codex_orphan_stop_failed", "codex_orphan_stopped"])
        self.assertEqual(sum(m["event"] == "boot_resume_failed" for m in evs), 1)
        told = [m for m in evs if m["event"] == "resume_failed_told"]
        self.assertEqual(len(told), 1)

    def told_of_failed_resume(self, holders):
        """A boot resume that fails, under a config whose OC holders are `holders`: the rows that tell someone."""
        chairs = {"x1": roomconfig.Chair("codex", roles=("OC",) if "x1" in holders else ("REV",))}
        chairs.update({h: roomconfig.Chair("claude", roles=("OC",)) for h in holders if h != "x1"})
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
        self.addCleanup(roomconfig.freeze, was)
        self.run_.spawn("x1", "http://o")
        self.a.fail = "initialize: no reply in 30s"
        self.new_run().resume_at_boot("http://o")
        with self.store.lock:
            return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "resume_failed_told"]

    def test_a_failed_boot_resume_is_told_to_the_oc_holders(self):
        """cc10, oc g57 room:39970: the boot_resume_failed row goes to the chair alone, and a chair that did not come
        back reads nothing. cxc2 was down 20 min at 12:50Z and OC never saw 39190."""
        told, = self.told_of_failed_resume(["oc"])
        self.assertEqual((told["to"], told["kind"]), (["oc"], "say"))
        self.assertIn("x1 was not resumed at boot: initialize: no reply in 30s", told["body"])
        self.assertIn("seat op=recover name=x1 generation=1 action=fresh", told["body"])

    def test_the_failed_chair_is_never_told_so_as_the_only_oc_it_goes_to_the_room_log(self):
        told, = self.told_of_failed_resume(["x1"])
        self.assertEqual((told["to"], told["kind"]), (["room"], "say"))
        self.assertTrue(told["body"].startswith("x1 was not resumed at boot"))

    def test_with_no_oc_holder_it_goes_to_the_room_log_not_the_owner(self):
        told, = self.told_of_failed_resume([])
        self.assertEqual((told["to"], told["kind"]), (["room"], "say"))

    def told_of_death(self, holders):
        """cxe1's live death (room:58442, 58446) under a config whose OC holders are `holders`: busy, then its
        systemError leaves the adapter `gone`, and the next roster passes detach it. -> the rows that tell someone."""
        chairs = {"x1": roomconfig.Chair("codex", roles=("OC",) if "x1" in holders else ("REV",))}
        chairs.update({h: roomconfig.Chair("claude", roles=("OC",)) for h in holders if h != "x1"})
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
        self.addCleanup(roomconfig.freeze, was)
        self.run_.spawn("x1", "http://o")
        seating = self.run_.seating
        seating.on_detach = self.run_.tell_death
        for seen in ("busy", "gone", "gone"):                 # 🔴 a set witness: the default reads the live shim
            seating.witness = lambda chair, seen=seen: seen
            seating.merge([])
        with self.store.lock:
            return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "death_told"]

    def test_a_live_death_is_told_to_the_oc_holders_once(self):
        """oc note 59002: the `detached` row goes to the dead chair alone, and a dead chair reads nothing."""
        told, = self.told_of_death(["oc"])
        self.assertEqual((told["to"], told["kind"]), (["oc"], "say"))
        sid = self.run_.seating.last("x1")["session_id"]
        self.assertGreater(len(sid), 8)
        self.assertIn(f"x1 is gone: session {sid} was busy", told["body"])
        self.assertIn("seat op=recover name=x1 generation=1 action=resume", told["body"])
        self.assertIn("action=fresh if resume fails or the thread itself is the fault", told["body"])
        self.assertNotIn("resume_chair.py", told["body"])

    def test_the_dead_chair_is_never_told_so_as_the_only_oc_its_death_goes_to_the_room_log(self):
        told, = self.told_of_death(["x1"])
        self.assertEqual((told["to"], told["kind"]), (["room"], "say"))
        self.assertTrue(told["body"].startswith("x1 is gone"))

    def test_incident_to_falls_to_the_desk_holders_when_no_other_oc_holds(self):
        """oc 214014: the tiers are the OC holders, else the DESK holders, else the room; the chair itself is excluded."""
        cfg = roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("claude", roles=("OC",)),
                                            "d1": roomconfig.Chair("claude", roles=("DESK",))})
        self.assertEqual((cfg.incident_to(None, "x1"), cfg.incident_to(None, "d1"), cfg.incident_to(None)),
                         (["d1"], ["x1"], ["x1"]))
        self.assertEqual((cfg.oversight_to(None), roomconfig.RoomConfig(chairs={}).oversight_to(None)),
                         (["x1", "d1"], ["room"]))                    # OC and DESK together, once each, else the room

    def test_excluded_dead_owner_does_not_route_to_another_arcs_desk(self):
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "x1": roomconfig.Chair("codex", roles=("OC",), arc=ARC),
            "other": roomconfig.Chair("claude", roles=("DESK",), arc="B_arc")}))
        self.addCleanup(roomconfig.freeze, was)
        self.run_.spawn("x1", "http://o")
        self.run_.seating.on_detach = self.run_.tell_death
        for seen in ("busy", "gone", "gone", "gone"):
            self.run_.seating.witness = lambda chair, seen=seen: seen
            self.run_.seating.merge([])
        told = [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "death_told"]
        self.assertEqual(len(told), 1)
        self.assertEqual((told[0]["to"], told[0]["arc"], told[0]["kind"]), (["room"], ARC, "say"))
        self.assertTrue(told[0]["body"].startswith("x1 is gone: session "))

    def test_with_no_oc_holder_a_death_goes_to_the_room_log_not_the_owner(self):
        told, = self.told_of_death([])
        self.assertEqual((told["to"], told["kind"]), (["room"], "say"))

    def test_a_vendor_that_outlives_the_daemon_is_never_touched(self):
        self.run_.spawn("x1", "http://o")
        self.a.resumes_at_boot = False                                    # a Claude pane survives in its own window
        before = len(self.a.spawned)
        self.assertEqual(self.new_run().resume_at_boot("http://o"), {})
        self.assertEqual(len(self.a.spawned), before)

    def test_a_first_boot_resumes_nobody(self):
        self.assertEqual(self.run_.resume_at_boot("http://o"), {})

    def test_the_codex_adapter_is_the_one_that_resumes_at_boot(self):
        self.assertTrue(codex.CodexAdapter.resumes_at_boot)
        self.assertFalse(getattr(ClaudeAdapter, "resumes_at_boot", False))


class AuthenticatingAdapter(FakeAdapter):
    """A Codex app-server's shape: its MCP client authenticates to the room DURING spawn (thread/start's handshake),
    with the credential the spawn hands it. What the room answered is kept; `fail` raises after that answer."""

    def __init__(self, ws, occ_of):
        super().__init__(ws)
        self.occ_of, self.answers = occ_of, []

    def spawn(self, req):
        try:
            self.answers.append(self.occ_of().principal(req.chair, req.token))
        except Stale as e:
            self.answers.append(e)
        return super().spawn(req)


class SpawnCandidate(unittest.TestCase):
    """cc1 room:9571, oc room:9583: a fresh Codex spawn failed with 409 stale occupant, because its generation was
    neither current nor a candidate while it authenticated. spawn() now reserves it as the candidate first."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.dir)
        self.a = AuthenticatingAdapter(self.dir, lambda: self.occ)
        self.occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, stopper=lambda fn: fn())
        self.room.occupancy = self.occ

    def refused(self):
        with self.store.lock:
            return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "stale_occupant_refused"]

    def test_a_respawn_authenticates_during_spawn_as_its_candidate(self):
        self.occ.spawn("x1", "http://127.0.0.1:1")
        self.occ.spawn("x1", "http://127.0.0.1:1")                  # generation 2: the CX seat's case
        self.assertEqual(self.a.answers[-1], Principal("x1", 2, "candidate"))
        self.assertEqual(self.refused(), [])
        self.assertEqual(self.occ.generation("x1"), 2)
        self.assertIsNone(self.occ.ref("x1", "candidate"))         # promoted: the reservation is gone
        self.assertEqual(self.occ.ref("x1").generation, 2)

    def test_a_failed_spawn_leaves_no_candidate_and_the_row_respawnable(self):
        self.occ.spawn("x1", "http://127.0.0.1:1")
        self.occ.stop("x1", 1)                                      # vacant, as the CX seat was
        self.a.fail = "thread/start failed"
        with self.assertRaises(AdapterError):
            self.occ.spawn("x1", "http://127.0.0.1:1")
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        failed_g = self.a.answers[-1].generation
        self.assertEqual(self.chairs.generations("x1") & {failed_g}, set())   # its credential never outlives it
        self.a.fail = None
        echo = self.occ.spawn("x1", "http://127.0.0.1:1")          # and the chair is respawnable at once
        self.assertEqual(self.a.answers[-1], Principal("x1", echo["generation"], "candidate"))
        self.assertEqual(self.occ.generation("x1"), echo["generation"])
        self.assertIsNone(self.occ.ref("x1", "candidate"))

    def vacant_seat(self):
        self.occ.spawn("x1", "http://127.0.0.1:1")
        self.occ.stop("x1", 1)                                      # vacant, as a recovered seat is
        self.assertEqual(self.occ.vacancy("x1"), [])

    def test_a_failed_vacant_resume_leaves_no_credential_or_flight_and_start_works(self):
        """oc#301: a recover-resume that fails left generation 1's minted credential live, so start refused the seat."""
        self.vacant_seat()
        self.a.fail = "thread/resume failed"
        with self.assertRaises(AdapterError) as err:
            self.occ.spawn("x1", "http://127.0.0.1:1", resume=True, vacant_only=True)
        self.assertIn("thread/resume failed", str(err.exception))   # the original error, no fallback
        self.assertEqual(self.chairs.generations("x1"), set())
        self.assertNotIn("x1", self.occ._flights)
        self.assertEqual(self.occ.vacancy("x1"), [])
        self.a.fail = None
        self.assertEqual(self.occ.spawn("x1", "http://127.0.0.1:1")["generation"], 2)   # start, no restart

    def test_a_failed_vacant_fresh_spawn_stays_vacant(self):
        self.vacant_seat()
        self.a.fail = "thread/start failed"
        with self.assertRaises(AdapterError):
            self.occ.spawn("x1", "http://127.0.0.1:1", vacant_only=True)
        self.assertEqual(self.chairs.generations("x1"), set())
        self.assertEqual(self.occ.vacancy("x1"), [])

    def test_a_successful_vacant_resume_keeps_its_credential(self):
        self.vacant_seat()
        self.occ.spawn("x1", "http://127.0.0.1:1", resume=True, vacant_only=True)
        self.assertEqual(self.chairs.generations("x1"), {1})

    def test_an_older_failing_flight_cannot_revoke_a_newer_flights_credential(self):
        self.vacant_seat()
        newer = []

        def superseded_then_fails(req):
            with self.occ._chair("x1"):                            # a newer flight took the chair meanwhile
                newer.append(Flight(1, "resume", self.occ.clock(), None))
                self.occ._flights["x1"] = newer[0]
            raise AdapterError("late failure")
        self.a.spawn = superseded_then_fails
        with self.assertRaises(AdapterError):
            self.occ.spawn("x1", "http://127.0.0.1:1", resume=True, vacant_only=True)
        self.assertIs(self.occ._flights.get("x1"), newer[0])
        self.assertEqual(self.chairs.generations("x1"), {1})

    def test_any_failure_clears_the_reservation_not_only_an_adapter_error(self):
        self.occ.spawn("x1", "http://127.0.0.1:1")

        def boom(req):
            raise RuntimeError("the adapter broke")
        self.a.spawn = boom
        with self.assertRaises(RuntimeError):
            self.occ.spawn("x1", "http://127.0.0.1:1")
        self.assertIsNone(self.occ.ref("x1", "candidate"))

    def test_a_resume_reserves_nothing_and_authenticates_as_current(self):
        self.occ.spawn("x1", "http://127.0.0.1:1")
        self.occ.spawn("x1", "http://127.0.0.1:1", resume=True)
        self.assertEqual(self.a.answers[-1], Principal("x1", 1, "current"))

    def test_during_a_spawn_its_generation_is_the_chair_s_candidate(self):
        """The reservation is a candidate like handoff's own (occupancy.py handoff), so the two can never both run."""
        self.occ.spawn("x1", "http://127.0.0.1:1")
        seen = {}

        def during(req):
            seen["candidate"] = self.occ.ref("x1", "candidate")
            return FakeAdapter.spawn(self.a, req)
        self.a.spawn = during
        self.occ.spawn("x1", "http://127.0.0.1:1")
        self.assertEqual((seen["candidate"].generation, seen["candidate"].role), (2, "candidate"))


def left_up_by_walking_the_log(events):
    """The reader step 2b replaced: the whole log in memory, the boots found by position, the window folded in order."""
    boots = [i for i, e in enumerate(events) if (e.get("meta") or {}).get("event") == "boot"]
    if len(boots) < 2:
        return set()
    last = {}
    for e in events[boots[-2] + 1:boots[-1]]:
        m = e.get("meta") or {}
        if m.get("event") in occupancy_mod.BOOT_LIFECYCLE and m.get("chair"):
            last[m["chair"]] = m["event"]
    return {chair for chair, ev in last.items() if ev in occupancy_mod.UP_EVENTS}


class LeftUpEquivalence(unittest.TestCase):
    """left_up on the indexed readers answers what the whole-log walk answered, over the histories that tell them apart."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.occ = types.SimpleNamespace(room=types.SimpleNamespace(log=self.log))

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def add(self, event, chair=None, kind="system"):
        self.log.append(frm="room", to=["room"], kind=kind, arc="A", body=event,
                        meta=dict({"event": event}, **({"chair": chair} if chair else {})))

    def same(self):
        got = occupancy_mod.Occupancy.left_up(self.occ)
        self.assertEqual(got, left_up_by_walking_the_log(self.log.since(0)))
        return got

    def test_no_boot_one_boot_and_a_first_boot_leave_nobody(self):
        self.assertEqual(self.same(), set())
        self.add("spawn", "c1")
        self.assertEqual(self.same(), set())
        self.add("boot")
        self.assertEqual(self.same(), set())

    def test_the_window_is_only_between_the_last_two_boots_and_the_newest_event_per_chair_decides(self):
        self.add("boot")
        self.add("spawn", "old")                                  # before the window: ignored
        self.add("boot")
        for event, chair in (("spawn", "up"), ("spawn", "down"), ("occupant_vacated", "down"), ("spawn", "flip"),
                             ("occupant_stopping", "flip"), ("occupant_stop_failed", "flip"), ("detached", None),
                             ("noise", "up"), ("spawn", "stopfail"), ("occupant_stopping", "stopfail")):
            self.add(event, chair)
        self.log.append(frm="oc", to=["jake"], kind="say", arc="A", body="unrelated", meta={"event": "spawn", "chair": "x"})
        self.add("boot")
        self.add("spawn", "after")                                # after the last boot: ignored
        self.assertEqual(self.same(), {"up", "flip", "x"})

    def test_three_boots_use_the_last_two_not_the_first(self):
        for _ in range(3):
            self.add("boot")
            self.add("spawn", "c1")
            self.same()
        self.assertEqual(self.same(), {"c1"})


if __name__ == "__main__":
    unittest.main()
