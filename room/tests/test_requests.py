"""A chair's own handoff request (oc#45 slice 1; design _scratch/plans/oc45/design.md, rulings oc room:12349, 15576,
cxc2 room:12393, 15550): the self tool, the cockpit route and the lifecycle file ONE kind of request; its document is
the caller's by the namespace rule and read once; it starts the successor at the chair's idle, reads every later step
off the log, wraps the predecessor on the successor's ack, and a restart never starts a second candidate.
A real Occupancy, log and store over a temp root with the fake adapter; no pane or process is touched.

    python -m unittest room.tests.test_requests
"""
import copy
import json
import os
import pathlib
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

from room import config, db, mcp, requests, roles, roomconfig, steward, steward_emit, steward_link
from room.adapter import AdapterError
from room.occupancy import NOT_GOING_S, Occupancy, Principal
from room.requests import Conflict, Refused, Requests
from room.seating import Seating
from room.server import make_server
from room.store import Store
from room.tests.test_occupancy import FakeAdapter

ARC = "T_arc"


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name).resolve()
        self.ws = self.dir / "repo"                           # the chair's tree (room.toml's workspace)
        self.chairs_root = self.dir / "chairs"
        self.work = self.chairs_root / "x1" / "work"          # its own work folder
        for d in (self.ws / "_scratch" / "handoff", self.work):
            d.mkdir(parents=True)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.a = FakeAdapter(self.ws)
        self.now = [1000.0]
        self.occ = self.make_occupancy()
        self.occ.spawn("x1", "http://o")                       # g1, session s1, idle
        self.reqs = self.make_requests()

    def make_occupancy(self):
        occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, clock=lambda: self.now[0],
                        stopper=lambda fn: fn(), ignition=lambda chair, cwd: f"IGNITION {chair}")
        self.room.occupancy = occ
        return occ

    def make_requests(self):
        reqs = Requests(self.room, self.occ, "http://o", path=self.dir / "requests.json", docs=self.dir / "requests",
                        chairs_root=self.chairs_root, clock=lambda: self.now[0])
        self.room.requests = reqs
        return reqs

    # ---- helpers ---------------------------------------------------------------------------------------------------
    def doc(self, where=None, name="handoff.md", text="done, open, and what not to get wrong\n"):
        p = (where or self.work) / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    def busy(self, state="busy"):
        self.a.states[id(self.occ.ref("x1").handle)] = state

    def events(self, name=None):
        with self.store.lock:
            evs = sorted(self.store.events.values(), key=lambda e: e["seq"])
        return [e for e in evs if name is None or (e.get("meta") or {}).get("event") == name]

    def call(self, who, tool, args):
        return self.room.call(who, tool, args)

    def state(self, rid):
        return self.reqs.get(rid)["state"]

    def activate(self, text="done, open, and what not to get wrong\n"):
        out = self.call(Principal("x1", 1), "handoff", {"doc": self.doc(text=text)})
        self.assertEqual(self.state(out["request"]), "activated")
        return out["request"], self.reqs.get(out["request"])["doc"]["sha256"]


class ChairTempSweep(Rig):
    """P23-269 S2b: the bridge pass starts a throttled sweep of retired chair temp roots on the stopper's thread."""

    def sweeping(self, **kw):
        patcher = mock.patch.object(requests.chair_tmp, "sweep", **kw)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def later(self):
        self.reqs._swept -= requests.SWEEP_EVERY_S + 1

    def test_one_sweep_per_window_and_the_next_window_runs_another(self):
        sweep = self.sweeping(return_value=([], []))
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(sweep.call_count, 1)
        sweep.assert_called_with(self.chairs_root)
        self.later()
        self.reqs.pass_()
        self.assertEqual(sweep.call_count, 2)

    def test_only_one_sweep_is_in_flight_and_it_never_runs_inside_the_pass(self):
        sweep = self.sweeping(return_value=([], []))
        held = []
        self.occ.stopper = held.append
        self.reqs.pass_()
        self.assertEqual((len(held), sweep.call_count), (1, 0))          # queued for the stopper's thread, not run in the pass
        self.later()
        self.reqs.pass_()
        self.assertEqual(len(held), 1)                                    # one still in flight: no second is queued
        held[0]()
        self.assertEqual(sweep.call_count, 1)
        self.later()
        self.reqs.pass_()
        self.assertEqual(len(held), 2)

    def test_a_sweep_that_raises_only_logs_and_frees_the_next_window(self):
        self.sweeping(side_effect=RuntimeError("disk gone"))
        self.reqs.pass_()                                                 # does not raise
        logged = self.events("temp_sweep")
        self.assertEqual((len(logged), logged[0]["meta"]["outcome"]), (1, "failed"))
        self.assertIn("disk gone", logged[0]["meta"]["why"])
        self.assertFalse(self.reqs._sweeping)

    def test_a_stopper_that_will_not_start_a_thread_only_logs(self):
        self.sweeping(return_value=([], []))

        def refuse(fn):
            raise RuntimeError("can't start new thread")
        self.occ.stopper = refuse
        self.reqs.pass_()
        self.assertEqual([e["meta"]["outcome"] for e in self.events("temp_sweep")], ["failed"])
        self.assertFalse(self.reqs._sweeping)

    def test_removed_roots_are_logged_and_an_unchanged_kept_set_is_not_logged_twice(self):
        gone = {"chair": "x1", "generation": 3, "bytes": 5, "files": 2}
        odd = {"path": "p", "why": "holds 1 link(s) and 0 unreadable entr(ies); not removed"}
        quiet = {"path": "q", "why": "retired, not yet quiet for 24 h"}
        sweep = self.sweeping(side_effect=[([gone], [quiet]), ([], [odd, quiet]), ([], [odd, quiet]), ([], [quiet])])
        for _ in range(4):
            self.reqs.pass_()
            self.later()
        rows = [(e["meta"]["removed_count"], e["meta"]["kept_count"]) for e in self.events("temp_sweep")]
        self.assertEqual(rows, [(1, 0), (0, 1), (0, 0)])                  # not-yet-quiet is never news; the repeat of `odd` is not logged
        self.assertEqual(sweep.call_count, 4)


class HandoffAlerts(Rig):
    def test_later_activated_and_acked_request_emits_one_superseded_closure_across_restart(self):
        self.busy()
        rid = self.reqs.file("x1", "self", self.doc())["request"]
        row = self.reqs._update(self.reqs.get(rid), oc_exchange=True)
        self.reqs._mark(row, "failed", why="original outage")
        jobs, emit = [], steward_emit.emit

        def queue(*args, **kwargs):
            return emit(*args, **kwargs, spawn=jobs.append)

        def sent(kind, fields, **kwargs):
            return steward_link.SendResult("accepted", kwargs["event_id"], "stored", None)

        with mock.patch.object(steward_emit, "_armed", True), mock.patch.object(steward, "is_steward_room", return_value=False), \
                mock.patch.object(steward_emit, "emit", side_effect=queue), mock.patch.object(steward_link, "send_event", side_effect=sent) as send:
            self.reqs.pass_()
            self.assertEqual(len(jobs), 1)
            jobs.pop(0)()
            later = "rq-x1-g2-12345678"
            for name, gen, extra in (("occupant_activated", 3, {"predecessor": 2}), ("request_acked", 2, {"kind": "handoff"})):
                db.record(self.log, self.store, frm="room", to=["x1"], kind="system", arc=ARC, body="later handoff",
                          meta={"event": name, "chair": "x1", "generation": gen, "request": later, "sha256": "b" * 64, **extra})
            self.reqs.pass_()
            self.reqs.pass_()
            self.assertEqual(len(jobs), 1)
            jobs.pop(0)()
            self.reqs = self.make_requests()
            with mock.patch.object(requests.handoff_status, "evidence") as evidence:
                self.reqs.pass_()
                self.reqs.pass_()
                evidence.assert_not_called()
            self.assertEqual(jobs, [])
            self.assertEqual([c.args[1]["status"] for c in send.call_args_list], ["failed", "superseded"])
            self.assertEqual({c.args[1]["request_ref"] for c in send.call_args_list}, {rid})
            self.assertEqual(self.reqs.get(rid)["state"], "failed")
            self.assertEqual(self.reqs.get(rid)["why"], "original outage")

    def test_no_failure_never_builds_evidence_or_folds_any_request(self):
        self.busy()
        filed = self.reqs.file("x1", "self", self.doc())
        self.reqs._update(self.reqs.get(filed["request"]), oc_exchange=True)
        with mock.patch.object(requests.handoff_status, "evidence") as evidence, \
                mock.patch.object(requests.handoff_status, "fold") as fold:
            self.reqs.pass_()
            evidence.assert_not_called()
            fold.assert_not_called()

    def test_steward_room_never_builds_evidence_or_folds_a_failed_request_but_another_room_does(self):
        self.busy()
        filed = self.reqs.file("x1", "self", self.doc())
        row = self.reqs._update(self.reqs.get(filed["request"]), oc_exchange=True)
        self.reqs._mark(row, "failed", why="outage")
        for steward_room, built in ((True, False), (False, True)):         # the second pass is the control: the same record folds
            with mock.patch.object(steward, "is_steward_room", return_value=steward_room), \
                    mock.patch.object(requests.handoff_status, "evidence", wraps=requests.handoff_status.evidence) as evidence, \
                    mock.patch.object(requests.handoff_status, "fold", wraps=requests.handoff_status.fold) as fold, \
                    mock.patch.object(steward_emit, "emit") as emit:
                self.reqs.pass_()
            self.assertEqual((evidence.called, fold.called, emit.called), (built, built, built), steward_room)

    def test_the_alert_pass_asks_for_no_final_response_but_keeps_booted(self):
        self.busy()
        filed = self.reqs.file("x1", "self", self.doc())
        row = self.reqs._update(self.reqs.get(filed["request"]), oc_exchange=True)
        self.reqs._mark(row, "failed", why="outage")
        with mock.patch.object(requests.handoff_status, "evidence", wraps=requests.handoff_status.evidence) as evidence:
            self.reqs.pass_()
        kinds = evidence.call_args.kwargs["kinds"]
        self.assertEqual(("final_response" in kinds, "booted" in kinds, "spawn" in kinds), (False, True, True))

    def test_the_alert_is_identical_with_and_without_final_response_rows_in_every_closure_case(self):
        """handoff_status.fold's `alert` never reads a final_response (only its stage does), so the alert pass can drop that kind."""
        sha = "a" * 64

        def ev(rowid, name, **meta):
            return {"id": f"room:{rowid}", "from": "room", "arc": "A", "ts": "2026-12-15T00:00:00Z", "source": {"rowid": rowid},
                    "meta": {"event": name, "chair": "x1", **meta}}
        request = {"id": "rq-1", "chair": "x1", "generation": 2, "successor": 3, "state": "failed", "arc": "A"}
        failed = ev(1, "request_failed", request="rq-1", generation=2)
        cases = {
            "open": ([failed], "none-closed"),
            "recovered": ([failed, ev(2, "spawn", action="resume", generation=3), ev(3, "booted", generation=3)], "recovered"),
            "reconciled": ([failed, ev(2, "handoff_unreconciled", request="rq-1", generation=2, successor=3, reconciled=True)], "reconciled"),
            "superseded": ([failed, ev(2, "occupant_activated", request="rq-2", generation=5, predecessor=4, sha256=sha),
                            ev(3, "request_acked", request="rq-2", kind="handoff", generation=4, sha256=sha)], "superseded"),
        }
        replies = [ev(n, "final_response", generation=3) for n in (4, 5, 6)]
        for name, (events, resolution) in cases.items():
            with self.subTest(name):
                full = requests.handoff_status.fold(request, events + replies)["alert"]
                alert_only = requests.handoff_status.fold(request, events)["alert"]
                self.assertEqual(full, alert_only)
                self.assertEqual(full["resolution"] if full["state"] == "closed" else "none-closed", resolution)

    def test_unrelated_failure_does_not_build_evidence_but_an_exact_unreconciled_window_does(self):
        self.busy()
        filed = self.reqs.file("x1", "self", self.doc())
        self.reqs._update(self.reqs.get(filed["request"]), oc_exchange=True, successor=2, state="wrapped")
        db.record(self.log, self.store, frm="room", to=["x1"], kind="system", arc="Other_arc", body="failure",
                  meta={"event": "request_failed", "chair": "x1", "request": filed["request"]})
        with mock.patch.object(requests.handoff_status, "evidence") as evidence:
            self.reqs.pass_()
            evidence.assert_not_called()
        db.record(self.log, self.store, frm="room", to=["x1"], kind="say", arc=ARC, body="unreconciled",
                  meta={"event": "handoff_unreconciled", "chair": "x1", "generation": 1, "successor": 2, "reconciled": False})
        with mock.patch.object(steward_emit, "emit") as emit:
            self.reqs.pass_()
        self.assertEqual(emit.call_args.args[4]["status"], "failed")
        self.assertEqual(emit.call_args.args[4]["request_ref"], filed["request"])

    def test_failed_oc_episode_replays_and_closes_on_recovery_without_starting_any_seat(self):
        self.busy()
        filed = self.reqs.file("x1", "self", self.doc())
        rid = filed["request"]
        row = self.reqs._update(self.reqs.get(rid), oc_exchange=True)
        self.reqs._mark(row, "failed", why="outage")
        paused = mock.Mock()
        paused.name.return_value = "paused"
        self.room.mode = paused
        jobs, emit = [], steward_emit.emit

        def queue(*args, **kwargs):
            return emit(*args, **kwargs, spawn=jobs.append)

        def record(name, **meta):
            return db.record(self.log, self.store, frm="room", to=["x1"], kind="system", arc=ARC,
                             body="evidence", meta={"event": name, "chair": "x1", "generation": 1, **meta})

        def sent(kind, fields, **kwargs):
            return steward_link.SendResult("accepted", kwargs["event_id"], "stored", None)

        with mock.patch.object(steward_emit, "_armed", True), mock.patch.object(steward, "is_steward_room", return_value=False), \
                mock.patch.object(steward_emit, "emit", side_effect=queue), mock.patch.object(steward_link, "send_event", side_effect=sent) as send, \
                mock.patch.object(self.occ, "spawn") as spawn, mock.patch.object(self.occ, "recover_dead") as recover:
            self.reqs.pass_()
            self.reqs.pass_()
            self.assertEqual(len(jobs), 1)
            jobs.pop(0)()
            self.now[0] += 60
            self.reqs.pass_()
            self.assertEqual(jobs, [])                    # elapsed time is not a closure
            record("spawn", action="resume")
            record("boot_ack_refused")
            self.reqs.pass_()
            self.assertEqual(jobs, [])
            record("booted", ack="room:40")
            self.reqs.pass_()
            self.assertEqual(len(jobs), 1)
            jobs.pop(0)()
            self.reqs = self.make_requests()              # request state is restored; accepted delivery is in the log
            with mock.patch.object(requests.handoff_status, "evidence") as evidence:
                self.reqs.pass_()                         # rebuild the accepted-closure cache without a full evidence scan
                self.reqs.pass_()                         # then skip that request in memory
                evidence.assert_not_called()
            self.assertIn(rid, self.reqs._handoff_closed)
            self.assertEqual(jobs, [])
            self.assertEqual([c.args[1]["status"] for c in send.call_args_list], ["failed", "recovered"])
            self.assertEqual({c.args[1]["request_ref"] for c in send.call_args_list}, {rid})
            self.assertNotEqual(send.call_args_list[0].kwargs["event_id"], send.call_args_list[1].kwargs["event_id"])
            self.assertEqual(self.reqs.get(rid)["state"], "failed")
            self.assertEqual(self.room.mode.name(), "paused")
            spawn.assert_not_called()
            recover.assert_not_called()


class TheCycle(Rig):
    def wire_canon(self):
        self.occ.canon = lambda chair, generation, **extras: {      # a first ignition passes identity and sop (orch#220)
            "project": "fixture", "count": 0, "sha256": "a" * 64, "path": str(self.dir / "manifest.md")}

    def ack_candidate(self):
        cand = self.occ.ref("x1", "candidate")
        return self.occ.boot_ack(Principal("x1", cand.generation, "candidate"), cand.booting["ack"])

    def test_busy_val_waits_and_busy_ledger_owner_boots_without_promoting(self):
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("ENG", "VAL"), arc=ARC)}))
        self.wire_canon()
        self.busy()
        out = self.reqs.file("x1", "cockpit", self.doc())
        self.assertEqual(out["state"], "pending")
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("ENG", "OC"), arc=ARC)}))
        self.reqs.poke("x1")
        self.assertEqual(self.state(out["request"]), "starting")
        self.assertIsNotNone(self.occ.ref("x1", "candidate"))
        self.assertTrue(self.ack_candidate()["waiting"])
        self.assertEqual(self.occ.ref("x1").generation, 1)
        self.busy("idle")
        self.occ._promote_waiting("x1")
        self.reqs.pass_()
        self.assertEqual(self.state(out["request"]), "activated")

    def test_moved_ledger_and_held_flags_keep_request_and_ack_contracts(self):
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("ENG", "REV"), arc=ARC)}))
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f not in ("ledger_handoff", "held_when_away")))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("ledger_handoff", "held_when_away")
        with mock.patch.object(roles, "ROLE_TABLE", table):
            self.wire_canon()
            self.busy()
            out = self.reqs.file("x1", "cockpit", self.doc())
            self.assertFalse(self.reqs.get(out["request"])["oc_exchange"])
            self.assertEqual(self.state(out["request"]), "starting")
            self.assertTrue(self.ack_candidate()["waiting"])
            self.busy("idle")
            self.occ._promote_waiting("x1")
            self.reqs.pass_()
            self.occ.mode = lambda: "away"
            self.assertIsNone(self.occ.close_lease("x1", "ack", on_ack=True))
            self.assertIsNotNone(self.occ.ref("x1", "prev"))
            self.assertEqual(self.occ.close_lease("x1", "wrap")["closed"], 1)

    def test_recovery_uses_stored_arc_owner_and_keeps_original_event_without_desk(self):
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "x1": roomconfig.Chair("codex", roles=("ENG",), arc="B_arc"),
            "owner_a": roomconfig.Chair("claude", roles=("OC",), arc="A_arc"),
            "desk_b": roomconfig.Chair("claude", roles=("DESK",), arc="B_arc")}))
        r = {"id": "rq-test", "chair": "x1", "arc": "A_arc", "attempt": 2, "generation": 1}
        self.reqs._tell_oc(r, "retained reason")
        [ev] = self.events("handoff_recovery")
        self.assertEqual((ev["arc"], ev["to"], ev["body"]), ("A_arc", ["owner_a"], "retained reason"))
        self.assertEqual(ev["meta"]["request"], r["id"])

    def test_a_self_request_starts_at_idle_and_the_successor_s_ack_wraps_the_predecessor(self):
        rid, sha = self.activate()
        self.assertFalse(self.reqs.get(rid)["oc_exchange"])
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "prev").generation), (2, 1))
        self.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"read it, sha256 {sha[:16]}, taking over"})
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "acked")
        self.assertIsNone(self.occ.ref("x1", "prev"))                        # the lease closed: the predecessor wrapped
        self.assertEqual(self.events("handoff_lease_closed")[-1]["meta"]["why"], "handoff done")
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "wrapped")
        states = [e["meta"]["event"] for e in self.events() if e["meta"].get("request") == rid
                  and e["meta"]["event"].startswith("request_")]
        self.assertEqual(states, ["request_filed", "request_starting", "request_activated", "request_acked",
                                  "request_wrapped"])

    def test_oc_exchange_scope_is_pinned_at_filing(self):
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("OC",), arc=ARC)}))
        self.busy()
        out = self.reqs.file("x1", "cockpit", self.doc())
        self.assertTrue(self.reqs.get(out["request"])["oc_exchange"])
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("ENG",), arc=ARC)}))
        self.assertTrue(self.reqs.get(out["request"])["oc_exchange"])

    def test_an_oc_filing_tells_the_steward_once(self):
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("OC",), arc=ARC)}))
        self.busy()
        doc = self.doc()
        with mock.patch.object(requests.steward_emit, "emit") as emit:
            out = self.reqs.file("x1", "cockpit", doc)
        emit.assert_called_once_with(self.room.log, self.room.store, ARC, "handoff", {"chair": "x1", "request_ref": out["request"]})

    def test_a_non_oc_filing_tells_the_steward_nothing(self):
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair("codex", roles=("ENG",), arc=ARC)}))
        self.busy()
        with mock.patch.object(requests.steward_emit, "emit") as emit:
            self.reqs.file("x1", "cockpit", self.doc())
        emit.assert_not_called()

    def test_legacy_unflagged_request_keeps_close_on_ack(self):
        self.busy()
        out = self.reqs.file("x1", "cockpit", self.doc())
        rows = self.reqs._all()
        rows[out["request"]].pop("oc_exchange")
        self.reqs._save(rows)
        self.busy("idle")
        self.reqs.pass_()
        r = self.reqs.get(out["request"])
        self.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": r["doc"]["sha256"][:16]})
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertEqual(self.events("handoff_exchange_prompt"), [])

    def test_the_ignition_tells_the_successor_how_to_ack(self):
        self.a.new_state = "starting"                       # the candidate is up but not idle: its ignition waits
        out = self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        sha = self.reqs.get(out["request"])["doc"]["sha256"]
        cand = self.occ.ref("x1", "candidate")
        self.assertIn("end your turn: the room types your next step once you are current", cand.pending_ignition)
        self.assertNotIn("x1.prev", cand.pending_ignition)             # oc#181: the ack step waits for the promotion
        self.assertIn(f"say to x1.prev citing sha256 {sha[:16]}", cand.after_boot)

    def test_a_busy_chair_s_request_waits_and_starts_on_its_turn_end(self):
        self.busy()
        out = self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        self.assertEqual(out["state"], "pending")
        self.reqs.pass_()
        self.assertEqual((self.state(out["request"]), len(self.a.spawned)), ("pending", 1))
        self.busy("idle")
        self.reqs.poke("x1", 1, 7, "turn text")               # activity.on_turn_end's shape
        self.assertEqual(self.state(out["request"]), "activated")

    def test_the_cockpit_and_lifecycle_file_the_same_request(self):
        self.busy()
        path = self.doc()
        one = self.reqs.file("x1", "cockpit", path)
        two = self.reqs.file("x1", "lifecycle", path)
        self.assertEqual((two["request"], two.get("joined")), (one["request"], True))
        self.assertEqual(self.reqs.get(one["request"])["joined_by"], ["lifecycle"])
        with self.assertRaises(Conflict) as cm:
            self.reqs.file("x1", "self", self.doc(name="other.md", text="a different document\n"))
        self.assertEqual(cm.exception.request, one["request"])
        self.assertEqual(len(self.events("request_conflict")), 1)
        self.assertEqual(len([r for r in self.reqs.open_for("x1")]), 1)          # the first stands, alone


class TheDocument(Rig):
    def filed(self, path):
        out = self.reqs.file("x1", "self", path)
        self.reqs.cancel("x1")
        return out

    def test_the_namespace_rule(self):
        self.busy()                                          # nothing starts: each request is filed, then cancelled
        handoff = self.ws / "_scratch" / "handoff"
        legacy = f"handoff_{self.occ.ref('x1').session_id[:8]}.md"
        for ok in (self.doc(), self.doc(handoff, "x1_state_now.md"), self.doc(handoff, "X1_Desk_handoff_1.md"),
                   self.doc(handoff, "x1_s1.md"), "_scratch/handoff/x1_s1.md",
                   self.doc(self.ws, legacy), legacy):
            with self.subTest(ok=ok):
                self.assertEqual(self.filed(ok)["state"], "pending")
        (handoff / "sub").mkdir()
        other_work = self.chairs_root / "x2" / "work"
        other_work.mkdir(parents=True)
        for bad in (self.doc(handoff, "x2_state.md"), self.doc(handoff, "x1state.md"), self.doc(handoff, "x1_a.txt"),
                    self.doc(handoff / "sub", "x1_a.md"), self.doc(self.ws, "handoff.md"),
                    self.doc(self.ws, "handoff_s9.md"), self.doc(other_work, "x1_handoff.md"), "", None):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                self.reqs.file("x1", "self", bad)
        self.assertEqual(len(self.events("request_refused")), 9)

    def test_the_scratch_namespace_is_case_normalised_on_both_sides(self):
        """cxc2 room:17406 D2, oc room:17416: the chair's prefix is normcased like the name, so a mixed-case chair id and
        a mixed-case file name meet in one namespace."""
        import types
        handoff = self.ws / "_scratch" / "handoff"
        cur = types.SimpleNamespace(session_id="s1")
        for chair, name in (("X1", "x1_notes.md"), ("x1", "X1_Notes.md"), ("Cx1", "cX1_a.md")):
            with self.subTest(chair=chair, name=name):
                path = self.doc(handoff, name)
                self.assertEqual(self.reqs._owned(chair, cur, path, "self"), path)
        with self.assertRaises(Refused):
            self.reqs._owned("X1", cur, self.doc(handoff, "x2_notes.md"), "self")

    def test_the_document_is_read_once_through_the_one_snapshot_reader(self):
        self.busy()
        for text, word in (("", "empty"), ("x" * (config.HANDOFF_DOC_CAP + 1), "over the")):
            with self.subTest(word=word), self.assertRaises(Refused) as cm:
                self.reqs.file("x1", "self", self.doc(text=text))
            self.assertIn(word, str(cm.exception))

    def test_events_carry_hashes_and_never_the_contents(self):
        rid, sha = self.activate(text="SECRET-CONTENT-7f3a what I know\n")
        self.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"ack {sha[:16]}"})
        self.reqs.pass_()
        self.reqs.pass_()
        for e in self.events():
            self.assertNotIn("SECRET-CONTENT-7f3a", json.dumps(e))
        filed = self.events("request_filed")[-1]["meta"]
        self.assertEqual((filed["sha256"], filed["size"]), (sha, len((self.work / "handoff.md").read_bytes())))

    def test_the_bytes_at_rest_are_re_verified_and_a_mismatch_fails_closed(self):
        self.busy()
        rid = self.reqs.file("x1", "self", self.doc())["request"]
        kept = self.dir / "requests" / f"{rid}.doc"
        self.assertEqual(kept.read_bytes(), (self.work / "handoff.md").read_bytes())
        kept.write_bytes(b"tampered\n")
        self.busy("idle")
        self.reqs.poke("x1")
        self.assertEqual(self.state(rid), "failed")
        self.assertEqual(len(self.a.spawned), 1)                              # nothing started

    def test_a_finished_request_s_bytes_go_after_the_retention(self):
        self.busy()
        rid = self.reqs.file("x1", "self", self.doc())["request"]
        self.reqs.cancel("x1")
        kept = self.dir / "requests" / f"{rid}.doc"
        self.reqs.pass_()
        self.assertTrue(kept.exists())
        self.now[0] += config.REQUEST_KEEP_S + 1
        self.reqs.pass_()
        self.assertFalse(kept.exists())
        self.assertEqual(self.state(rid), "cancelled")                        # the record stays

    def test_a_pass_copies_only_the_records_it_acts_on(self):
        # P52-55: records are never removed, so a pass that copies the whole table costs more for good.
        self.busy()
        self.reqs.file("x1", "self", self.doc())
        self.reqs.cancel("x1")                                                # finished, its bytes still kept
        live = self.reqs.file("x1", "self", self.doc(name="next.md", text="the next one\n"))["request"]
        copied, deepcopy = set(), copy.deepcopy

        def records(x):                     # copy's recursion bypasses the patch: read what each call is handed
            if isinstance(x, dict) and "marks" in x:
                copied.add(x["id"])
            elif isinstance(x, (dict, list)):
                for y in x.values() if isinstance(x, dict) else x:
                    records(y)

        def spy(x, *memo):
            records(x)
            return deepcopy(x, *memo)

        with mock.patch.object(copy, "deepcopy", spy):
            self.reqs.pass_()
        self.assertEqual(copied, {live})
        with mock.patch.object(self.reqs, "_try_start", lambda r: r["marks"].clear()):
            self.reqs.pass_()
        self.assertTrue(self.reqs.get(live)["marks"], "the pass hands out a detached copy, nested values too")


class TheAck(Rig):
    def setUp(self):
        super().setUp()
        self.chairs.mint("oc")             # P49-40: the release bridge is off, so mail goes only to chairs the room has

    def test_only_the_successor_citing_the_sha_to_its_predecessor_acks(self):
        rid, sha = self.activate()
        self.call(Principal("x1", 1, "prev"), "say", {"to": "x1", "body": f"my own sha {sha[:16]}"})     # the predecessor
        self.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": "hello, no sha"})                  # no citation
        self.call(Principal("x1", 2), "say", {"to": "oc", "body": f"sha {sha[:16]}"})                     # not to .prev
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "activated")
        self.assertIsNotNone(self.occ.ref("x1", "prev"))

    def test_no_ack_posts_the_one_not_going_alarm_keeps_the_lease_and_a_late_ack_still_wraps(self):
        rid, sha = self.activate()
        self.now[0] += NOT_GOING_S - 1
        self.reqs.pass_()
        self.assertEqual((self.state(rid), self.events("not_going")), ("activated", []))
        self.now[0] += 2                                          # one clock: occupancy's and the requests' alike
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "ack_timeout")
        alarms = self.events("not_going")
        self.assertEqual([(e["kind"], e["to"]) for e in alarms], [("say", ["room"])])     # this room has no OC or DESK holder (oc 214014: never the owner)
        self.assertEqual((alarms[0]["meta"]["missing"], alarms[0]["meta"]["generation"], alarms[0]["meta"]["request"]),
                         ("handoff ack", 2, rid))
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"late, sha256 {sha[:16]}"})
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "wrapped")


class Exits(Rig):
    def test_cancel_takes_only_a_pending_request(self):
        self.busy()
        rid = self.reqs.file("x1", "cockpit", self.doc())["request"]
        self.assertEqual(self.reqs.cancel("x1"), {"cancelled_request": rid})
        self.assertEqual(self.state(rid), "cancelled")
        self.assertIsNone(self.reqs.cancel("x1"))
        self.busy("idle")
        rid2, _ = self.activate()
        self.assertIsNone(self.reqs.cancel("x1"))                             # started: the request is not cancelled
        self.assertEqual(self.state(rid2), "activated")

    def test_an_occupancy_refusal_is_the_request_s_end(self):
        self.activate()                                                       # g2 current, g1 on its lease
        out = self.call(Principal("x1", 2), "handoff", {"doc": self.doc(name="next.md", text="g2's own\n")})
        self.assertEqual(out["state"], "refused")
        self.assertIn("already open", self.reqs.get(out["request"])["why"])

    def test_a_start_that_fails_keeps_the_predecessor(self):
        self.a.fail = "no binary"
        out = self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        self.assertEqual(out["state"], "failed")
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "candidate")), (1, None))

    def test_a_candidate_s_refused_ignition_keeps_the_request_starting_and_the_next_pass_sends_it(self):
        # Fable F1 under two-phase (oc#88, oc g42 room:27842): the ignition goes to the CANDIDATE, so a refused one is
        # retried by the pass, never raised out of handoff; the request stays `starting` and the predecessor current.
        deliver = self.a.deliver
        def refuse(handle, text):
            raise AdapterError("the pane refused the ignition")
        self.a.deliver = refuse
        out = self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        self.assertEqual(out["state"], "starting")
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "candidate").generation), (1, 2))
        self.assertTrue(self.occ.ref("x1", "candidate").pending_ignition)     # parked, not lost
        self.occ._advance("x1")
        self.assertEqual(len(self.events("ignition_failed")), 1)              # each distinct failure once, not per pass
        self.a.deliver = deliver
        self.occ._advance("x1")                                               # the next pass sends it
        self.reqs.pass_()
        self.assertEqual(self.state(out["request"]), "activated")             # no manifest: promoted once it is out
        self.assertEqual((self.occ.ref("x1").generation, self.occ.ref("x1", "prev").generation), (2, 1))

    def test_a_kind_not_built_is_refused_by_name(self):
        with self.assertRaises(Refused) as cm:
            self.reqs.file("x1", "self", self.doc(), kind="tcp")
        self.assertIn("not built yet", str(cm.exception))


class Restart(Rig):
    def test_a_request_caught_starting_fails_and_never_starts_a_second_candidate(self):
        self.busy()
        rid = self.reqs.file("x1", "self", self.doc())["request"]
        self.reqs._mark(self.reqs.get(rid), "starting")      # the daemon died after the intent, before the spawn
        spawned = len(self.a.spawned)
        self.make_requests().restore()
        self.assertEqual(self.state(rid), "failed")
        self.assertIn("restarted", self.reqs.get(rid)["why"])
        self.assertEqual(len(self.a.spawned), spawned)

    def test_an_activated_request_reads_the_restart_s_lease_close(self):
        rid, _ = self.activate()
        self.occ = self.make_occupancy()
        self.occ.restore()                                                    # an open lease never survives a boot
        self.reqs = self.make_requests()
        self.reqs.restore()
        self.assertEqual((self.state(rid), self.reqs.get(rid)["why"]), ("wrapped", "daemon restart"))

    def test_a_pending_request_survives_a_restart_and_starts(self):
        self.busy()
        rid = self.reqs.file("x1", "self", self.doc())["request"]
        self.reqs = self.make_requests()
        self.reqs.restore()
        self.assertEqual(self.state(rid), "pending")
        self.busy("idle")
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "activated")


class TheTool(Rig):
    def test_it_names_no_chair_and_is_outside_every_lease(self):
        schema = {t["name"]: t for t in self.room.tools_list()}["handoff"]["inputSchema"]
        self.assertEqual((sorted(schema["properties"]), schema["required"]), (["doc", "next"], []))   # oc#96: doc or next
        self.activate()
        for who in (Principal("x1", 1, "prev"), Principal("x1", 3, "candidate")):
            with self.subTest(who=who), self.assertRaises(mcp.ToolError) as cm:
                self.call(who, "handoff", {"doc": self.doc()})
            self.assertIn("denies handoff" if who.role == "prev" else "may not handoff", str(cm.exception))

    def test_a_generation_that_does_not_hold_the_chair_is_refused(self):
        with self.assertRaises(mcp.ToolError) as cm:
            self.call(Principal("x1", 7), "handoff", {"doc": self.doc()})
        self.assertIn("does not hold", str(cm.exception))


class TheRoute(Rig):
    """POST /api/chair/handoff is a thin caller: -> {request, state}; a conflict is 409 naming the request that stands."""

    def setUp(self):
        super().setUp()
        self.srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs,
                               seating=self.seating, adapters={"x1": self.a}, occupancy=self.occ)
        self.srv.requests = self.reqs
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, path, body, origin=None):
        headers = {"Content-Type": "application/json", "X-Room-Token": "browser-token"}
        if origin is not None:
            headers["Origin"] = origin
        req = urllib.request.Request(self.url + path, method="POST", data=json.dumps(body).encode(),
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_file_conflict_and_cancel(self):
        self.busy()
        st, out = self.post("/api/chair/handoff", {"chair": "x1", "doc": self.doc()})
        self.assertEqual((st, out["state"], self.reqs.get(out["request"])["source"]), (200, "pending", "cockpit"))
        st, bad = self.post("/api/chair/handoff", {"chair": "x1", "doc": self.doc(name="b.md", text="other\n")})
        self.assertEqual((st, bad["request"]), (409, out["request"]))
        st, gone = self.post("/api/chair/handoff/cancel", {"chair": "x1"})
        self.assertEqual((st, gone), (200, {"cancelled_request": out["request"]}))
        st, err = self.post("/api/chair/handoff", {"chair": "x1", "doc": self.doc(), "extra": 1})
        self.assertEqual(st, 400)                                             # an unhandled key is refused by name

    def test_hold_route_is_the_owner_only_strict_origin_and_oc_only(self):
        path = "/api/chair/handoff/hold"
        payload = {"chair": "x1", "until_turn": 70}
        old = roomconfig.freeze(roomconfig.parse('[chairs.x1]\nvendor = "claude"\nroles = ["ENG"]\n'))
        self.addCleanup(roomconfig.freeze, old)
        status, _ = self.post(path, payload, self.srv.origin)
        self.assertEqual(status, 409)
        roomconfig.freeze(roomconfig.parse('[chairs.x1]\nvendor = "claude"\nroles = ["OC"]\n'))
        cur = self.occ.ref("x1")
        self.reqs.status_of = lambda chair: {"generation": cur.generation, "session": cur.session_id,
                                             "turn": 50, "pct": 52, "compactions": 0, "context_age": 0,
                                             "turn_fresh": True, "now": self.now[0]}
        status, _ = self.post(path, payload)                                    # strict Origin
        self.assertEqual(status, 403)
        status, out = self.post(path, payload, self.srv.origin)
        self.assertEqual((status, out["hold"]["until_turn"], out["hold"]["by"]), (200, 70, "jake"))
        status, cleared = self.post(path, {"chair": "x1", "clear": True}, self.srv.origin)
        self.assertEqual((status, cleared["cleared"]), (200, True))
        roomconfig.freeze(roomconfig.parse('[chairs.x1]\nvendor = "codex"\nroles = ["OC"]\n'))     # a Codex OC holds too
        status, out = self.post(path, payload, self.srv.origin)
        self.assertEqual((status, out["hold"]["until_turn"]), (200, 70))
        roomconfig.freeze(roomconfig.parse('[chairs.x1]\nvendor = "codex"\nroles = ["ENG"]\n'))    # a non-OC never does
        status, _ = self.post(path, payload, self.srv.origin)
        self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
