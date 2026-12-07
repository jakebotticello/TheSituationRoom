"""The hard stop and the Desk's lease (owner room:43352, oc g61 room:43560, cxc2 room:43520; oc#182, note room:131904):
at a chair's hard stop in used tokens, or on a count the room cannot read once the occupant has booted, the chair's work
tools close and only say, note, handoff, inbox and ToolSearch stay open, at the hook and at the room's own tool dispatch
alike. Every chair has one; its numbers are the lowest across its roles' live limits. While OC is capped the Desk holds
OC's approvals, except a config-surface grant and the Desk's own asks, which are denied, as is everything once the Desk
is capped too.

    python -m unittest room.tests.test_occap
"""
import dataclasses
import json
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import config, context, rules, roomconfig
from room.approve import CAP_OPEN, CAP_WHY, NO_DECIDER, OC_CAP_WHY, Approvals, cap_input
from room.desk import APPROVAL
from room.mcp import CAPPED_SAY, ToolError
from room.tests.test_slice3 import ARC, FakeTime, LadderRig

ROOM = ('[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n\n'
        '[chairs.cc1]\nvendor = "claude"\nroles = ["ENG", "DESK"]\narc = "T_arc"\n\n'
        '[chairs.cc2]\nvendor = "claude"\nroles = ["ENG"]\narc = "T_arc"\n')
CAP = roomconfig.default_limits()["OC"]["hard"]
ENG_CAP = roomconfig.default_limits()["ENG"]["hard"]
WORK = (("Bash", {"command": "whoami"}), ("Edit", {"file_path": "x", "old_string": "a", "new_string": "b"}),
        ("Write", {"file_path": "x", "content": "y"}), ("mcp__room__answer", {"ref": "room:1", "disposition": "approve"}),
        ("mcp__room__board", {"op": "show"}))


class Rig(LadderRig):
    def setUp(self):
        super().setUp()
        self.chairs.mint("cc1")                             # the bridge is off by default: an ask reaches only a recipient the room itself holds
        self.chairs.mint("cc2")
        was = roomconfig.freeze(roomconfig.parse(ROOM))
        self.addCleanup(roomconfig.freeze, was)
        self.store.set_roster([{"instance": i, "arc": ARC, "status": "idle"} for i in ("oc", "cc1", "cc2")])
        self.up.up |= {"oc", "cc1", "cc2"}                  # room chairs that are up: only they can rule (R1)
        self.state = {"oc": {"session": "s-oc", "used": CAP - 1, "booted_s": 600}}

    def at(self, used, chair="oc", **kw):
        self.state[chair] = dict(self.state.get(chair) or {"session": f"s-{chair}", "booted_s": 600}, used=used, **kw)

    def dark_oc(self):
        """An OC whose count was never readable this session: "unknown", the one way the room still closes an OC."""
        self.state["oc"] = {"session": "s-dark", "used": None, "booted_s": 600}      # not s-oc: no cached good count to fall back on

    def limits(self, **roles):
        """The owner's live limits: role -> hard stop, the seam and handoff kept under it."""
        live = roomconfig.default_limits()
        for role, hard in roles.items():
            live[role] = {"seam": hard // 4, "handoff": hard // 2, "hard": hard}
        roomconfig.freeze(dataclasses.replace(roomconfig.current(), role_limits=live))

    def approvals(self, ft=None):
        ft = ft or FakeTime()
        a = Approvals(self.room, rules.Rules(config.RULES), workspace_of=lambda c: str(self.ws), clock=ft.clock,
                      sleep=ft.sleep, poll_s=1)
        a.cap_state = lambda chair: self.state.get(chair)
        self.room.desk_lease = a.desk_lease          # __main__ wires the same: the answer gate asks the Desk's lease
        return a

    def decide(self, a, chair, tool, ti=None, tu="t1"):
        return a.decide(chair, {"tool_name": tool, "tool_input": ti or {}, "tool_use_id": tu, "cwd": str(self.ws)})

    def events(self, name, **match):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == name
                and all((e.get("meta") or {}).get(k) == v for k, v in match.items())]


class Cap(Rig):
    def test_a_closed_oc_loses_its_work_tools_and_the_open_ones_stay_open(self):
        """An OC is closed only for an unreadable count; past its hard stop it keeps ruling (OcPastHard)."""
        self.dark_oc()
        a = self.approvals()
        for tool, ti in WORK:
            with self.subTest(tool=tool):
                out = self.decide(a, "oc", tool, ti)
                self.assertEqual((out["decision"], out["class"], out["reason"]), ("deny", "cap", OC_CAP_WHY), out)
        for tool in sorted(CAP_OPEN):
            with self.subTest(tool=tool):
                self.assertNotEqual(self.decide(a, "oc", tool, {"to": "room", "body": "x"})["class"], "cap")
        self.assertEqual(len(self.events("cap_unknown", chair="oc")), 1)     # told once per session, not per call

    def test_a_capped_oc_can_still_note(self):
        """note 73581: an OC's handoff needs a note from its generation, so a capped OC with none must be able to write
        one, or it can never hand off."""
        self.dark_oc()
        out = self.decide(self.approvals(), "oc", "mcp__room__note", {"none": True})
        self.assertEqual(out["decision"], "allow", out)

    def test_one_token_under_the_hard_stop_is_not_capped(self):
        a = self.approvals()
        for tool, ti in WORK:
            with self.subTest(tool=tool):
                self.assertNotEqual(self.decide(a, "oc", tool, ti)["class"], "cap")
        self.assertEqual(self.events("capped"), [])

    def test_every_chair_has_a_hard_stop_not_only_oc(self):
        """oc#182: ENG's is 550k; the reason names no lease an ENG cannot lend."""
        a = self.approvals()
        self.at(ENG_CAP - 1, "cc2")
        self.assertIsNone(a.capped("cc2"))
        self.at(ENG_CAP, "cc2")
        self.assertEqual(a.capped("cc2"), "hard")
        out = self.decide(a, "cc2", "Bash", {"command": "whoami"})
        self.assertEqual((out["decision"], out["reason"]), ("deny", CAP_WHY), out)

    def test_the_owners_live_limits_decide_and_a_multi_role_chair_takes_the_lowest(self):
        """oc room:131965: cc1 holds ENG first, so a lowered DESK hard stop must still close it."""
        a = self.approvals()
        self.at(300_000, "cc1")
        self.assertIsNone(a.capped("cc1"))
        self.limits(DESK=300_000)
        self.assertEqual(a.capped("cc1"), "hard")
        self.assertIsNone(a.capped("cc2"))                      # ENG alone keeps ENG's
        self.limits(OC=200_000)
        self.at(250_000)
        self.assertEqual(a.past_hard("oc"), "hard")

    def test_the_owners_valid_hold_lifts_the_hard_stop_then_it_resumes(self):
        self.at(CAP + 5)
        a = self.approvals()
        held = [True]
        a.hold_for = lambda chair: {"by": "jake"} if chair == "oc" and held[0] else None
        self.assertIsNone(a.past_hard("oc"))
        held[0] = False
        self.assertEqual(a.past_hard("oc"), "hard")

    def test_the_boundary_holds_under_concurrent_calls(self):
        for used, capped in ((ENG_CAP - 1, False), (ENG_CAP, True)):
            self.at(used, "cc2")
            a, outs = self.approvals(), []

            def call(i):
                outs.append(self.decide(a, "cc2", "Bash", {"command": "whoami"}, tu=f"t{used}-{i}"))
            threads = [threading.Thread(target=call, args=(i,)) for i in range(8)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            with self.subTest(used=used):
                self.assertEqual(len(outs), 8)
                self.assertEqual({o["class"] == "cap" for o in outs}, {capped})

    def test_an_unknown_count_fails_closed_once_booted_past_the_grace(self):
        a = self.approvals()
        g = config.CAP_GRACE_S
        for state, want in (({"used": None, "booted_s": g - 1}, None),       # a new occupant, not counted yet
                            ({"used": None, "booted_s": g}, "unknown"),
                            ({"used": 12, "booted_s": g + 600}, None)):
            self.state["oc"] = dict(state, session="s-oc")
            with self.subTest(state=state):
                self.assertEqual(a.capped("oc"), want)
        self.state.pop("oc")                                   # no booted occupant: a candidate meets its lease
        self.assertIsNone(a.capped("oc"))
        self.state["oc"] = {"session": "s-never", "used": None, "booted_s": g}      # a session with no good read yet
        for i in range(3):
            self.assertEqual(self.decide(a, "oc", "Bash", {"command": "whoami"}, tu=f"u{i}")["class"], "cap")
        self.assertEqual(len(self.events("cap_unknown", chair="oc")), 1)   # loud, once

    def test_a_chair_the_config_does_not_name_is_never_capped(self):
        self.state["zz"] = {"session": "s-zz", "used": CAP * 3, "booted_s": 600}
        self.assertIsNone(self.approvals().capped("zz"))


class Blip(Rig):
    """An unreadable count falls back to this session's last good one, for CAP_READ_STALE_S (oc g204 room:213101)."""
    def dark(self, **kw):
        self.state["oc"] = {"session": "s-oc", "used": None, "booted_s": 600, "cwd": "C:/w", "path": "C:/p.jsonl",
                            "error": "no assistant turn", **kw}

    def test_a_missed_sample_after_a_good_read_does_not_close_and_says_so_once(self):
        ft = FakeTime()
        a = self.approvals(ft)
        self.assertIsNone(a.capped("oc"))                          # a good read at t=0
        self.dark()
        for _ in range(3):
            ft.t += 2
            self.assertIsNone(a.capped("oc"))                      # repeated bad samples: still open
        flap = self.events("cap_flap", state="start")
        self.assertEqual(len(flap), 1)                             # one per episode, not one per approval
        m = flap[0]["meta"]
        self.assertEqual((m["error"], m["path"], m["cwd"], m["last_used"]), ("no assistant turn", "C:/p.jsonl", "C:/w", CAP - 1))
        self.at(CAP - 1)
        self.assertIsNone(a.capped("oc"))
        self.assertEqual(len(self.events("cap_flap", state="end")), 1)      # and once when it reads again
        self.assertEqual(self.events("capped") + self.events("cap_unknown"), [])

    def test_a_reading_that_stays_dark_closes_unknown_once_the_last_good_one_is_stale(self):
        ft = FakeTime()
        a = self.approvals(ft)
        a.capped("oc")
        self.dark()
        ft.t = config.CAP_READ_STALE_S - 1
        self.assertIsNone(a.capped("oc"))
        ft.t = config.CAP_READ_STALE_S
        self.assertEqual(a.capped("oc"), "unknown")

    def test_another_session_never_borrows_the_last_good_count(self):
        a = self.approvals()
        a.capped("oc")
        self.dark(session="s-new")                                 # a new or different session: nothing to fall back on
        self.assertEqual(a.capped("oc"), "unknown")
        self.dark(session=None)                                    # and a missing one
        self.assertEqual(a.capped("oc"), "unknown")

    def test_the_hard_stop_runs_on_the_cached_count(self):
        a = self.approvals()
        self.at(CAP)
        self.assertEqual(a.past_hard("oc"), "hard")
        self.dark()
        self.assertEqual(a.past_hard("oc"), "hard")                # a blip never lifts a chair that is past its stop

    def test_a_blip_inside_the_grace_of_a_new_session_still_waits_for_the_first_good_read(self):
        a = self.approvals()
        self.dark(booted_s=config.CAP_GRACE_S - 1)
        self.assertIsNone(a.capped("oc"))
        self.assertEqual(self.events("cap_flap"), [])              # nothing was held, so nothing to report


class Lease(Rig):
    def ask_to(self, a, chair="cc2"):
        return a._target(chair, {})

    def test_each_arcs_oc_cap_leases_only_that_arc(self):
        roomconfig.freeze(roomconfig.parse(ROOM + '[chairs.boc]\nvendor = "claude"\nroles = ["OC"]\narc = "B_arc"\n\n'
                                           '[chairs.beng]\nvendor = "claude"\nroles = ["ENG"]\narc = "B_arc"\n'))
        self.store.set_roster([*self.store.roster, {"instance": "boc", "arc": "B_arc", "status": "idle"}])
        self.up.up |= {"boc", "beng"}
        self.state["boc"] = {"session": "s-b", "used": 1, "booted_s": 600}
        self.dark_oc()
        a = self.approvals()
        self.assertEqual((self.ask_to(a), self.ask_to(a, "beng")), ("@DESK", "@OC"))
        self.at(1)
        self.state["boc"] = {"session": "s-b2", "used": None, "booted_s": 600}      # a new session: no cached count
        self.assertEqual(self.ask_to(a), "@OC")
        self.assertIs(self.ask_to(a, "beng"), NO_DECIDER)  # B_arc has no Desk; another arc never lends one.

    def test_the_desk_rules_OC_asks_while_OC_is_capped(self):
        self.dark_oc()

        def cc1_approves():
            ask = [e for e in self.log.since(0) if e.get("kind") == "ask" and e.get("from") == "cc2"][-1]
            self.room.call("cc1", "answer", {"ref": ask["id"], "disposition": "approve"})
        out = self.decide(self.approvals(FakeTime(on_sleep=cc1_approves)), "cc2", "Write",
                          {"file_path": self.outside, "content": "x"})
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L2 (@DESK)"), out)
        self.assertIn("cc1 approved", out["reason"])
        self.assertEqual(len(self.events("desk_lease", state="start")), 1)
        self.assertEqual([e for e in self.events("desk_lease") if e.get("kind") == "ask"], [])   # no ask on the owner's Desk
        start = self.events("desk_lease", state="start")[0]
        self.assertIn("an all-hands focus on a fix and new OC", start["body"])            # The owner's words, 43352

    def test_a_capped_desk_rules_nothing_so_OC_asks_have_no_decider(self):
        """oc#182: a capped Desk has no authority to lend; oc 214014: its new asks are denied, not sent to the owner."""
        self.dark_oc()
        self.at(ENG_CAP, "cc1")
        a = self.approvals()
        self.assertIs(self.ask_to(a), NO_DECIDER)
        self.assertIs(self.ask_to(a), NO_DECIDER)
        self.assertEqual(len(self.events("no_decider", state="start")), 1)       # told once per outage
        self.state["oc"] = {"session": "s-new", "used": 1, "booted_s": 5}        # a new OC boots
        self.assertEqual(self.ask_to(a), "@OC")
        self.assertEqual((len(self.events("no_decider", state="start")), len(self.events("no_decider", state="end"))), (1, 1))

    def test_a_new_OC_boot_ends_the_lease_and_OC_rules_again(self):
        self.dark_oc()
        a = self.approvals()
        self.assertEqual(self.ask_to(a), "@DESK")
        self.state["oc"] = {"session": "s-new", "used": 1, "booted_s": 5}
        self.assertEqual(self.ask_to(a), "@OC")
        self.assertFalse(a.desk_lease())
        self.assertEqual(len(self.events("desk_lease", state="end")), 1)

    def test_a_config_ask_and_the_desks_own_ask_have_no_decider(self):
        self.dark_oc()
        a = self.approvals()
        self.assertIs(a._target("cc2", {"class": "config surface"}), NO_DECIDER)       # oc#267: a plain ask, no grant dict
        self.assertIs(a._target("cc1", {}), NO_DECIDER)           # the Desk never rules on its own ask
        self.assertEqual(a._target("cc2", {}), "@DESK")
        self.assertEqual(self.events("no_decider"), [])           # a refused class under a working lease is no outage

    def test_the_desk_may_answer_an_OC_ask_only_while_the_lease_holds(self):
        """cc1#8: the answer gate and approve's counting share one predicate, so the Desk cannot record an answer the
        ladder would ignore, and an ask left open when the lease began is still answerable."""
        a = self.approvals()
        ask = self.room._ask("cc2", {"to": "@OC", "items": ["D1: allow Bash whoami?"]}, ask_type=APPROVAL)["id"]
        with self.assertRaises(ToolError) as e:                      # no lease: refused by name, nothing recorded
            self.room.call("cc1", "answer", {"ref": ask, "disposition": "approve"})
        self.assertIn("addressed to", str(e.exception))
        self.assertIsNone(a._answer(ask,"@OC", "cc2"))
        self.dark_oc()                                               # the lease begins with the ask still open
        self.room.call("cc1", "answer", {"ref": ask, "disposition": "approve"})
        self.assertEqual(a._answer(ask,"@OC", "cc2")[::2], ("approve", "cc1"))
        self.at(1)                                                   # a new OC boots: the lease ends
        self.assertIsNone(a._answer(ask,"@OC", "cc2"))

    def test_a_config_ask_is_never_the_desks_to_answer(self):
        """cc1#8: the ladder stamps config_grant (a flag since oc#267) in the ask's meta of a "config surface" ask, and the
        Desk's answer is refused and not counted."""
        a = self.approvals()
        self.dark_oc()
        ask = self.room._ask("cc2", {"to": "@OC", "items": ["D1: allow Edit rules.toml?"]}, ask_type=APPROVAL,
                             config_grant=True)["id"]
        self.assertTrue(self.room.store.events[ask]["meta"]["config_grant"])
        with self.assertRaises(ToolError):
            self.room.call("cc1", "answer", {"ref": ask, "disposition": "approve"})
        self.assertIsNone(a._answer(ask,"@OC", "cc2"))
        plain = self.room._ask("cc2", {"to": "@OC", "items": ["D1: allow Bash whoami?"]}, ask_type=APPROVAL)["id"]
        self.assertNotIn("config_grant", self.room.store.events[plain]["meta"])


class OcPastHard(Rig):
    """The owner 10-4 (oc g204 room:214319): "keeping a context starved OC is better than having no OC at all". The current OC
    keeps ruling past its hard stop until a successor is current; only a dark count (or a dead OC) closes it."""

    def setUp(self):
        super().setUp()
        self.at(CAP)
        self.a = self.approvals()
        self.room.capped, self.room.cap_why = self.a.capped, self.a.cap_why

    def test_the_raw_reading_says_hard_and_the_enforcement_does_not(self):
        self.assertEqual((self.a.past_hard("oc"), self.a.capped("oc"), self.a.oc_past_hard("oc")), ("hard", None, True))

    def test_its_work_tools_stay_open_it_is_told_once_and_no_lease_starts(self):
        for tool, ti in WORK:
            with self.subTest(tool=tool):
                self.assertNotEqual(self.decide(self.a, "oc", tool, ti)["class"], "cap")
        self.assertEqual(len(self.events("past_hard", chair="oc")), 1)
        self.assertEqual((self.events("capped"), self.events("desk_lease")), ([], []))
        self.assertFalse(self.a.desk_lease())

    def test_its_say_is_not_stamped_and_its_room_tools_run(self):
        self.room.call("oc", "say", {"to": "room", "body": "approved"})
        self.room.call("oc", "board", {"op": "show"})
        bodies = [e["body"] for e in self.log.since(0) if e.get("from") == "oc" and e.get("kind") == "say"]
        self.assertEqual(bodies, ["approved"])

    def test_an_answer_to_an_ask_is_accepted_and_the_ask_goes_to_oc_not_the_desk(self):
        ask = self.room._ask("cc2", {"to": "@OC", "items": ["D1: allow Bash whoami?"]}, ask_type=APPROVAL)["id"]
        self.room.call("oc", "answer", {"ref": ask, "disposition": "approve"})
        self.assertEqual(self.a._answer(ask,"@OC", "cc2")[::2], ("approve", "oc"))
        self.assertEqual(self.a._target("cc2", {}), "@OC")

    def test_a_dark_count_still_closes_an_oc_and_leases(self):
        self.dark_oc()
        self.assertEqual(self.a.capped("oc"), "unknown")
        self.assertTrue(self.a.desk_lease())

    def test_an_eng_past_its_hard_stop_still_closes(self):
        self.at(ENG_CAP, "cc2")
        self.assertEqual(self.a.capped("cc2"), "hard")
        for i in range(2):
            self.assertEqual(self.decide(self.a, "cc2", "Bash", {"command": "whoami"}, tu=f"e{i}")["class"], "cap")
        self.assertEqual(len(self.events("capped", chair="cc2")), 1)          # told once per session, not per call

    def test_a_lease_start_names_the_candidate_it_fell_beside(self):
        self.room.occupancy = types.SimpleNamespace(ref=lambda chair, role="current": (
            types.SimpleNamespace(generation=7) if role == "candidate" else None))
        self.dark_oc()
        self.assertTrue(self.a.desk_lease())
        self.assertEqual(self.events("desk_lease", state="start")[0]["meta"]["candidate"], {"oc": 7})


class Dispatch(Rig):
    """The room's own tool dispatch enforces the hard stop too (cc9#4): a Codex chair's room calls never meet the hook."""

    def setUp(self):
        super().setUp()
        a = self.approvals()
        self.room.capped, self.room.cap_why = a.capped, a.cap_why

    def test_a_capped_chairs_say_is_stamped_not_an_order(self):
        self.room.call("cc2", "say", {"to": "room", "body": "keep going"})
        self.at(ENG_CAP, "cc2")
        self.room.call("cc2", "say", {"to": "room", "body": "keep going"})
        bodies = [e["body"] for e in self.log.since(0) if e.get("from") == "cc2" and e.get("kind") == "say"]
        self.assertEqual(bodies, ["keep going", CAPPED_SAY + "keep going"])

    def test_a_capped_chairs_work_room_tools_are_refused_and_the_open_ones_run(self):
        self.room.call("cc2", "board", {"op": "show"})                      # under its hard stop: runs
        self.at(ENG_CAP, "cc2")
        with self.assertRaises(ToolError) as got:
            self.room.call("cc2", "board", {"op": "show"})
        self.assertEqual(str(got.exception), CAP_WHY)
        self.room.call("cc2", "say", {"to": "room", "body": "handing off"})
        self.room.call("cc2", "inbox", {})


def ref(session="s-oc", booted_at=None, since=0.0, booting=None):
    return types.SimpleNamespace(session_id=session, booted_at=booted_at, since=since, booting=booting)


class Input(Rig):
    """approve.cap_input, the one composition __main__ calls (occ room:44416)."""
    STARTED = 10_000.0

    def capped(self, st):
        self.state["oc"] = st
        return self.approvals().past_hard("oc")

    def test_a_restored_occupant_with_no_count_is_not_capped_within_the_grace_of_the_daemons_start(self):
        old = ref(since=self.STARTED - 7200)                          # restore(): the old spawn clock, no boot ack now
        g = config.CAP_GRACE_S
        self.assertIsNone(self.capped(cap_input(old, None, self.STARTED, self.STARTED + g - 1)))
        self.assertEqual(self.capped(cap_input(old, None, self.STARTED, self.STARTED + g)), "unknown")
        booted = ref(booted_at=self.STARTED + 100, since=self.STARTED - 7200)   # a boot ack in this run counts from it
        self.assertEqual(cap_input(booted, None, self.STARTED, self.STARTED + 130)["booted_s"], 30)

    def test_only_a_whole_count_is_a_count(self):
        now = self.STARTED + 600
        self.assertEqual(cap_input(ref(), {"used": CAP}, self.STARTED, now)["used"], CAP)
        self.assertEqual(self.capped(cap_input(ref(), {"used": CAP}, self.STARTED, now)), "hard")
        for ctx in ({"error": "no session"}, {"used": None}, {"used": "500000"}, None):
            with self.subTest(ctx=ctx):
                self.assertIsNone(cap_input(ref(), ctx, self.STARTED, now)["used"])
                self.assertEqual(self.capped(cap_input(ref(), ctx, self.STARTED, now)), "unknown")

    def test_a_frozen_statusline_cannot_hold_a_claude_chair_under_its_hard_stop(self):
        """cxqc room:133840: status.json can freeze below the hard stop while the chair works on, and context_of prefers it
        while its session matches. __main__ reads a Claude chair with no statusline handle, so its transcript counts."""
        now = self.STARTED + 600
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "status.json").write_text(json.dumps({"session_id": "s-oc", "context_window": {
                "context_window_size": 1_000_000, "used_percentage": 10}}), encoding="utf-8")
            t = pathlib.Path(tmp) / "t.jsonl"
            t.write_text(json.dumps({"type": "assistant", "timestamp": "2026-09-30T13:00:00Z", "message": {
                "model": "claude-opus-5-5", "usage": {"input_tokens": CAP, "cache_creation_input_tokens": 0,
                                                      "cache_read_input_tokens": 0}}}) + "\n", encoding="utf-8")
            row = {"vendor": "claude", "session_id": "s-oc", "cwd": tmp, "state": "occupied"}
            with mock.patch.object(context, "transcript_path", lambda cwd, sid: str(t)):
                frozen = context.context_of(row, {"dir": tmp}, now)
                own = context.context_of(row, None, now)
        self.assertEqual((frozen["source"], frozen["used"]), ("statusline", 100_000), "control: the handle reads the freeze")
        self.assertIsNone(self.capped(cap_input(ref(), frozen, self.STARTED, now)))
        self.assertEqual((own["source"], own["used"]), ("transcript", CAP))
        self.assertEqual(self.capped(cap_input(ref(), own, self.STARTED, now)), "hard")

    def test_a_booting_candidate_or_no_occupant_has_no_input(self):
        self.assertIsNone(cap_input(None, {"used": 1}, self.STARTED, self.STARTED))
        self.assertIsNone(cap_input(ref(booting={"path": "m"}), {"used": 1}, self.STARTED, self.STARTED))
        self.assertIsNone(cap_input(ref(session=None), {"used": 1}, self.STARTED, self.STARTED))

    def test_a_stop_on_an_unreadable_count_names_the_cwd_the_path_and_the_error(self):
        """oc#226: g202 was closed on "no token count" with no way to tell why. cap_input carries where the reader looked and
        what it said, and the one cap_unknown event and its body name them; the gate still fails closed."""
        with tempfile.TemporaryDirectory() as tmp:
            gone, empty = str(pathlib.Path(tmp) / "gone.jsonl"), pathlib.Path(tmp) / "empty.jsonl"
            empty.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n", encoding="utf-8")
            missing, noline = context.from_transcript(gone), context.from_transcript(str(empty))
        self.assertEqual((missing["path"], missing["error"]), (gone, f"transcript not found: {gone}"))
        self.assertIn(f"no assistant turn with usage in the last 512 KB of {empty}", noline["error"])
        self.assertEqual(noline["path"], str(empty))
        for ctx, cwd in ((missing, "C:\\work\\oc"), (noline, "C:\\work\\oc")):
            with self.subTest(error=ctx["error"]):
                self.state.clear()
                st = cap_input(ref(), ctx, self.STARTED, self.STARTED + 600, cwd)
                self.assertEqual((st["cwd"], st["path"], st["error"], st["used"]), (cwd, ctx["path"], ctx["error"], None))
                self.state["oc"] = st
                out = self.decide(self.approvals(), "oc", "Bash", {"command": "whoami"})
                self.assertEqual((out["decision"], out["class"]), ("deny", "cap"), "still fails closed")
                (ev,) = [e for e in self.events("cap_unknown", chair="oc") if e["meta"]["error"] == ctx["error"]]
                self.assertEqual((ev["meta"]["cwd"], ev["meta"]["path"]), (cwd, ctx["path"]))
                self.assertIn(cwd, ev["body"])
                self.assertIn(ctx["error"], ev["body"])


class Wired(unittest.TestCase):
    def test_the_daemon_wires_the_hard_stop(self):
        src = (pathlib.Path(config.__file__).parent / "runtime.py").read_text(encoding="utf-8")
        for part in ("approvals.cap_state = cap_state", "room.capped, room.cap_why = approvals.capped, approvals.cap_why",
                     'handle = None if vendor == "claude" else getattr(ref, "handle", None)',
                     'return cap_input(ref, context.context_of(row, handle, now), o._started, now, row["cwd"], vendor)'):
            self.assertIn(part, src)


if __name__ == "__main__":
    unittest.main()
