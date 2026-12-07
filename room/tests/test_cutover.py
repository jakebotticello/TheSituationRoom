"""oc#88, the two-phase handoff cutover (plan _scratch/handoff/cc7_cutover_plan.md; oc g41 room:26739, 27453, oc g42
27899, oc g43 28439; cxc2 26765, 26943, 28419/28431; occ 28367): a candidate is ignited and stays a candidate, the old
occupant keeps the chair, and only the candidate's own authenticated boot ack promotes it. Its handoff ack follows the
promotion. One alarm, not_going, fires once per generation when a spawn has not booted or a promotion has not acked.
A real Occupancy, Requests, log and store over a temp root, with canon wired to a fixture tree and a fake pane.

    python -m unittest room.tests.test_cutover
"""
import hashlib
import hashlib
import json
import os
import pathlib
import threading
import urllib.request
from unittest import mock

from room import canon, codex, config, db, ledger, mcp, prompts, roomconfig, shim
from room.adapter import AdapterError
from room.approve import Approvals
from room.bridge import NO_CUTOFF, Waker
from room.occupancy import CODEX_BOOT_ACK_S, NOT_GOING_S, SUBMIT_FAIL_S, SUBMIT_RETRY_S, WAKE_ALARM_S, Occupancy, Principal
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule
from room.requests import Requests
from room.rules import Rules
from room.seating import Seating
from room.server import make_server
from room.store import Store
from room.tests.test_canon import Tree
from room.tests.test_occupancy import FakeAdapter

ARC = "T_arc"


class Pane(FakeAdapter):
    """The fake adapter, recording what is typed into each generation's pane, or refusing it."""

    def __init__(self, ws):
        super().__init__(ws)
        self.typed, self.refuse = [], None

    def deliver(self, h, text):
        if self.refuse:
            raise AdapterError(self.refuse)
        self.typed.append((h.generation, text))
        return {"ok": 1}


class Rig(Tree):
    def setUp(self):
        super().setUp()
        self.dir = pathlib.Path(self._tmp.name).resolve()
        self.ws = self.dir / "repo"
        (self.ws / "_scratch" / "handoff").mkdir(parents=True)
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "x1": roomconfig.Chair("claude", roles=("OC",)), "o2": roomconfig.Chair("claude", roles=("OC",))})))
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.a = Pane(self.ws)
        self.now = [1000.0]
        self.occ = self.make_occupancy()
        self.occ.spawn("x1", "http://o")                        # g1, booting until its ack
        self.reqs = Requests(self.room, self.occ, "http://o", path=self.dir / "requests.json",
                             docs=self.dir / "requests", chairs_root=self.dir / "chairs", clock=lambda: self.now[0])
        self.room.requests = self.reqs
        self.room.render_handoff = lambda chair, g, nxt, oc: ledger.handoff_doc(self.log, self.store, ARC, chair, g, nxt,
                                                                                 str(self.ws), oc=oc)

    def make_occupancy(self):
        self.no_manifest = set()                      # generations whose canon manifest will not build

        def manifest(chair, g, **extras):             # identity and sop ride a first ignition (orch#220)
            if g in self.no_manifest:
                raise canon.CanonError(f"generation {g}: the manifest folder is not writable")
            return canon.manifest("proj", chair, g, sources=self.sources, folder=self.out, **extras)
        occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, clock=lambda: self.now[0],
                        stopper=lambda fn: fn(), ignition=lambda chair, cwd: f"ROOM IGNITION. You are chair {chair}.",
                        canon=manifest)
        self.room.occupancy = occ
        return occ

    # ---- helpers ---------------------------------------------------------------------------------------------------
    def events(self, name=None):
        with self.store.lock:
            evs = sorted(self.store.events.values(), key=lambda e: e["seq"])
        return [e for e in evs if name is None or (e.get("meta") or {}).get("event") == name]

    def boot_g1(self):
        self.occ.ignite("x1")
        out = self.room.call(Principal("x1", 1), "say", {"to": "room", "body": self.occ.booting("x1")["ack"]})
        self.assertEqual(out["boot"], {"booted": True})

    def file_handoff(self, nxt):
        """An OC's own handoff through the tool: a note this generation, then next (note 73581)."""
        self.room.call(Principal("x1", 1), "note", {"none": True})
        return self.room.call(Principal("x1", 1), "handoff", {"next": nxt})

    def hand_off(self):
        """g1 booted files its own handoff through the tool: the candidate g2 is up and ignited. -> (rid, sha, ack)."""
        self.boot_g1()
        out = self.file_handoff("where I am, what is next")
        self.assertEqual(out["state"], "starting")
        r = self.reqs.get(out["request"])
        return out["request"], r["doc"]["sha256"], self.occ.booting("x1", "candidate")["ack"]

    def cand(self):
        return Principal("x1", 2, "candidate")

    def state(self, rid):
        return self.reqs.get(rid)["state"]


class TwoPhase(Rig):
    def test_a_j_without_the_boot_ack_the_old_occupant_holds_the_chair(self):
        rid, _, _ = self.hand_off()
        for _ in range(3):                                          # passes change nothing: only the ack promotes
            self.occ._advance("x1")
            self.reqs.pass_()
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "candidate").generation), (1, 2))
        self.assertEqual(self.state(rid), "starting")
        self.assertEqual(self.occ.principal_of("x1", 1).role, "current")        # it still answers @OC and its mail
        self.assertIn("events", self.room.call(Principal("x1", 1), "inbox", {}))
        with self.assertRaises(mcp.ToolError) as cm:
            self.room.call(self.cand(), "inbox", {})
        self.assertIn("may not inbox", str(cm.exception))

    def test_b_the_exact_candidate_ack_promotes_it_and_its_doc_ack_then_reaches_the_predecessor(self):
        rid, sha, ack = self.hand_off()
        out = self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.assertEqual(out["boot"], {"booted": True, "promoted": True})
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "prev").generation), (2, 1))
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "activated")
        said = self.room.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"read it, sha256 {sha[:16]}"})
        self.assertIn(said["id"], [e["id"] for e in self.room.call(Principal("x1", 1, "prev"), "inbox", {})["events"]])
        self.reqs.pass_()
        self.assertIn(self.state(rid), ("acked", "wrapped"))

    def test_b_a_capped_currents_candidate_can_boot(self):
        _, _, ack = self.hand_off()
        self.room.capped = lambda chair: "hard" if chair == "x1" else None
        self.room.call(Principal("x1", 1), "say", {"to": "room", "body": "old occupant status"})
        self.assertEqual(self.events()[-1]["body"], mcp.CAPPED_SAY + "old occupant status")
        out = self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.assertEqual(out["boot"], {"booted": True, "promoted": True})
        self.assertEqual(next(e for e in self.events() if e["id"] == out["id"])["body"], ack)
        self.assertEqual(self.occ.generation("x1"), 2)

    def test_c_the_same_text_from_any_other_generation_promotes_nothing(self):
        _, _, ack = self.hand_off()
        self.assertEqual(self.occ.boot_ack(Principal("x1", 3, "candidate"), ack)["booted"], False)   # wrong generation
        self.assertIsNone(self.occ.boot_ack(Principal("x1", 1), ack))                 # the current (old) occupant
        out = self.room.call(Principal("x1", 1), "say", {"to": "room", "body": ack})
        self.assertNotIn("boot", out)
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "candidate").generation), (1, 2))
        self.assertIsNotNone(self.occ.booting("x1", "candidate"))

    def test_c_a_candidate_records_nothing_but_its_exact_boot_ack(self):
        # cxc2 28680, oc 28703, occ 28717: the gate checks the body before anything is recorded, with boot_ack's own why.
        _, _, ack = self.hand_off()
        near = ack.rsplit(" ", 1)[0] + " " + "0" * 64                              # a typo'd sha
        says = lambda: [e for e in self.events() if e.get("kind") == "say"]
        before = says()
        for body in ("hello room, I'm here", near):
            with self.subTest(body=body), self.assertRaises(mcp.ToolError) as cm:
                self.room.call(self.cand(), "say", {"to": "room", "body": body})
            self.assertIn("(not booted: expected exactly: ", str(cm.exception))
        self.assertEqual(says(), before)                                          # nothing recorded
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "candidate").generation), (1, 2))
        gate = self.occ.candidate_ack_why(self.cand(), near)
        self.assertEqual(self.occ.boot_ack(self.cand(), near)["why"], gate)        # one owner: the same string
        self.assertEqual(self.room.call(self.cand(), "say", {"to": "room", "body": ack})["boot"],
                         {"booted": True, "promoted": True})

    def test_c_a_candidate_whose_manifest_did_not_build_fails_and_is_never_promoted(self):
        # Fable F2 (oc g44 room:28935): with canon wired, only the candidate's own boot ack promotes it; a failed arm
        # leaves nothing to ack, so the candidate fails and the predecessor keeps the chair.
        self.boot_g1()
        self.no_manifest.add(2)
        out = self.file_handoff("where I am")
        # oc g61 room:43474: the first failure takes the ONE fresh retry, once g2's stop is proven...
        r = self.reqs.get(out["request"])
        self.assertEqual((r["state"], r["attempt"], r["retry_of"]), ("pending", 2, 2))
        self.assertEqual(self.events("occupant_candidate_failed")[-1]["meta"]["why"], "its canon manifest did not build")
        self.assertEqual([t for g, t in self.a.typed if g == 2], [])                 # nothing was delivered to g2
        self.no_manifest.add(3)                                                     # ...and the same fault fails g3
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(self.state(out["request"]), "failed")
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "candidate"), self.occ.ref("x1", "prev")),
                         (1, None, None))
        self.assertEqual([(e["kind"], e["to"]) for e in self.events("handoff_failed")], [("say", ["o2", "x1"])])   # oc 214014

    def test_d_the_ignition_says_the_boot_ack_and_the_handoff_ack_waits_for_the_promotion(self):
        _, sha, ack = self.hand_off()
        (text,) = [t for g, t in self.a.typed if g == 2]
        self.assertLess(text.index("The ack: booted "), text.index("end your turn"))
        self.assertNotIn("x1.prev", text)                     # oc#181: the candidate may be held, so it is told later
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.occ.ignite("x1")                                 # promoted: its next step goes out
        (_, step) = [(g, t) for g, t in self.a.typed if g == 2][1]
        self.assertIn(f"say to x1.prev citing sha256 {sha[:16]}", step)

    def test_e_a_doc_ack_before_the_boot_ack_is_refused_then_accepted_once_promoted(self):
        # occ's live timeline (g42 -> g43): the doc ack came BEFORE the boot. Now it is refused at the tool, never kept.
        rid, sha, ack = self.hand_off()
        with self.assertRaises(mcp.ToolError) as cm:
            self.room.call(self.cand(), "say", {"to": "x1.prev", "body": f"read it, sha256 {sha[:16]}"})
        self.assertIn("a candidate says only its boot ack, to room", str(cm.exception))
        self.assertFalse([e for e in self.events() if "x1.prev" in (e.get("to") or []) and e.get("kind") == "say"])
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "starting")
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.room.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"read it, sha256 {sha[:16]}"})
        self.reqs.pass_()
        self.assertIn(self.state(rid), ("acked", "wrapped"))
        self.assertEqual(self.events("not_going"), [])


class NotGoing(Rig):
    def tick(self, seconds):
        self.now[0] += seconds
        self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)
        self.reqs.pass_()

    def setUp(self):
        super().setUp()
        self.waker = Waker(lambda address, text: {})

    def test_f_an_undelivered_ignition_alarms_once_at_spawn_plus_five_minutes(self):
        self.boot_g1()
        self.a.refuse = "the pane dropped it"
        rid = self.file_handoff("where I am")["request"]
        self.tick(NOT_GOING_S - 1)
        self.assertEqual(self.events("not_going"), [])
        self.tick(2)                                                            # the clock is the SPAWN: due now
        (alarm,) = [e for e in self.events("not_going") if e["meta"]["generation"] == 2]
        self.assertEqual((alarm["kind"], alarm["meta"]["missing"], alarm["meta"]["role"]), ("say", "boot ack", "candidate"))
        self.assertGreaterEqual(alarm["meta"]["elapsed_s"], NOT_GOING_S)
        for _ in range(5):
            self.tick(NOT_GOING_S)
        self.assertEqual(len([e for e in self.events("not_going") if e["meta"]["generation"] == 2]), 1)   # once
        self.assertEqual(len([e for e in self.events("ignition_failed") if e["meta"]["generation"] == 2]), 1)
        # oc g61 room:43474: a candidate's boot-ack alarm goes to the OC holders; the request's one retry (g3) fails the
        # same way, and its final failure is one say to the OC holders and the Desk (oc 214014).
        self.assertEqual([e for e in self.events("not_going") if e["kind"] == "ask"], [])
        self.assertEqual((self.state(rid), len(self.events("handoff_failed"))), ("failed", 1))

    def test_h_the_trust_dialog_hint_rides_only_a_pane_that_has_not_drawn_and_missed_its_boot_ack(self):
        """orch#11: a Claude pane stuck at the folder-trust dialog reads `starting`; the alarm may say so, as a guess, and nowhere else."""
        since = self.occ.clock() - NOT_GOING_S - 1
        hint = "it may be waiting at Claude's folder-trust dialog"
        for generation, (missing, state, screen), hinted in ((91, ("boot ack", "starting", True), True),
                                                           (92, ("boot ack", "idle", True), False),
                                                           (93, ("boot ack", "gone", True), False),
                                                           (94, ("boot ack", "starting", False), False),
                                                           (95, ("handoff document", "starting", True), False)):
            self.assertTrue(self.occ.not_going("x1", generation, missing, since, role="current", state=state, screen=screen))
            (alarm,) = [e for e in self.events("not_going") if e["meta"]["generation"] == generation]
            self.assertEqual(hint in alarm["body"], hinted, (state, screen, missing, alarm["body"]))
            if hinted:
                self.assertIn(f"/web/screen.html?chair=x1&generation={generation}", alarm["body"])      # the Screen link stays

    def test_g_a_late_candidate_is_one_event_to_the_oc_holders_and_is_failed(self):
        rid, _, ack = self.hand_off()
        self.tick(NOT_GOING_S + 1)                               # the candidate's boot ack is late
        self.tick(NOT_GOING_S)                                   # still once per generation
        evs = [e for e in self.events("not_going") if e["meta"]["generation"] == 2]
        self.assertEqual([(e["kind"], tuple(sorted(e["to"]))) for e in evs], [("say", ("o2", "x1"))])   # g1 is told
        self.assertTrue(evs[0]["body"].startswith("x1 generation 2 has not sent its boot ack"))
        self.assertNotIn("ROOM IGNITION", json.dumps(evs))                        # safe metadata, no screen text
        self.assertNotEqual(getattr(self.occ.ref("x1", "candidate"), "generation", None), 2)   # g2 is failed
        with self.assertRaises(mcp.ToolError):                                    # a failed candidate's late ack is refused
            self.room.call(self.cand(), "say", {"to": "room", "body": ack})

    def test_g_a_promoted_generations_missing_handoff_ack_goes_to_the_oc_holders_only(self):
        """Out of the recovery's scope (oc g61 room:43474 #1): a promoted generation that never acks its handoff
        document posts the one alarm, a say to the OC holders; oc 214014 dropped the A1 on the owner's Desk."""
        rid, _, ack = self.hand_off()
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.reqs.pass_()
        self.tick(NOT_GOING_S + 1)
        self.assertEqual(self.state(rid), "ack_timeout")
        evs = self.events("not_going")
        self.assertEqual(sorted((e["kind"], tuple(e["to"])) for e in evs), [("say", ("o2",))])
        self.assertEqual({e["meta"]["missing"] for e in evs}, {"handoff ack"})

    def test_g_the_alarm_points_at_that_generation_s_screen_and_says_whether_the_ignition_went(self):
        """oc#97 (oc g60, room:42248): the alarm said "open its Screen", and no Screen could show a candidate. It now names
        the generation's own Screen and carries safe state: was the ignition typed, when, and what the pane took."""
        self.hand_off()                                          # g2 is ignited, then never acks its boot
        self.tick(NOT_GOING_S + 1)
        # oc#98: a CANDIDATE's alarm is a say to the OC holders, not an A1 (oc g61 room:43519 #4)
        (ask,) = [e for e in self.events("not_going") if e["kind"] == "say" and e["meta"]["generation"] == 2]
        self.assertIn("/web/screen.html?chair=x1&generation=2", ask["body"])
        ign = ask["meta"]["ignition"]
        self.assertEqual(ign["delivered"], True)
        self.assertIsInstance(ign["at"], float)
        (ev,) = [e for e in self.events("ignition") if e["meta"]["generation"] == 2]
        self.assertIn("readiness", ev["meta"])                   # what the room saw before it typed

    def test_g_an_ignition_the_pane_refused_is_said_as_not_delivered(self):
        self.boot_g1()
        self.a.refuse = "the pane dropped it"
        self.file_handoff("where I am")
        for _ in range(3):
            self.tick(NOT_GOING_S)
        (ask,) = [e for e in self.events("not_going") if e["kind"] == "say" and e["meta"]["generation"] == 2]   # oc#98
        self.assertEqual(ask["meta"]["ignition"]["delivered"], False)
        self.assertIn("the pane dropped it", ask["meta"]["ignition"]["error"])

    def test_g_a_silent_plain_spawn_goes_to_oc_and_not_the_owner(self):
        self.tick(NOT_GOING_S + 1)                               # g1 never acks its boot
        evs = self.events("not_going")
        self.assertEqual([(e["kind"], tuple(e["to"])) for e in evs], [("say", ("o2",))])
        self.assertFalse([e for e in evs if "jake" in e["to"]])
        self.assertEqual(evs[0]["meta"]["role"], "current")

    def test_g_a_codex_boot_ack_is_not_late_until_ten_minutes_but_its_handoff_ack_stays_five(self):
        """A 6.1 429 makes Codex wait out a retry (up to 495 s, room:702005) before the first turn: that boot gets CODEX_BOOT_ACK_S."""
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "x1": roomconfig.Chair("codex", roles=("ENG",)), "o2": roomconfig.Chair("claude", roles=("OC",))})))
        self.tick(NOT_GOING_S + 1)
        self.assertEqual(self.events("not_going"), [], "a Codex boot is not late at 5 min")
        self.tick(CODEX_BOOT_ACK_S - NOT_GOING_S)
        (alarm,) = self.events("not_going")
        self.assertEqual((alarm["meta"]["missing"], alarm["meta"]["role"]), ("boot ack", "current"))
        self.assertEqual(self.occ._not_going_s("x1", "handoff ack"), NOT_GOING_S)
        self.assertEqual(self.occ._not_going_s("o2", "boot ack"), NOT_GOING_S)

    def test_g_a_generation_gone_before_its_ack_is_told_to_oc_only(self):
        """A generation that died booting (cxc2 g4/g5, room:29289/29459: a 401 at +33 s) is no stall for the owner to open:
        the alarm says it is gone, to the OC holders only, and puts nothing on the owner's Desk (owner room:38219)."""
        self.occ.ref("x1").handle.alive = False                   # g1 dies before its boot ack
        self.tick(NOT_GOING_S + 1)
        self.tick(NOT_GOING_S)                                    # still once per generation
        evs = self.events("not_going")
        self.assertEqual([(e["kind"], tuple(e["to"])) for e in evs], [("say", ("o2",))])
        self.assertEqual(evs[0]["body"], "x1 generation 1 is gone before its boot ack")
        self.assertEqual(evs[0]["meta"]["state"], "gone")

    def test_g_the_only_oc_holder_gone_before_its_ack_goes_to_the_room_log_not_the_owner(self):
        """occ 38918, oc 214014: with no other OC holder or Desk to tell, a dead generation is a say to the room, never
        an ask to the owner and never nobody."""
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "x1": roomconfig.Chair("claude", roles=("OC",))})))
        self.occ.ref("x1").handle.alive = False
        self.tick(NOT_GOING_S + 1)
        evs = self.events("not_going")
        self.assertEqual([(e["kind"], tuple(e["to"])) for e in evs], [("say", ("room",))])
        self.assertEqual(evs[0]["body"], "x1 generation 1 is gone before its boot ack")


class BootVendorError(Rig):
    def offer(self, method, params, generation=1):
        return [self.occ.boot_vendor_error("x1", generation, ev["meta"])
                for ev in codex.room_events("x1", method, params, generation)]

    def test_terminal_vendor_error_reaches_oc_and_the_owner_once_and_cancels_the_timeout(self):
        message = "HTTP 400 invalid_request_error: " + "unsupported model " * 30
        params = {"turnId": "first", "willRetry": False, "error": {"message": message}}
        self.assertEqual(self.offer("error", params), [True])
        self.assertEqual(self.offer("error", params), [False])
        self.assertEqual(self.offer("turn/completed", {"turn": {"id": "first", "status": "failed",
                                                          "error": {"message": message}}}), [False])
        (alert,) = self.events("boot_vendor_error")
        self.assertEqual((alert["kind"], alert["to"], alert["meta"]["generation"]),
                         ("say", ["o2", "jake"], 1))
        self.assertIn("HTTP 400 invalid_request_error", alert["body"])
        self.assertLessEqual(len(alert["meta"]["vendor_message"]), 300)
        self.assertIsNotNone(self.occ.booting("x1"), "the boot fence stays closed")
        self.now[0] += NOT_GOING_S + 1
        self.occ._watch_boot("x1")
        self.assertEqual(self.events("not_going"), [])

    def test_ordinary_retrying_stale_and_post_ack_events_are_silent(self):
        failure = {"turn": {"id": "first", "status": "failed", "error": {"message": "unsupported model"}}}
        self.assertEqual(self.offer("turn/completed", {"turn": {"id": "first", "status": "completed"}}), [False])
        self.assertEqual(self.offer("error", {"willRetry": True, "error": {"message": "retrying"}}), [False])
        self.assertEqual(self.offer("turn/completed", failure, generation=0), [False])
        self.assertEqual(self.events("boot_vendor_error"), [])
        self.boot_g1()
        self.assertEqual(self.offer("turn/completed", failure), [False])
        self.assertEqual(self.events("boot_vendor_error"), [])

    def test_failed_turn_reports_the_vendor_reason(self):
        failed = {"turn": {"id": "first", "status": "failed", "error": {"message": "HTTP 400 invalid_request_error"}}}
        self.assertEqual(self.offer("turn/completed", failed), [True])
        self.assertIn("HTTP 400", self.events("boot_vendor_error")[0]["body"])

    def test_system_error_reports_the_vendor_reason(self):
        self.assertEqual(self.offer(codex.FAILED, {"why": "the thread reported systemError",
                                                     "status": '{"type": "systemError", "message": "vendor refused"}'}), [True])
        self.assertIn("vendor refused", self.events("boot_vendor_error")[0]["body"])

    def test_booting_candidate_reports_its_own_generation_and_is_failed_and_stopped(self):
        """orch#42: a candidate's terminal vendor error fails it (its request then retries once); only the current stays fenced."""
        self.hand_off()
        g2 = self.a.spawned[-1]
        failure = {"turn": {"id": "first", "status": "failed", "error": {"message": "vendor refused"}}}
        self.assertEqual(self.offer("turn/completed", failure, generation=2), [True])
        self.assertEqual(self.offer("turn/completed", failure, generation=1), [False])
        (alert,) = self.events("boot_vendor_error")
        self.assertEqual(alert["meta"]["generation"], 2)
        self.assertEqual(sorted(alert["to"]), ["jake", "o2", "x1"])
        self.assertIn("one fresh retry", alert["body"])
        self.assertNotIn("still fenced", alert["body"])
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        self.assertFalse(g2.alive, "the failed candidate was not stopped")
        self.assertEqual(self.events("occupant_candidate_failed")[-1]["meta"]["why"], "terminal vendor error at boot")
        self.assertTrue(self.events("occupant_stopped")[-1]["meta"]["stop"]["proven"])
        self.assertEqual(self.occ.generation("x1"), 1)
        self.now[0] += NOT_GOING_S + 1
        self.occ._watch_boot("x1")
        self.assertEqual([e for e in self.events("not_going") if e["meta"]["generation"] == 2], [])

    def test_a_current_occupant_stays_fenced_with_the_old_wording(self):
        failure = {"turn": {"id": "first", "status": "failed", "error": {"message": "vendor refused"}}}
        self.assertEqual(self.offer("turn/completed", failure), [True])
        self.assertIn("still fenced", self.events("boot_vendor_error")[0]["body"])
        self.assertEqual(self.events("occupant_candidate_failed"), [])


class Door(Rig):
    def test_h_a_booting_candidate_reads_exactly_its_manifest_paths_and_nothing_else(self):
        self.hand_off()
        approvals = Approvals(self.room, Rules(path=str(self.dir / "absent_rules.toml")),
                              workspace_of=lambda chair: str(self.ws))
        approvals.rules.boot_reads = self.occ.boot_reads
        asked = []
        approvals.decide = lambda chair, payload, generation=None: asked.append(payload)   # the ladder must never run for it
        srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs, approvals=approvals,
                          seating=self.seating, adapters={"x1": self.a}, occupancy=self.occ)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        srv.origin = f"http://127.0.0.1:{port}"
        token = self.chairs.mint("x1", 2)

        def approve(tool, tool_input):
            r = urllib.request.Request(f"http://127.0.0.1:{port}/api/approve", method="POST",
                                       data=json.dumps({"tool_name": tool, "tool_input": tool_input}).encode(),
                                       headers={"Content-Type": "application/json", "X-Room-Chair": "x1",
                                                "Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(r) as resp:
                return json.loads(resp.read())
        m = self.occ.booting("x1", "candidate")
        for p in (m["path"], *m["reads"]):
            with self.subTest(p=p):
                v = approve("Read", {"file_path": p})
                self.assertEqual((v["decision"], v["rule"]), ("allow", "boot grant"))
        for tool, inp in (("Read", {"file_path": str(self.uni / "BOOT.md")}),          # an index entry, not a READ
                          ("Read", {"file_path": str(self.ws / "secret.txt")}),
                          ("Write", {"file_path": m["reads"][0]})):
            with self.subTest(tool=tool, inp=inp):
                v = approve(tool, inp)
                self.assertEqual((v["decision"], v["rung"], v["ask"]), ("deny", "lease", None))
        self.assertEqual(asked, [])
        self.assertEqual([e for e in self.events() if e.get("kind") == "ask"], [])
        # The Codex callback (__main__ judge) makes this same one call with its app-server's generation.
        read = {"tool_name": "Read", "tool_input": {"file_path": m["reads"][0]}}
        self.assertEqual(approvals.boot_door_verdict(self.occ, "x1", 2, read)["rule"], "boot grant")
        for g in (1, 3, None):                      # the current occupant, a stale number, no generation: no door
            with self.subTest(g=g):
                self.assertIsNone(approvals.boot_door_verdict(self.occ, "x1", g, read))
        self.assertIsNone(approvals.boot_door_verdict(None, "x1", 2, read))

    def test_h_a_booting_candidate_may_load_a_tool_schema_but_nothing_it_finds(self):
        """cc7#7 (cxc2 room:38550): a Claude candidate's room tools are deferred, so it ToolSearches before its ack, and
        the lease denied that on ~every handoff tonight. ToolSearch only loads a schema: the door lets exactly it through
        when L1 allows it, and every tool it finds still meets the lease at its own call (TwoPhase's "may not inbox")."""
        self.hand_off()
        p = self.dir / "rules.toml"
        p.write_text('[[rule]]\nclass = "read"\ntool = ["ToolSearch", "TaskList"]\ndisposition = "allow"\n'
                     'why = "reading is free"\n', encoding="utf-8")
        approvals = Approvals(self.room, Rules(path=str(p)), workspace_of=lambda chair: str(self.ws))
        search = {"tool_name": "ToolSearch", "tool_input": {"query": "select:mcp__room__say"}}
        self.assertEqual(approvals.boot_door_verdict(self.occ, "x1", 2, search)["decision"], "allow")
        for g in (1, 3, None):                      # only the booting candidate has the door
            with self.subTest(g=g):
                self.assertIsNone(approvals.boot_door_verdict(self.occ, "x1", g, search))
        other = {"tool_name": "TaskList", "tool_input": {}}                  # L1 allows it; the door still does not
        self.assertIsNone(approvals.boot_door_verdict(self.occ, "x1", 2, other))
        approvals.rules = Rules(path=str(self.dir / "absent_rules.toml"))   # no L1 allow: no door for ToolSearch either
        self.assertIsNone(approvals.boot_door_verdict(self.occ, "x1", 2, search))

    def test_h_a_booting_candidate_loads_its_posture_skill_and_nobody_else_does(self):
        """orch#7: the ignition names a posture Skill, so the candidate's Skill call gets ToolSearch's door: allowed through
        /api/approve once L1 allows it, with no ladder, hold or ask. Its other work, a Skill with no L1 allow, and a
        predecessor's Skill all stay denied at the lease."""
        _, _, ack = self.hand_off()
        p = self.dir / "rules.toml"
        p.write_text('[[rule]]\nclass = "read"\ntool = ["Skill", "TaskList"]\ndisposition = "allow"\n'
                     'why = "reading is free"\n', encoding="utf-8")
        approvals = Approvals(self.room, Rules(path=str(p)), workspace_of=lambda chair: str(self.ws))
        asked = []
        approvals.decide = lambda chair, payload, generation=None: asked.append(payload)   # the ladder must never run
        skill = {"tool_name": "Skill", "tool_input": {"skill": "orchestrator"}}
        for g in (1, 3, None):                      # the current occupant, a stale number, no generation: no door
            with self.subTest(g=g):
                self.assertIsNone(approvals.boot_door_verdict(self.occ, "x1", g, skill))
        self.assertIsNone(approvals.boot_door_verdict(self.occ, "x1", 2, {"tool_name": "TaskList", "tool_input": {}}))
        srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs, approvals=approvals,
                          seating=self.seating, adapters={"x1": self.a}, occupancy=self.occ)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        srv.origin = f"http://127.0.0.1:{port}"

        def approve(generation, payload):
            r = urllib.request.Request(f"http://127.0.0.1:{port}/api/approve", method="POST",
                                       data=json.dumps(payload).encode(),
                                       headers={"Content-Type": "application/json", "X-Room-Chair": "x1",
                                                "Authorization": f"Bearer {self.chairs.mint('x1', generation)}"})
            with urllib.request.urlopen(r) as resp:
                return json.loads(resp.read())
        v = approve(2, skill)
        self.assertEqual((v["decision"], v["rung"], v["ask"]), ("allow", "L1", None))
        for payload in ({"tool_name": "Write", "tool_input": {"file_path": str(self.ws / "x.txt")}},
                        {"tool_name": "Bash", "tool_input": {"command": "echo hi"}},
                        {"tool_name": "TaskList", "tool_input": {}}):
            with self.subTest(tool=payload["tool_name"]):
                v = approve(2, payload)
                self.assertEqual((v["decision"], v["rung"], v["ask"]), ("deny", "lease", None))
        approvals.rules = Rules(path=str(self.dir / "absent_rules.toml"))      # no L1 allow: the Skill stays denied
        self.assertEqual(approve(2, skill)["rung"], "lease")
        approvals.rules = Rules(path=str(p))
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})            # promoted: g1 is now the predecessor
        self.assertEqual(self.occ.principal_of("x1", 1).role, "prev")
        v = approve(1, skill)
        self.assertEqual((v["decision"], v["rung"], v["ask"]), ("deny", "lease", None))
        self.assertEqual(asked, [])


class IgnitionSubmitted(NotGoing):
    """oc#270: a typed ignition is not a started turn. No witness in SUBMIT_RETRY_S: ONE bare Enter. Still none: it fails
    loud, as its own event, apart from not_going's "submitted, no boot ack"."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(config, "PROJECTS_DIR", self.dir / "projects")      # never the owner's real transcripts
        patch.start()
        self.addCleanup(patch.stop)
        self.sent = []
        self.a.submit = lambda h: self.sent.append(h.generation) or {"bytes": 1}
        self.ref = self.occ.ref("x1")
        self.ref.pending_ignition = "ROOM IGNITION. re-armed after submit existed"   # the rig ignited g1 at spawn, unarmed
        self.occ.ignite("x1")                                   # typed, never acked: the pane is still waiting on it

    def test_no_witness_gets_one_enter_then_one_loud_failure(self):
        self.tick(SUBMIT_RETRY_S - 1)
        self.assertEqual(self.sent, [])
        self.tick(2)
        self.tick(1)
        self.assertEqual(self.sent, [1])                         # one Enter, however many passes
        self.assertEqual(len(self.events("ignition_enter_retry")), 1)
        self.tick(2)                                                     # the Enter went at t=4: this is t=7
        self.assertEqual(self.events("ignition_not_submitted"), [])      # 5 s run from the attempt, not the typing
        self.tick(SUBMIT_FAIL_S)
        (e,) = self.events("ignition_not_submitted")
        self.assertEqual((e["meta"]["refused"], e["meta"]["generation"], "jake" in e["to"]), (None, 1, True))
        self.assertIn("one more Enter did not start it", e["body"])
        self.assertEqual(self.sent, [1])
        self.assertEqual(self.events("not_going"), [])           # that is a different alarm, a later one

    def test_a_first_pass_past_the_deadline_sends_the_enter_first(self):
        self.tick(SUBMIT_RETRY_S + SUBMIT_FAIL_S + 3)
        self.assertEqual((self.sent, self.events("ignition_not_submitted")), ([1], []))
        self.tick(SUBMIT_FAIL_S)
        self.assertEqual(len(self.events("ignition_not_submitted")), 1)

    def test_a_transcript_line_with_the_ignition_s_digest_is_the_witness(self):
        text = self.a.typed[-1][1]
        path = pathlib.Path(self.ref.submit_check["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        path.write_text(json.dumps({"type": "user", "promptSource": "typed", "message": {"content": text}}) + "\n")
        self.tick(SUBMIT_FAIL_S + 1)
        self.assertEqual((self.sent, self.events("ignition_not_submitted"), self.ref.submit_check), ([], [], None))

    def test_a_flip_from_idle_to_busy_is_the_witness(self):
        self.a.states[id(self.ref.handle)] = "busy"
        self.tick(SUBMIT_FAIL_S + 1)
        self.assertEqual((self.sent, self.events("ignition_not_submitted")), ([], []))

    def test_a_refused_enter_is_said_as_refused(self):
        def refuse(h):
            raise AdapterError("pane gone")
        self.a.submit = refuse
        self.tick(SUBMIT_RETRY_S)
        self.tick(SUBMIT_FAIL_S)
        (e,) = self.events("ignition_not_submitted")
        self.assertIn("the retry Enter was refused (pane gone)", e["body"])

    def test_a_stop_between_the_witness_read_and_the_write_sends_no_key(self):
        real, calls = self.occ._witnessed, []

        def witnessed(chair, ref, role, v):
            calls.append(1)
            ref.stopping = ref.stopping or len(calls) == 1       # a stop claims the pane right after the first look
            return False if len(calls) == 1 else real(chair, ref, role, v)
        self.occ._witnessed = witnessed
        self.tick(SUBMIT_RETRY_S)
        self.assertEqual((self.sent, len(calls)), ([], 1))

    def test_a_stopping_occupant_is_never_sent_an_enter(self):
        self.ref.stopping = True
        self.tick(SUBMIT_FAIL_S + 1)
        self.assertEqual((self.sent, self.events("ignition_not_submitted")), ([], []))

    def test_the_candidate_s_slot_is_covered(self):
        self.ref.submit_check = None
        self.boot_g1()
        self.file_handoff("where I am")                          # g2 is typed its ignition as the CANDIDATE
        self.tick(SUBMIT_RETRY_S + 1)
        self.assertEqual(self.sent, [2])


class WakeSubmitted(Rig):
    """P23-8: a typed wake is not a started turn either. Same shape as the ignition's: no witness in SUBMIT_RETRY_S, ONE bare
    Enter (never the text again), still none: one `wake_not_submitted`. Kestrel 10-19: three logged CRs sat unsubmitted ~10 h."""

    WAKE = "#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"

    def tick(self, seconds):
        self.now[0] += seconds
        self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)

    def setUp(self):
        super().setUp()
        self.waker = Waker(lambda address, text: {})
        patch = mock.patch.object(config, "PROJECTS_DIR", self.dir / "projects")      # never the owner's real transcripts
        patch.start()
        self.addCleanup(patch.stop)
        self.sent = []
        self.a.submit = lambda h: self.sent.append(h.generation) or {"bytes": 1}
        self.boot_g1()
        self.ref = self.occ.ref("x1")
        self.wake()

    def to_alarm(self):
        """Tick a just-armed wake to its alarm deadline: the Enter goes at +3 s, the alarm at +120 s."""
        self.tick(SUBMIT_RETRY_S)
        self.tick(WAKE_ALARM_S - SUBMIT_RETRY_S)

    def rearm(self, gap):
        """P37-26: the pending wake re-armed `gap` s after the chair (and the daemon) started: a restart's pane (small) or a settled one."""
        self.occ._started = self.ref.since = self.now[0] - gap
        self.ref.wake_check = None
        self.wake()

    def test_the_enter_stays_at_three_seconds_and_the_alarm_waits_for_arm_plus_120_for_every_wake(self):
        for alarms, gap in enumerate((10, 300), start=1):        # a restart's resumed pane and a settled one are the same
            self.sent.clear()
            self.rearm(gap)
            self.assertNotIn("cold", self.ref.wake_check)
            self.tick(SUBMIT_RETRY_S)
            self.tick(1)
            self.assertEqual(self.sent, [1])
            self.tick(SUBMIT_FAIL_S)                             # arm + 9 s: the old alarm would have posted
            self.assertEqual(len(self.events("wake_not_submitted")), alarms - 1)
            self.tick(WAKE_ALARM_S - SUBMIT_RETRY_S - 1 - SUBMIT_FAIL_S - 1)          # arm + 119 s
            self.assertEqual(len(self.events("wake_not_submitted")), alarms - 1)
            self.tick(1)                                         # arm + 120 s
            self.assertEqual(len(self.events("wake_not_submitted")), alarms)
            self.assertEqual(self.sent, [1])

    def test_a_witness_before_the_deadline_clears_the_wake_with_no_alarm(self):
        """11-4-26: first user line 18.7 s and 49.2 s after arming on warm panes (rooms 889170, 889101), 30-80 s on cold ones (room:887442);
        its pairing to the specific armed wake is unverified."""
        path = pathlib.Path(self.ref.wake_check["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        self.tick(SUBMIT_RETRY_S + 1 + SUBMIT_FAIL_S)
        self.assertEqual(self.events("wake_not_submitted"), [])
        self.tick(31)                                            # arm + 40 s
        path.write_text(json.dumps({"type": "user", "promptSource": "typed", "message": {"content": self.WAKE}}) + "\n")
        self.tick(1)
        self.assertEqual((self.events("wake_not_submitted"), self.ref.wake_check, self.sent), ([], None, [1]))

    def test_a_witness_after_the_alarm_changes_nothing(self):
        path = pathlib.Path(self.ref.wake_check["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        self.to_alarm()
        self.assertEqual((len(self.events("wake_not_submitted")), self.ref.wake_check), (1, None))     # the check is spent
        path.write_text(json.dumps({"type": "user", "promptSource": "typed", "message": {"content": self.WAKE}}) + "\n")
        self.tick(WAKE_ALARM_S)
        self.assertEqual((len(self.events("wake_not_submitted")), self.sent, len(self.wakes())), (1, [1], 1))

    def wake(self):
        self.occ.deliver("x1", self.WAKE)

    def wakes(self):
        return [t for _, t in self.a.typed if t == self.WAKE]

    def test_no_witness_gets_one_enter_then_one_loud_failure_and_the_text_is_never_resent(self):
        self.tick(SUBMIT_RETRY_S - 1)
        self.assertEqual(self.sent, [])
        self.tick(1)
        self.tick(1)
        self.assertEqual(self.sent, [1])
        self.assertEqual(len(self.events("wake_enter_retry")), 1)
        self.assertEqual(self.events("wake_not_submitted"), [])
        self.tick(WAKE_ALARM_S - SUBMIT_RETRY_S - 2)                  # arm + 119 s
        self.assertEqual(self.events("wake_not_submitted"), [])
        self.tick(1)
        (e,) = self.events("wake_not_submitted")
        self.assertEqual((e["meta"]["generation"], "jake" in e["to"]), (1, True))
        self.assertIn("no submission witness after the retry Enter", e["body"])
        self.assertNotIn("no turn started", e["body"])
        self.tick(SUBMIT_FAIL_S * 3)
        self.assertEqual((self.sent, len(self.events("wake_not_submitted")), len(self.wakes())), ([1], 1, 1))
        self.assertIsNone(self.ref.wake_check)

    def test_the_alarm_carries_an_alarm_time_snapshot_of_the_armed_check_and_no_content(self):
        """G11 diagnostic: identity comes from the armed check, the read is one snapshot, and nothing of a record is kept."""
        v = self.ref.wake_check
        path = pathlib.Path(v["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        path.write_bytes(b'{"type": "system", "content": "SECRET-TEXT"}\n{"type": "user", "prom')       # one whole line, one partial tail
        self.to_alarm()
        (e,) = self.events("wake_not_submitted")
        s = e["meta"]["snapshot"]
        self.assertEqual((s["reason"], s["read"], s["generation"], s["session"], s["armed_at"], s["offset"]),
                         ("retry_unwitnessed", "ok", v["generation"], v["session"], v["at"], v["offset"]))
        self.assertEqual((s["inputs"], s["prompt_seen"], s["activity_seen"], s["partial_tail"]), (0, False, False, len(b'{"type": "user", "prom')))
        self.assertEqual(s["path_digest"], hashlib.sha256(os.fsencode(v["path"])).hexdigest()[:16])
        self.assertNotIn("SECRET-TEXT", json.dumps(e["meta"]))
        self.assertGreater(s["taken_at"], s["armed_at"])

    def test_an_unreadable_transcript_is_named_missing_and_a_failing_probe_never_blocks_the_alarm(self):
        self.to_alarm()
        (e,) = self.events("wake_not_submitted")
        self.assertEqual((e["meta"]["snapshot"]["read"], e["meta"]["snapshot"]["inputs"]), ("missing", None))     # None is unavailable, not 0
        self.ref.wake_check = None
        self.wake()
        with mock.patch.object(prompts, "witness_snapshot", side_effect=RuntimeError("boom")):
            self.to_alarm()
        second = self.events("wake_not_submitted")[-1]
        self.assertEqual(len(self.events("wake_not_submitted")), 2)
        self.assertEqual(second["meta"]["snapshot"], {"read": "failed", "reason": "retry_unwitnessed", "error": "RuntimeError"})

    def test_any_new_user_line_is_the_witness_stacked_wakes_submit_as_one_combined_prompt(self):
        path = pathlib.Path(self.ref.wake_check["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        path.write_text(json.dumps({"type": "user", "promptSource": "typed",
                                    "message": {"content": f"#room: 2 new {self.WAKE}"}}) + "\n")
        self.tick(SUBMIT_FAIL_S + SUBMIT_RETRY_S)
        self.assertEqual((self.sent, self.events("wake_not_submitted"), self.ref.wake_check), ([], [], None))

    def lines_then_tick(self, *records):
        path = pathlib.Path(self.ref.wake_check["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        self.tick(SUBMIT_FAIL_S + SUBMIT_RETRY_S)

    def test_an_assistant_line_past_the_offset_clears_the_check_unjudged(self):
        """G11: a chair mid-turn reads stale-idle, the typed wake queues behind its turn; no Enter, no alarm."""
        self.lines_then_tick({"type": "assistant", "message": {"content": []}})
        self.assertEqual((self.sent, self.events("wake_not_submitted"), self.ref.wake_check), ([], [], None))

    def test_a_queue_enqueue_past_the_offset_clears_the_check_unjudged(self):
        self.lines_then_tick({"type": "queue-operation", "operation": "enqueue"})
        self.assertEqual((self.sent, self.events("wake_not_submitted"), self.ref.wake_check), ([], [], None))

    def test_other_transcript_lines_are_no_witness_so_the_enter_and_the_alarm_still_fire(self):
        self.lines_then_tick({"type": "queue-operation", "operation": "dequeue"}, {"type": "queue-operation", "operation": "remove"},
                             {"type": "queue-operation"}, {"type": "user", "message": {"content": [{"type": "tool_result"}]}})
        self.assertEqual(self.sent, [1])
        self.tick(WAKE_ALARM_S)
        self.assertEqual(len(self.events("wake_not_submitted")), 1)

    def test_a_flip_from_idle_to_busy_is_the_witness(self):
        self.a.states[id(self.ref.handle)] = "busy"
        self.tick(SUBMIT_FAIL_S + SUBMIT_RETRY_S)
        self.assertEqual((self.sent, self.events("wake_not_submitted"), self.ref.wake_check), ([], [], None))

    def test_a_chair_busy_when_the_wake_was_typed_is_never_sent_an_enter(self):
        self.a.states[id(self.ref.handle)] = "busy"
        self.wake()                                           # a quiet-forced wake: busy before it, so no flip proves it
        self.tick(SUBMIT_RETRY_S)
        self.assertEqual((self.sent, self.events("wake_not_submitted"), self.ref.wake_check), ([], [], None))

    def test_a_state_that_cannot_support_the_enter_fails_loud_once_without_it(self):
        self.a.states[id(self.ref.handle)] = "unreadable"
        self.tick(SUBMIT_RETRY_S)
        self.tick(SUBMIT_FAIL_S)
        (e,) = self.events("wake_not_submitted")
        self.assertIn("'unreadable'", e["body"])
        self.assertEqual(self.sent, [])

    def test_a_newer_wake_replaces_the_pending_one_so_the_old_deadline_sends_nothing(self):
        self.tick(SUBMIT_RETRY_S - 1)
        old = self.ref.wake_check
        self.wake()
        self.assertIsNot(self.ref.wake_check, old)
        self.tick(1)                                          # the OLD wake's deadline: nothing goes
        self.assertEqual(self.sent, [])
        self.tick(SUBMIT_RETRY_S)                             # the newer one's
        self.assertEqual(self.sent, [1])

    def test_a_stopping_or_replaced_occupant_is_never_sent_an_enter(self):
        self.ref.stopping = True
        self.tick(SUBMIT_FAIL_S + SUBMIT_RETRY_S)
        self.assertEqual((self.sent, self.events("wake_not_submitted")), ([], []))
        self.ref.stopping, self.ref.session_id = False, "another"
        self.tick(SUBMIT_FAIL_S + SUBMIT_RETRY_S)
        self.assertEqual((self.sent, self.events("wake_not_submitted")), ([], []))

    def test_a_refused_enter_is_said_as_refused(self):
        def refuse(h):
            raise AdapterError("pane gone")
        self.a.submit = refuse
        self.tick(SUBMIT_RETRY_S)
        self.tick(SUBMIT_FAIL_S)
        self.assertEqual(self.events("wake_not_submitted"), [])        # retry_refused waits for the same deadline
        self.tick(WAKE_ALARM_S - SUBMIT_RETRY_S - SUBMIT_FAIL_S)
        (e,) = self.events("wake_not_submitted")
        self.assertIn("the retry Enter was refused (pane gone)", e["body"])
        self.assertEqual(e["meta"]["snapshot"]["reason"], "retry_refused")

    def test_a_timed_out_write_arms_the_check_but_a_lock_refusal_does_not(self):
        self.ref.wake_check = None

        def timed_out(h, text):
            raise AdapterError("did not answer") from shim.ShimTimeout("did not answer within 5.0s")
        real, self.a.deliver = self.a.deliver, timed_out
        echo = self.occ.deliver("x1", self.WAKE)
        self.assertIn("maybe_typed", echo)                    # answered, not raised: the Waker will not type this mail again
        late = self.ref.wake_check
        self.assertIsNotNone(late)                            # the pane's thread may still write it
        def locked(h, text):
            raise AdapterError("has not answered its last request yet") from shim.ShimError("locked")
        self.a.deliver = locked
        with self.assertRaises(AdapterError):
            self.wake()
        self.assertIs(self.ref.wake_check, late)              # nothing was typed: the slot is untouched
        self.a.deliver = real
        self.tick(SUBMIT_RETRY_S)
        self.assertEqual(self.sent, [1])

    def test_a_definitive_refusal_arms_nothing_and_still_raises_for_the_waker_to_retry(self):
        self.ref.wake_check = None

        def refused(h, text):
            raise AdapterError("chair is not listening")
        self.a.deliver = refused
        with self.assertRaises(AdapterError):
            self.wake()
        self.assertIsNone(self.ref.wake_check)

    def test_the_real_waker_pass_never_types_a_timed_out_mail_again_and_later_mail_still_wakes(self):
        """The Waker records `woke` only when its inject returns, so a raise would retype the mail once the pane's lock clears.
        timeout -> lock-refused NEW mail -> late transcript progress -> next pass: no replay of the first, the second wakes."""
        calls = []

        def deliver(h, text):
            calls.append(text)
            if len(calls) == 1:
                raise AdapterError("did not answer") from shim.ShimTimeout("did not answer within 5.0s")
            if len(calls) == 2:
                raise AdapterError("has not answered its last request yet") from shim.ShimError("locked")
            return {"ok": 1}
        self.a.deliver = deliver
        waker = Waker(lambda address, text: self.occ.deliver(address, text))

        def passed():
            return waker.pass_(self.store, self.log, "x1", ARC, idle=True, since=NO_CUTOFF)
        first = db.record(self.log, self.store, frm="jake", to=["x1"], kind="say", arc=ARC, body="one")
        passed()                                              # times out: answered as maybe-typed, woke recorded
        slot = self.ref.wake_check
        self.assertIsNotNone(slot)
        passed()                                              # nothing new: nothing typed
        self.assertEqual(len(calls), 1)
        second = db.record(self.log, self.store, frm="jake", to=["x1"], kind="say", arc=ARC, body="two")
        with self.assertRaises(AdapterError):
            passed()                                          # the lock refusal typed nothing and keeps the slot
        self.assertIs(self.ref.wake_check, slot)
        path = pathlib.Path(slot["path"])                     # the late write lands: the pane shows input progress
        path.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        path.write_text(json.dumps({"type": "user", "promptSource": "typed", "message": {"content": self.WAKE}}) + "\n")
        self.occ._check_wake_submitted("x1")
        self.assertIsNone(self.ref.wake_check)
        passed()                                              # the refused mail wakes now; the first is not typed again
        self.assertEqual(len(calls), 3)
        self.assertEqual([e["refs"] for e in self.store.bucket(("event", "woke"))], [[first["id"]], [second["id"]]])

    def busy_lock(self, free_after):
        """submit refused on the pane's lock (ShimBusy: nothing sent) `free_after` times, then the Enter goes."""
        calls = []

        def submit(h):
            calls.append(1)
            if len(calls) <= free_after:
                raise AdapterError("has not answered its last request yet") from shim.ShimBusy("locked")
            self.sent.append(h.generation)
            return {"bytes": 1}
        self.a.submit = submit
        return calls

    def test_an_enter_refused_on_the_pane_lock_is_not_the_attempt_and_goes_once_when_the_lock_frees(self):
        calls = self.busy_lock(free_after=2)
        self.tick(SUBMIT_RETRY_S)
        self.tick(1)
        self.assertEqual((len(calls), self.sent, self.events("wake_not_submitted")), (2, [], []))
        self.tick(1)
        self.assertEqual((len(calls), self.sent), (3, [1]))                  # the third try reached the pane: the one Enter
        self.assertEqual(len(self.events("wake_enter_retry")), 1)
        self.assertEqual(self.events("wake_enter_failed"), [])               # a lock refusal is no refusal of the Enter
        self.tick(WAKE_ALARM_S)
        self.assertEqual(len(self.events("wake_not_submitted")), 1)          # the ordinary alarm, from the Enter that went
        self.tick(SUBMIT_FAIL_S)
        self.assertEqual((len(calls), self.sent), (3, [1]))

    def test_a_lock_held_to_the_fixed_deadline_alarms_once_and_never_resets_it(self):
        calls = self.busy_lock(free_after=10 ** 6)
        for _ in range(SUBMIT_RETRY_S + SUBMIT_FAIL_S - 1):                  # one try a second until the second before the deadline
            self.tick(1)
        tried = len(calls)
        self.assertEqual((self.sent, self.events("wake_not_submitted")), ([], []))
        self.tick(1)                                                          # at + RETRY + FAIL: the deadline, checked BEFORE a try
        (e,) = self.events("wake_not_submitted")
        self.assertIn("the pane's lock stayed held", e["body"])
        self.assertEqual(e["meta"]["snapshot"]["reason"], "lock_held")
        self.assertEqual((len(calls), self.sent, self.ref.wake_check), (tried, [], None))
        self.tick(SUBMIT_FAIL_S * 3)
        self.assertEqual((len(calls), len(self.events("wake_not_submitted"))), (tried, 1))

    def test_an_enter_that_may_have_reached_the_pane_spends_the_attempt(self):
        calls = []

        def submit(h):
            calls.append(1)
            raise AdapterError("did not answer") from shim.ShimTimeout("did not answer within 5.0s")
        self.a.submit = submit
        self.to_alarm()
        self.assertEqual(len(calls), 1)                                       # never a second Enter
        (e,) = self.events("wake_not_submitted")
        self.assertIn("the retry Enter was refused", e["body"])

    def test_a_vendor_with_no_bare_enter_arms_nothing(self):
        self.ref.wake_check = None
        self.a.submit = None
        self.wake()
        self.assertIsNone(self.ref.wake_check)

    def test_a_stuck_oc_chair_alerts_the_owner_and_any_other_chair_its_own_rooms_oc(self):
        def conf(**roles):
            return roomconfig.RoomConfig(chairs={k: roomconfig.Chair("claude", roles=r, arc=ARC) for k, r in roles.items()})
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(conf(x1=("OC",), o2=("OC",))))
        self.occ._wake_not_submitted("x1", self.ref, "current", "why")
        roomconfig.freeze(conf(x1=("ENG",), o2=("OC",)))
        self.occ._wake_not_submitted("x1", self.ref, "current", "why")
        first, second = self.events("wake_not_submitted")
        self.assertEqual((first["to"], second["to"]), (["jake"], ["o2"]))


class Restart(Rig):
    def test_i_a_restart_during_candidacy_keeps_the_old_occupant_and_revokes_the_candidate(self):
        self.hand_off()
        token = self.chairs.mint("x1", 2)
        self.occ = self.make_occupancy()
        self.occ.restore()
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "candidate")), (1, None))
        self.assertFalse(self.chairs.verify("x1", token))


class Recovery(Rig):
    """Handoff recovery (oc g61 room:43474, amended 43519, on cxc2 43446/43498): a handoff candidate with no boot ack at
    not_going's timer is failed and stopped. Its request takes ONE fresh candidate, only after that stop is PROVEN for
    that exact generation. A second failure, an unproven stop or a restart that cannot prove it: failed, the OC holders
    told, one A1 on the owner's Desk. g60 (9-26) is the shape: up, idle, ignited, and never acked."""

    def g60(self):
        """g2 hangs unacked past the timer; -> the request id."""
        rid, _, _ = self.hand_off()
        self.now[0] += NOT_GOING_S + 1
        self.occ._watch_boot("x1")
        return rid

    def reopen(self):
        self.reqs = Requests(self.room, self.occ, "http://o", path=self.dir / "requests.json",
                             docs=self.dir / "requests", chairs_root=self.dir / "chairs", clock=lambda: self.now[0])
        self.reqs.restore()

    def test_g60_is_failed_stopped_and_one_fresh_candidate_starts(self):
        rid = self.g60()
        g2 = self.a.spawned[-1]
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        self.assertFalse(g2.alive, "the hung candidate was not stopped")
        self.assertEqual(self.events("occupant_candidate_failed")[-1]["meta"]["why"], "no boot ack in 5 min")
        self.assertTrue(self.events("occupant_stopped")[-1]["meta"]["stop"]["proven"])
        alarm = self.events("not_going")
        self.assertEqual([(e["kind"], sorted(e["to"])) for e in alarm], [("say", ["o2", "x1"])])    # OC only, no owner
        self.reqs.pass_()
        r = self.reqs.get(rid)
        self.assertEqual((r["state"], r["attempt"], r["retry_of"]), ("pending", 2, 2))
        self.reqs.pass_()
        self.assertEqual((self.state(rid), self.occ.ref("x1", "candidate").generation), ("starting", 3))
        self.assertEqual(len(self.a.spawned), 3)                     # g1, g2, and exactly one fresh g3
        self.assertEqual(self.occ.generation("x1"), 1)               # the predecessor still holds the chair
        self.assertEqual(self.events("handoff_failed"), [])

    def test_a_candidates_terminal_vendor_error_takes_the_one_fresh_retry(self):
        """orch#42 (qc_a g10, 10-19): the vendor error used to leave the candidate booting and its request starting forever."""
        rid, _, _ = self.hand_off()
        failure = {"turn": {"id": "first", "status": "failed", "error": {"message": "Selected model is at capacity"}}}
        for ev in codex.room_events("x1", "turn/completed", failure, 2):
            self.occ.boot_vendor_error("x1", 2, ev["meta"])
        self.reqs.pass_()
        r = self.reqs.get(rid)
        self.assertEqual((r["state"], r["attempt"]), ("pending", 2))
        self.reqs.pass_()
        self.assertEqual((self.state(rid), self.occ.ref("x1", "candidate").generation), ("starting", 3))

    def test_a_second_failure_fails_the_request_with_one_say_to_oc_and_no_a1(self):
        rid = self.g60()
        self.reqs.pass_()
        self.reqs.pass_()                                            # g3 up
        self.now[0] += NOT_GOING_S + 1
        self.occ._watch_boot("x1")
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "failed")
        self.assertEqual(len(self.a.spawned), 3, "a second failure spawned again")
        final = self.events("handoff_failed")
        self.assertEqual([(e["kind"], e["to"]) for e in final], [("say", ["o2", "x1"])])
        self.assertIn("g2, g3", final[0]["body"])
        self.assertEqual([e for e in self.events("handoff_recovery") if "failed" in e["body"]], [])   # the one say is the final

    def test_an_unproven_stop_never_respawns(self):
        def refuse(h, others=()):
            raise AdapterError("the pane would not prove its stop")
        self.a.stop = refuse
        rid = self.g60()
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "failed")
        self.assertIn("not proven", self.reqs.get(rid)["why"])
        self.assertEqual(len(self.a.spawned), 2)
        self.assertEqual(len(self.events("handoff_failed")), 1)

    def test_a_restart_before_the_stop_is_proven_does_not_respawn(self):
        held = []
        self.occ.stopper = held.append                               # the stop has not run when the daemon dies
        rid = self.g60()
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "recovering")
        self.reopen()
        self.assertEqual(self.state(rid), "failed")
        self.assertIn("before generation 2's stop was proven", self.reqs.get(rid)["why"])
        self.reqs.pass_()
        self.assertEqual(len(self.a.spawned), 2)

    def test_a_restart_after_the_retry_was_used_does_not_respawn(self):
        rid = self.g60()
        self.reqs.pass_()
        self.reqs.pass_()                                            # attempt 2 is starting
        self.reopen()
        self.assertEqual(self.state(rid), "failed")
        self.assertIn("during its one retry", self.reqs.get(rid)["why"])
        self.reqs.pass_()
        self.assertEqual(len(self.a.spawned), 3)
        self.assertEqual(len(self.events("handoff_failed")), 1)

    def test_a_restart_after_a_proven_stop_still_takes_the_one_retry(self):
        """The lineage proves the stop and the retry is unused, so it starts (oc g61 43519 #2)."""
        rid = self.g60()
        self.reqs.pass_()                                            # pending, attempt 2, from_row past the lineage
        self.reopen()
        r = self.reqs.get(rid)
        self.assertEqual((r["state"], r["attempt"]), ("pending", 2))
        self.reqs.pass_()
        self.assertEqual((self.state(rid), len(self.a.spawned)), ("starting", 3))


if __name__ == "__main__":
    import unittest
    unittest.main()
