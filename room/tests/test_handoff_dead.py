"""oc#286: a handoff whose predecessor died still promotes, and a cancel is terminal.

    python -m unittest room.tests.test_handoff_dead

A dead predecessor is one whose adapter proves it EXITED (not one whose state reads "gone"); a cancelled request can
neither reserve nor activate a candidate; a cancel's stop is always logged, proven or not.
"""
import threading
import time
import types
import unittest
from unittest import mock

from room import adapter
from room.adapter import AdapterError
from room.occupancy import Principal, Refused
from room.tests.test_occupancy import FakeAdapter
from room.tests.test_requests import Rig


class Dead(Rig):
    def setUp(self):
        super().setUp()
        real = self.a.state
        self.a.state = lambda h: "gone" if h is not None and getattr(h, "gone", False) else real(h)
        self.a.exited = lambda h: bool(getattr(h, "proc_exited", False))

    def waiting(self):
        """An OC-style candidate that acked while its predecessor was busy."""
        self.busy()
        self.a.new_state = "starting"                  # up but not idle: with no canon wired an idle one would promote at once
        self.occ.handoff("x1", "http://o", {"path": self.doc(), "sha256": "ab" * 32, "bytes": 5}, busy_ok=True)
        cand = self.occ.ref("x1", "candidate")
        cand.promote_ready = True
        return cand

    def test_a_gone_predecessor_that_has_not_exited_keeps_the_candidate_waiting(self):
        cand = self.waiting()
        self.occ.ref("x1").handle.gone = True
        self.assertFalse(self.occ._promote_waiting("x1"))
        self.assertIs(self.occ.ref("x1", "candidate"), cand)

    def test_a_predecessor_that_exited_is_promoted_over(self):
        self.waiting()
        old = self.occ.ref("x1").handle
        old.gone, old.proc_exited = True, True
        self.assertTrue(self.occ._promote_waiting("x1"))
        self.assertEqual(self.occ.ref("x1").generation, 2)

    def test_a_busy_live_predecessor_still_waits(self):
        self.waiting()
        self.assertFalse(self.occ._promote_waiting("x1"))

    def test_an_outstanding_approval_beats_a_proven_exit(self):
        self.waiting()
        old = self.occ.ref("x1").handle
        old.gone, old.proc_exited = True, True
        self.occ.approvals = types.SimpleNamespace(outstanding=lambda chair: 1, oc_past_hard=lambda chair: False)
        self.assertFalse(self.occ._promote_waiting("x1"))

    def test_a_pane_handle_with_no_recorded_identity_proves_no_exit(self):
        pane = next(cls for cls in vars(adapter).values() if isinstance(cls, type) and "exited" in vars(cls)
                    and "retire" in vars(cls))
        self.assertFalse(pane.exited(None, {}))
        self.assertFalse(pane.exited(None, {"shim": {"pid": 1}, "child": {}}))
        with mock.patch.object(adapter.shim, "alive", return_value=False):
            self.assertTrue(pane.exited(None, {"shim": {"pid": 1, "created": 2}, "child": {"pid": 3, "created": 4}}))


class Cancel(Rig):
    def pending(self):
        self.busy()
        rid = self.reqs.file("x1", "cockpit", self.doc())["request"]
        self.assertEqual(self.state(rid), "pending")
        return rid

    def test_a_cancel_in_the_gap_before_the_candidate_is_reserved_spawns_nothing(self):
        rid = self.pending()
        self.busy("idle")
        real = self.occ.handoff

        def cancel_then_handoff(*args, **kwargs):
            self.assertEqual(self.reqs.cancel("x1"), {"cancelled_request": rid})      # starting is marked, no candidate yet
            return real(*args, **kwargs)
        self.occ.handoff = cancel_then_handoff
        self.reqs._try_start(self.reqs.get(rid))
        self.assertEqual(self.state(rid), "cancelled")
        self.assertEqual(len(self.a.spawned), 1)                                      # only the original generation
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        self.assertEqual(self.events("request_refused"), [])

    def test_a_terminal_request_is_never_moved_by_a_stale_writer(self):
        rid = self.pending()
        self.reqs.cancel("x1")
        stale = self.reqs.get(rid)
        for state in ("refused", "failed", "pending", "starting", "activated"):
            with self.subTest(state=state):
                self.assertEqual(self.reqs._mark(stale, state)["state"], "cancelled")
        self.assertEqual(self.state(rid), "cancelled")
        self.assertEqual([e["meta"]["event"] for e in self.events() if e["meta"].get("request") == rid
                          and e["meta"]["event"].startswith("request_")], ["request_filed", "request_cancelled"])

    def test_a_request_the_activation_won_is_left_intact(self):
        rid, _ = self.activate()
        self.assertIsNone(self.reqs.cancel("x1"))
        self.assertEqual((self.state(rid), self.occ.ref("x1").generation), ("activated", 2))

    def test_a_cancel_first_removes_the_candidate_and_logs_the_stop_proof(self):
        self.a.new_state = "starting"
        out = self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        self.assertIsNotNone(self.occ.ref("x1", "candidate"))
        self.assertEqual(self.reqs.cancel("x1"), {"cancelled_request": out["request"]})
        self.assertEqual(self.state(out["request"]), "cancelled")
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        stopped = self.events("occupant_stopped")[-1]["meta"]
        self.assertEqual((stopped["generation"], stopped["why"], stopped["stop"]["proven"]), (2, "cancel", True))
        self.assertEqual(self.occ.ref("x1").generation, 1)

    def test_an_unproven_stop_is_logged_as_unproven_with_its_reason(self):
        self.a.new_state = "starting"
        self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        with mock.patch.object(self.a, "stop", side_effect=AdapterError("wedged")):
            self.reqs.cancel("x1")
        stop = self.events("occupant_stopped")[-1]["meta"]["stop"]
        self.assertFalse(stop["proven"])
        self.assertIn("wedged", str(stop))

    def test_a_cancel_of_a_candidate_less_starting_request_ends_it(self):
        rid = self.pending()
        self.reqs._mark(self.reqs.get(rid), "starting")
        self.assertEqual(self.reqs.cancel("x1"), {"cancelled_request": rid})
        self.assertEqual(self.state(rid), "cancelled")

    def target_candidate(self, started=True):
        """A cross-vendor candidate: its own built adapter, dropped by the room when the candidate ends (oc#264)."""
        built, dropped = FakeAdapter(self.ws), []
        built.new_state = "starting"                   # the candidate spawns on `built`; not idle, so it is not promoted
        self.occ.build_adapter = lambda chair, target: built
        self.occ.drop_adapter = lambda chair, adapter: dropped.append(adapter)
        self.a.new_state = "starting"
        return built, dropped

    def test_a_cancelled_cross_vendor_candidate_drops_its_built_adapter(self):
        built, dropped = self.target_candidate()
        self.occ.handoff("x1", "http://o", {"path": self.doc(), "sha256": "ef" * 32, "bytes": 5}, target={"vendor": "other"})
        self.occ.cancel("x1")
        self.assertEqual(dropped, [built])

    def test_a_cross_vendor_candidate_cancelled_during_its_spawn_drops_its_built_adapter(self):
        built, dropped = self.target_candidate()
        built.gate = threading.Event()
        t = threading.Thread(target=lambda: self.assertRaises(Refused, self.occ.handoff, "x1", "http://o",
                                                              {"path": self.doc(), "sha256": "ef" * 32, "bytes": 5},
                                                              target={"vendor": "other"}))
        t.start()
        deadline = time.time() + 5
        while self.occ.ref("x1", "candidate") is None and time.time() < deadline:
            time.sleep(0.01)
        self.occ.cancel("x1")
        built.gate.set()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(dropped, [built])

    def test_a_cancel_during_the_spawn_logs_the_late_stop_and_activates_nothing(self):
        self.a.gate = threading.Event()
        caught = []

        def start():
            try:
                self.occ.handoff("x1", "http://o", {"path": self.doc(), "sha256": "cd" * 32, "bytes": 5})
            except Refused as e:
                caught.append(str(e))
        t = threading.Thread(target=start)
        t.start()
        deadline = time.time() + 5
        while self.occ.ref("x1", "candidate") is None and time.time() < deadline:
            time.sleep(0.01)
        self.occ.cancel("x1")                                   # the candidate is reserved, its spawn is held on the gate
        self.a.gate.set()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(caught), 1)
        self.assertIn("cancelled while it started", caught[0])
        stops = [e["meta"] for e in self.events("occupant_stopped") if e["meta"].get("why") == "cancelled while it started"]
        self.assertEqual([s["stop"]["proven"] for s in stops], [True])
        self.assertEqual(self.occ.ref("x1").generation, 1)


if __name__ == "__main__":
    unittest.main()
