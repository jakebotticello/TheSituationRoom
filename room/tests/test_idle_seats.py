"""Idle-seat policy on real room stores and Occupancy transitions, with deterministic time and vendor/job doubles."""
import dataclasses
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from room import batches, bridge, db, desk, idle_seats, mcp, roomconfig
from room.adapter import AdapterError
from room.occupancy import Occupancy, Refused
from room.seating import Seating
from room.store import Store
from room.tests.test_occupancy import FakeAdapter


class Jobs:
    def __init__(self):
        self.running, self.calls = {}, []

    def report(self):
        return {"running": [{"chair": c} for c in self.running]}

    def start(self, chair, verb, work):
        if chair in self.running:
            return "held", True
        self.calls.append((chair, verb))
        self.running[chair] = work
        return "job", False

    def run(self, chair="eng"):
        work = self.running.pop(chair)
        return work()


class IdleSeats(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.store, self.log = Store(), db.Log(self.root / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.root / "tokens.json")
        self.room = mcp.Room(self.store, self.log, "T_arc", chairs=self.chairs)
        self.seating = Seating(self.root / "seating.json", chairs=("eng",), arc="T_arc")
        self.a = FakeAdapter(self.root)
        self.a.vendor = "codex"
        self.a.handle_of = lambda row: self.a.spawned[-1]
        self.now, self.activity = 1000., None
        clock = patch.object(db, "utc_now", lambda: (datetime(2026, 1, 1, tzinfo=timezone.utc)
                                                    + timedelta(seconds=self.now)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        clock.start()
        self.addCleanup(clock.stop)
        self.approvals = Mock()
        self.approvals.outstanding.return_value = 0
        self.o = Occupancy(self.seating, {"eng": self.a}, self.chairs, self.room, self.approvals,
                           clock=lambda: self.now, stopper=lambda fn: fn())
        self.o.archive_codex = Mock()
        self.room.occupancy = self.o
        self.seating.adapters = self.o.adapters
        self.seating.roles_of = lambda c: roomconfig.current().roles_of(c)
        self.cfg = roomconfig.RoomConfig(chairs={"eng": roomconfig.Chair("codex", roles=("ENG",), arc="T_arc")},
                                         idle_stop_minutes=1)
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(self.cfg)
        self.jobs = Jobs()
        self.owners, self.runs, self.handoffs = {}, [], []
        self.ready = True
        self.o.spawn("eng", "http://room")
        self.watch = self.new_watch()

    def new_watch(self):
        return idle_seats.Watch(self.o, self.jobs, "http://room", activity_at=lambda c: self.activity,
                                worktrees_of=lambda: self.owners, runs_of=lambda: self.runs,
                                handoffs_of=lambda c: self.handoffs, ready=lambda: self.ready,
                                asks_of=lambda: desk._asks_to_jake(self.store.bucket(("desk",))), now=lambda: self.now)

    def tick(self, seconds=0):
        self.now += seconds
        self.watch.pass_()

    def mail(self, to="eng", kind="order", body="work", frm="peer", **kw):
        return db.record(self.log, self.store, frm=frm, to=[to], kind=kind, arc="T_arc", body=body, **kw)

    def suspend(self):
        self.o.suspend_idle("eng", 1, lambda: None)
        self.assertTrue(self.o.idle_vacancy("eng"))

    def test_only_the_full_witnessed_interval_stops_and_keeps_the_session(self):
        self.tick()
        self.tick(30)
        self.assertIsNotNone(self.o.ref("eng"))
        self.tick(30)
        self.assertTrue(self.o.idle_vacancy("eng"))
        self.assertFalse(self.a.spawned[0].alive)
        self.assertEqual(self.chairs.generations("eng"), set())
        self.assertEqual(self.o.stop_epoch("eng"), 0)
        self.o.archive_codex.assert_not_called()

    def test_decision_snapshot_names_first_blocker_and_never_rechecks_on_read(self):
        self.owners, self.runs = {"wt": "eng"}, [{"chair": "eng"}]
        self.approvals.outstanding.return_value = 1
        self.tick()
        first = self.watch.snapshot()
        self.assertTrue(first["available"])
        self.assertEqual(first["idle_stop_minutes"], 1)
        self.assertEqual(first["rows"][0]["reason"], "worktree")
        self.assertFalse(first["rows"][0]["eligible"])
        with patch.object(self.watch, "_eligible", side_effect=AssertionError("second evaluation")), \
                patch.object(self.watch, "_shared", side_effect=AssertionError("second shared read")):
            first["rows"][0]["reason"] = "changed by reader"
            self.assertEqual(self.watch.snapshot()["rows"][0]["reason"], "worktree")
        self.owners = {}
        self.tick(30)
        self.assertEqual(self.watch.snapshot()["rows"][0]["reason"], "test_run")
        self.runs = []
        self.tick(30)
        self.assertEqual(self.watch.snapshot()["rows"][0]["reason"], "approval")

    def test_decision_timer_is_the_continuous_eligibility_clock_and_names_stamp_resets(self):
        self.tick()
        self.tick(30)
        row = self.watch.snapshot()["rows"][0]
        self.assertEqual((row["idle_s"], row["remaining_s"], row["reset"]), (30, 30, []))
        self.activity = 1
        self.tick(30)
        row = self.watch.snapshot()["rows"][0]
        self.assertEqual((row["idle_s"], row["remaining_s"]), (0, 60))
        self.assertEqual(row["reset"], ["transcript_activity"])
        self.o.heard("eng")
        self.tick(30)
        row = self.watch.snapshot()["rows"][0]
        self.assertEqual(row["idle_s"], 0)
        self.assertIn("occupancy_activity", row["reset"])
        self.assertIsNotNone(self.o.ref("eng"))

    def test_decision_unavailable_survives_skips_and_cleared_store_error_until_a_full_scan(self):
        self.tick()
        self.ready = False
        self.tick()
        self.assertEqual(self.watch.snapshot()["reason"], "not_ready")
        self.ready = True
        self.tick()
        self.assertFalse(self.watch.snapshot()["available"], "a skipped scan cannot restore availability")
        self.tick(30)
        self.assertTrue(self.watch.snapshot()["available"])
        self.watch.worktrees_of = Mock(side_effect=ValueError("unreadable"))
        with self.assertRaisesRegex(ValueError, "unreadable"):
            self.tick(30)
        self.store.set_error("idle_seats", None)
        self.watch.worktrees_of = lambda: {}
        self.tick()
        failed = self.watch.snapshot()
        self.assertFalse(failed["available"])
        self.assertEqual((failed["reason"], failed["error"], failed["rows"]), ("scan_error", "ValueError", []))
        self.tick(30)
        self.assertTrue(self.watch.snapshot()["available"])

    def test_a_later_chair_error_never_publishes_a_partial_scan(self):
        self.tick()
        cfg = dataclasses.replace(self.cfg, chairs={**self.cfg.chairs, "z": self.cfg.chairs["eng"]})
        roomconfig.freeze(cfg)
        consider = self.watch._consider_stop

        def fail_late(chair, *args):
            if chair == "z":
                raise RuntimeError("late scan failure")
            return consider(chair, *args)

        with patch.object(self.watch, "_consider_stop", side_effect=fail_late):
            with self.assertRaisesRegex(RuntimeError, "late scan failure"):
                self.tick(30)
        self.assertFalse(self.watch.snapshot()["available"])
        self.assertEqual(self.watch.snapshot()["rows"], [])

    def test_stop_claim_acceptance_is_not_a_proven_asynchronous_stop(self):
        pending = []
        self.o.stopper = pending.append
        self.tick()
        self.tick(60)
        row = self.watch.snapshot()["rows"][0]
        self.assertTrue(row["stop_attempted"])
        self.assertEqual(row["stop_claim"], "accepted")
        self.assertIsNone(row["stop_proven"])
        self.assertEqual(len(pending), 1)
        self.assertTrue(self.a.spawned[0].alive, "the asynchronous finish has not run")

    def test_a_refused_stop_claim_is_reported_without_claiming_a_stop(self):
        self.tick()
        with patch.object(self.o, "suspend_idle", side_effect=Refused("changed")):
            self.tick(60)
        row = self.watch.snapshot()["rows"][0]
        self.assertEqual((row["stop_attempted"], row["stop_claim"], row["stop_proven"]), (True, "refused", None))
        self.assertTrue(self.a.spawned[0].alive)

    def test_life_and_unknown_state_restart_the_idle_grace(self):
        self.tick()
        self.now += 30
        self.o.heard("eng")
        self.tick()
        self.tick(30)
        self.assertIsNotNone(self.o.ref("eng"))
        self.a.states[id(self.o.ref("eng").handle)] = "unreadable"
        self.tick(30)
        self.a.states[id(self.o.ref("eng").handle)] = "idle"
        self.tick(30)
        self.tick(30)
        self.assertIsNotNone(self.o.ref("eng"))
        self.tick(30)
        self.assertTrue(self.o.idle_vacancy("eng"))

    def test_transcript_work_resets_time_and_a_new_watch_starts_fresh(self):
        self.tick()
        self.activity = 1
        self.tick(30)
        self.tick(30)
        self.watch = self.new_watch()
        self.tick()
        self.tick(30)
        self.assertIsNotNone(self.o.ref("eng"))
        self.tick(30)
        self.assertTrue(self.o.idle_vacancy("eng"))

    def test_protected_roles_and_each_structured_hold_block_the_positive_control(self):
        ref = self.o.ref("eng")
        for held in (("OC",), ("STEW",), ("ENG", "DESK")):
            cfg = dataclasses.replace(self.cfg, chairs={"eng": dataclasses.replace(self.cfg.chairs["eng"], roles=held)})
            roomconfig.freeze(cfg)
            self.assertIsNone(self.watch._eligible("eng", cfg, self.watch._shared(cfg)))
        roomconfig.freeze(self.cfg)
        for kind in ("worktree", "test", "handoff", "approval", "job", "candidate", "boot", "wake"):
            with self.subTest(kind=kind):
                self.owners = {"wt": "eng"} if kind == "worktree" else {}
                self.runs = [{"chair": "eng"}] if kind == "test" else []
                self.handoffs = ["request"] if kind == "handoff" else []
                self.approvals.outstanding.return_value = int(kind == "approval")
                self.jobs.running = {"eng": lambda: None} if kind == "job" else {}
                self.o._set("eng", "candidate", ref if kind == "candidate" else None)
                ref.booting = {} if kind == "boot" else None
                ref.wake_check = {} if kind == "wake" else None
                self.assertIsNone(self.watch._eligible("eng", self.cfg, self.watch._shared(self.cfg)))
        ref.booting = ref.wake_check = None
        self.jobs.running = {}
        self.approvals.outstanding.return_value = 0
        self.assertIsNotNone(self.watch._eligible("eng", self.cfg, self.watch._shared(self.cfg)))

    def test_a_mixed_role_val_stays_live_for_test_asks(self):
        cfg = dataclasses.replace(self.cfg, chairs={
            "eng": dataclasses.replace(self.cfg.chairs["eng"], roles=("ENG", "VAL"))})
        roomconfig.freeze(cfg)
        self.tick()
        self.tick(60)
        self.assertIsNotNone(self.o.ref("eng"))
        roomconfig.freeze(self.cfg)
        self.tick(30)
        self.tick(60)
        self.assertTrue(self.o.idle_vacancy("eng"))

    def test_the_roster_offers_resume_only_for_a_resumable_idle_vacancy(self):
        original = self.o.ref("eng").session_id
        self.suspend()
        row = self.seating.merge([])[0]
        self.assertEqual((row["state"], row["generation"], row["can"]), ("vacant", 1, ["resume", "spawn"]))
        self.assertIs(row["idle_suspended"]["resume"], True)
        self.seating.update("eng", fresh_required=True)
        changed = self.seating.merge([])[0]
        self.assertEqual(changed["can"], ["spawn"])
        self.assertIsNone(changed["idle_suspended"])
        self.seating.update("eng", fresh_required=False)
        self.o.stop("eng", 1)
        stopped = self.seating.merge([])[0]
        self.assertEqual(stopped["can"], ["spawn"])
        self.assertIsNone(stopped["idle_suspended"])
        self.assertEqual(self.seating.last("eng")["session_id"], original)

    def test_unreadable_shared_state_keeps_the_process_and_clears_its_grace(self):
        self.tick()
        self.watch.worktrees_of = Mock(side_effect=ValueError("unreadable"))
        with self.assertRaisesRegex(ValueError, "unreadable"):
            self.tick(60)
        self.assertIsNotNone(self.o.ref("eng"))
        self.assertEqual(self.watch._idle, {})

    def test_a_peer_room_fyi_remains_unread_without_pinning_the_idle_process(self):
        mail = self.mail(to="room", kind="say", body="FYI for the room")
        self.tick()
        self.tick(60)
        self.assertTrue(self.o.idle_vacancy("eng"))
        self.assertEqual(self.jobs.calls, [])
        self.assertIn(mail["id"], {e["id"] for e in bridge.unread(
            self.store, "eng", bridge.mail_floor(self.store, "eng", self.seating.last("eng")), 1)})
        self.tick()
        self.assertEqual(self.jobs.calls, [])

    def test_an_open_jake_ask_blocks_the_stop_until_its_answer_is_consumed(self):
        ask = self.mail(to="jake", frm="eng", kind="ask", body="- D1: decide")
        self.tick()
        self.assertEqual(self.watch.snapshot()["rows"][0]["reason"], "open_ask")
        self.tick(60)
        self.assertIsNotNone(self.o.ref("eng"))
        answer = self.mail(frm="jake", kind="answer", refs=[ask["id"]], meta={"tag": "D1"})
        bridge.deliver(self.store, self.log, "eng", "T_arc", [answer["id"]], "inbox", generation=1)
        self.tick(30)
        self.tick(60)
        self.assertTrue(self.o.idle_vacancy("eng"))

    def test_a_lead_busy_mark_blocks_the_stop_then_clearing_it_starts_a_full_grace(self):
        cfg = dataclasses.replace(self.cfg, chairs={
            "eng": dataclasses.replace(self.cfg.chairs["eng"], team="alpha"),
            "lead": roomconfig.Chair("codex", roles=("LEAD",), team="alpha", arc="T_arc")})
        roomconfig.freeze(cfg)
        mark = {"generation": 1, "busy": True, "by": "lead", "team": "alpha"}
        self.seating.update("eng", idle_busy=mark)
        self.tick()
        self.tick(60)
        self.assertIsNotNone(self.o.ref("eng"))
        self.seating.update("eng", idle_busy={**mark, "busy": False})
        self.tick(30)
        self.tick(30)
        self.assertIsNotNone(self.o.ref("eng"))
        self.tick(30)
        self.assertTrue(self.o.idle_vacancy("eng"))

    def test_an_unresolved_delivery_claim_blocks_even_after_the_mail_was_read(self):
        mail = self.mail()
        claim = batches.claim(self.store, self.log, "eng", "T_arc", self.o.since_of("eng", self.store),
                              1, self.o.ref("eng").session_id, batches.LEGACY, 0)
        self.assertIsNotNone(claim)
        bridge.deliver(self.store, self.log, "eng", "T_arc", [mail["id"]], "inbox", generation=1)
        self.assertEqual(bridge.unread(self.store, "eng", self.o.since_of("eng", self.store), 1), [])
        self.tick()
        self.assertEqual(self.watch.snapshot()["rows"][0]["reason"], "delivery_batch")
        self.tick(60)
        self.assertIsNotNone(self.o.ref("eng"))
        self.assertTrue(batches.release(self.store, self.log, "eng", "T_arc", claim["batch_id"], "oc", "room:0"))
        self.tick(30)
        self.tick(60)
        self.assertTrue(self.o.idle_vacancy("eng"))

    def test_an_authored_partial_jake_ask_blocks_until_every_tag_closes(self):
        for to in ("jake",):
            ask = self.mail(to=to, frm="eng", kind="ask", body="- D1: first\n- D2: second")
            self.assertIn("eng", self.watch._open_asks(self.cfg))
            self.mail(frm=to, kind="answer", refs=[ask["id"]], meta={"tag": "D1"})
            self.assertIn("eng", self.watch._open_asks(self.cfg))
            self.mail(frm=to, kind="answer", refs=[ask["id"]], meta={"tag": "D2"})
            self.assertNotIn("eng", self.watch._open_asks(self.cfg))

    def test_a_peer_ask_does_not_pin_but_its_answer_resumes_the_seat(self):
        ask = self.mail(to="peer", frm="eng", kind="ask", body="- D1: ready?")
        self.assertNotIn("eng", self.watch._open_asks(self.cfg))
        self.suspend()
        answer = self.mail(frm="peer", kind="answer", refs=[ask["id"]])
        self.tick()
        self.assertEqual(len(self.jobs.calls), 1)
        self.assertIn(answer["id"], self.watch._mail("eng", self.seating.last("eng")))

    def test_busy_mark_is_generation_and_team_scoped_and_clears_on_fresh_spawn(self):
        lead = roomconfig.Chair("codex", roles=("LEAD",), team="alpha", arc="T_arc")
        cfg = dataclasses.replace(self.cfg, chairs={"eng": dataclasses.replace(self.cfg.chairs["eng"], team="alpha"), "lead": lead})
        roomconfig.freeze(cfg)
        mark = {"generation": 1, "busy": True, "by": "lead", "team": "alpha"}
        self.seating.update("eng", idle_busy=mark)
        self.assertTrue(idle_seats.busy_mark(cfg, "eng", self.seating.last("eng")))
        moved = dataclasses.replace(cfg, chairs={**cfg.chairs, "lead": dataclasses.replace(lead, team="beta")})
        self.assertFalse(idle_seats.busy_mark(moved, "eng", self.seating.last("eng")))
        self.suspend()
        self.o.spawn("eng", "http://room", resume=True, vacant_only=True)
        self.assertEqual(self.seating.last("eng")["idle_busy"], mark)
        self.o.spawn("eng", "http://room")
        self.assertNotIn("idle_busy", self.seating.last("eng"))

    def test_mail_resumes_one_job_on_same_session_and_is_still_owed_after_six_hours(self):
        original = self.o.ref("eng").session_id
        self.suspend()
        self.now += 7 * 3600
        mail = self.mail()
        self.tick()
        self.tick()
        self.assertEqual(len(self.jobs.calls), 1)
        self.jobs.run()
        self.assertEqual((self.o.generation("eng"), self.o.ref("eng").session_id), (1, original))
        owed = bridge.unread(self.store, "eng", self.o.since_of("eng", self.store), 1)
        self.assertIn(mail["id"], {e["id"] for e in owed})

    def test_manual_stop_cancels_a_suspension_and_mail_never_reverses_it(self):
        self.suspend()
        self.assertTrue(self.o.stop("eng", 1)["already_stopped"])
        self.mail()
        self.tick()
        self.assertEqual(self.jobs.calls, [])
        self.assertFalse(self.seating.last("eng")["vacated"]["resume"])

    def test_stop_during_proof_persists_the_cancel_across_restart(self):
        pending = []
        self.o.stopper = pending.append
        self.o.suspend_idle("eng", 1, lambda: None)
        with self.assertRaises(Refused):
            self.o.stop("eng", 1)
        self.assertFalse(self.seating.last("eng")["stopping"]["resume"])
        restored = Occupancy(self.seating, {"eng": self.a}, self.chairs, self.room, stopper=lambda f: f())
        restored.restore()
        self.assertFalse(restored.idle_vacancy("eng"))
        self.assertFalse(self.seating.last("eng")["vacated"]["resume"])

    def test_restart_finishes_an_idle_stop_and_preserves_its_resume_intent(self):
        self.o.stopper = lambda f: None
        self.o.suspend_idle("eng", 1, lambda: None)
        restored = Occupancy(self.seating, {"eng": self.a}, self.chairs, self.room, stopper=lambda f: f())
        restored.archive_codex = Mock()
        restored.restore()
        self.assertTrue(restored.idle_vacancy("eng"))
        restored.archive_codex.assert_not_called()

    def test_a_failed_stop_restores_the_credential_and_never_owns_a_vacancy(self):
        self.a.stop = Mock(side_effect=AdapterError("still up"))
        self.o.suspend_idle("eng", 1, lambda: None)
        self.assertIsNotNone(self.o.ref("eng"))
        self.assertEqual(self.chairs.generations("eng"), {1})
        self.assertFalse(self.o.idle_vacancy("eng"))

    def test_failed_resume_is_not_retried_for_the_same_mail_and_never_starts_fresh(self):
        self.suspend()
        self.mail()
        self.tick()
        self.a.fail = "cannot resume"
        with self.assertRaises(AdapterError):
            self.jobs.run()
        self.tick(60)
        self.assertEqual(len(self.jobs.calls), 1)
        self.assertTrue(self.o.idle_vacancy("eng"))
        self.mail(body="another order")
        self.tick()
        self.assertEqual(len(self.jobs.calls), 2)

    def test_a_bridge_pass_during_failed_launch_keeps_the_original_retry_trigger(self):
        self.suspend()
        self.mail()
        self.tick()

        def launch(req):
            self.assertTrue(self.o.launching("eng"))
            self.tick(30)
            raise AdapterError("cannot resume")

        self.a.spawn = Mock(side_effect=launch)
        with self.assertRaisesRegex(AdapterError, "cannot resume"):
            self.jobs.run()
        self.tick(30)
        self.assertTrue(self.o.idle_vacancy("eng"))
        self.assertEqual(len(self.jobs.calls), 1)
        self.mail(body="retry on a new order")
        self.tick()
        self.assertEqual(len(self.jobs.calls), 2)

    def test_manual_stop_cancels_a_queued_resume_before_it_launches(self):
        self.suspend()
        self.mail()
        self.tick()
        self.o.stop("eng", 1)
        with self.assertRaisesRegex(Refused, "no longer owns"):
            self.jobs.run()
        self.assertEqual(len(self.a.spawned), 1)
        self.assertIsNone(self.o.ref("eng"))
        self.assertFalse(self.seating.last("eng")["vacated"]["resume"])

    def test_manual_stop_during_resume_stops_the_late_process(self):
        self.suspend()
        self.mail()
        self.tick()
        spawn = self.a.spawn

        def launch(req):
            self.o.stop("eng", 1)
            return spawn(req)

        self.a.spawn = launch
        with self.assertRaises(AdapterError):
            self.jobs.run()
        self.assertIsNone(self.o.ref("eng"))
        self.assertFalse(self.a.spawned[-1].alive)
        self.assertFalse(self.seating.last("eng")["vacated"]["resume"])
        self.tick(60)
        self.assertEqual(len(self.jobs.calls), 1)

    def test_mail_arriving_at_the_claim_guard_prevents_the_stop(self):
        suspend = self.o.suspend_idle

        def before_claim(chair, generation, guard):
            self.mail(body="new work at the stop boundary")
            return suspend(chair, generation, guard)

        self.o.suspend_idle = before_claim
        self.tick()
        self.tick(60)
        self.assertIsNotNone(self.o.ref("eng"))
        self.assertTrue(self.a.spawned[0].alive)
        self.assertEqual(self.chairs.generations("eng"), {1})

    def test_dormant_and_no_wake_broadcasts_do_not_resume_but_role_mail_does(self):
        self.suspend()
        self.o.mode = lambda: "dormant"
        self.mail()
        self.tick()
        self.assertEqual(self.jobs.calls, [])
        self.o.mode = lambda: "live"
        self.tick()
        self.assertEqual(len(self.jobs.calls), 1)

    def test_role_addressed_mail_resumes_and_preserves_original_ids(self):
        self.suspend()
        self.mail(to="room", kind="say", body="FYI")
        self.tick()
        self.assertEqual(self.jobs.calls, [])
        event = self.mail(to="@ENG")
        self.tick()
        self.assertEqual(len(self.jobs.calls), 1)
        self.assertIn(event["id"], self.watch._mail("eng", self.seating.last("eng")))
