"""The Validator, VAL (oc#102; owner room:44088, 44107, 44141; cxc2 room:44913; oc g63 room:45015, 45612): a rule's
`to = "@VAL"` sends a test run's ask to the VAL holder, whose answer decides it and OC's does not. With no VAL ready
(none seated, capped or booting) the run is denied at once and never asked of OC, with one line per outage to OC and the
Desk. VAL gets OC's cap and seam, never OC's lease, and its seat runs Sonnet 5 1M.

    python -m unittest room.tests.test_val
"""
import os
import pathlib
import subprocess
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import approve, config, mcp, models, roomconfig, rules, seatreg, seats
from room.approve import CAP_OPEN, VAL_ABSENT, VAL_ABSENT_DENY, VAL_CAP_WHY, Approvals
from room.tests.test_lifecycle import Rig as LifeRig
from room.tests.test_slice3 import ARC, FakeTime, LadderRig

ROOM = ('[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n\n'
        '[chairs.cc1]\nvendor = "claude"\nroles = ["ENG", "DESK"]\narc = "T_arc"\n\n'
        '[chairs.cc2]\nvendor = "claude"\nroles = ["ENG"]\narc = "T_arc"\n\n'
        '[chairs.val]\nvendor = "claude"\nroles = ["VAL"]\narc = "T_arc"\n[chairs.val.models]\nclaude = "claude-sonnet-5[1m]"\n')
# The live rows' shape (oc#102 item 3): the test run's @VAL escalate sits ABOVE the allow it would otherwise meet.
RULES = '''
[[rule]]
class = "test run"
tool = ["Bash"]
command = '^\\s*python\\s+-m\\s+unittest\\b'
disposition = "escalate"
to = "@VAL"
why = "a test run: the Validator decides it (oc#102)"

[[rule]]
class = "eng routine"
tool = ["Bash"]
command = '^\\s*python\\s+-m\\s+unittest\\b'
disposition = "allow"
why = "the allow a test ask is routed ahead of"
'''
TEST = {"command": "python -m unittest room.tests.test_val"}
CAP = roomconfig.default_limits()["VAL"]["hard"]


class Occupancy:
    """Who is up: chair -> its current occupant's `booting` (None once booted). Nobody is migrating."""
    def __init__(self):
        self.up = {}

    def ref(self, chair, role="current"):
        return types.SimpleNamespace(booting=self.up[chair]) if chair in self.up else None

    def state(self, chair):
        return "idle"

    def live(self, chair):
        return chair in self.up

    def migrating(self, chair):
        return False

    def say_allowed(self, who, to, body):
        return True

    def relay_seated(self, chair):
        return False                              # every chair here is a room chair: nothing crosses to the relay

    def room_owned(self, chair):
        return True

    def chair_lock(self, chair):
        return threading.RLock()


class Rig(LadderRig):
    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse(ROOM))
        self.addCleanup(roomconfig.freeze, was)
        self.store.set_roster([{"instance": i, "arc": ARC, "status": "idle"} for i in ("oc", "cc1", "cc2", "val")])
        self.room.occupancy = self.occ = Occupancy()
        self.occ.up = {"oc": None, "cc1": None, "cc2": None, "val": None}
        self.chairs.mint("val")             # P49-40b: bridge off, recipient must be a room chair
        self.state = {c: {"session": f"s-{c}", "used": 3, "booted_s": 600} for c in ("oc", "val")}
        self.rules_path = pathlib.Path(self._tmp.name) / "rules.toml"
        self.rules_path.write_text(RULES, encoding="utf-8")

    def approvals(self, ft=None):
        ft = ft or FakeTime()
        a = Approvals(self.room, rules.Rules(self.rules_path), workspace_of=lambda c: str(self.ws), clock=ft.clock,
                      sleep=ft.sleep, poll_s=1)
        a.cap_state = lambda chair: self.state.get(chair)
        return a

    def decide(self, a, chair="cc2", tool="Bash", ti=TEST, tu="t1"):
        return a.decide(chair, {"tool_name": tool, "tool_input": ti, "tool_use_id": tu, "cwd": str(self.ws)})

    def asks(self):
        return [e for e in self.log.since(0) if e.get("kind") == "ask"]

    def outages(self, state):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "val_absent"
                and e["meta"]["state"] == state]

    def answer(self, chair, word="approve"):
        def act():
            self.room.call(chair, "answer", {"ref": self.asks()[-1]["id"], "disposition": word, "body": "needed"})
        return act


class Route(Rig):
    def test_a_test_run_asks_VAL_ahead_of_the_allow_and_VALs_answer_decides_it(self):
        out = self.decide(self.approvals(FakeTime(on_sleep=self.answer("val"))))
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L2 (@VAL)"), out)
        self.assertIn("val approved", out["reason"])
        self.assertEqual(self.asks()[-1]["to"], ["@VAL"])
        denied = self.decide(self.approvals(FakeTime(on_sleep=self.answer("val", "deny"))), tu="t2")
        self.assertEqual((denied["decision"], denied["rung"]), ("deny", "L2 (@VAL)"), denied)

    def test_OCs_answer_does_not_decide_a_test_ask(self):
        refused = []

        def oc_answers():
            try:
                self.answer("oc")()
            except mcp.ToolError as e:
                refused.append(str(e))
        a = self.approvals(FakeTime(on_sleep=oc_answers))
        out = self.decide(a)
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L4"), out)      # OC's word was not VAL's
        self.assertIn("not to you", refused[0])                                     # nor is it recorded (QCA F1)
        self.assertIsNone(a._answer(self.asks()[-1]["id"], "@VAL", "cc2"))


class Reattach(Rig):
    """oc#176: a retry of an identical test-run ask joins its own ask, so VAL's grant that landed after the hold ran out
    is used, once, by the retry, and never by a call whose tree, command or chair differs."""

    def fingerprint(self, *values):
        return mock.patch.object(approve, "tree_fingerprint", side_effect=list(values))

    def decide(self, a, chair="cc2", tool="Bash", ti=TEST, tu="t1", generation=1, session=None):
        """A join needs a verified generation (REV room:195474), so these calls carry one."""
        payload = {"tool_name": tool, "tool_input": ti, "tool_use_id": tu, "cwd": str(self.ws)}
        if session is not None:
            payload["session_id"] = session
        return a.decide(chair, payload, generation=generation)

    def late(self, ask, word="approve"):
        self.room.call("val", "answer", {"ref": ask, "disposition": word, "body": "needed"})

    def test_a_late_grant_is_used_once_by_the_identical_retry(self):
        with self.fingerprint("fp", "fp", "fp"):
            a = self.approvals()
            first = self.decide(a)
            self.assertEqual((first["decision"], first["rung"]), ("deny", "L4"), first)    # no answer inside the hold
            self.late(first["ask"])
            second = self.decide(a, tu="t2")
            self.assertEqual((second["decision"], second["ask"]), ("allow", first["ask"]), second)
            self.assertEqual(len(self.asks()), 1)                                           # it joined, it did not re-ask
            third = self.decide(a, tu="t3")
            self.assertEqual((third["decision"], third["rung"]), ("deny", "L4"), third)    # the grant was spent once
            self.assertEqual(len(self.asks()), 2)

    def test_a_late_grant_still_joins_when_the_hot_events_no_longer_hold_the_ask(self):
        """The held ask is known to the Store whether or not its row is still hot: an evicted one is not gone."""
        class Evicted(dict):
            gone = None

            def __contains__(self, key):
                return key != self.gone and super().__contains__(key)
        with self.fingerprint("fp", "fp"):
            a = self.approvals()
            first = self.decide(a)
            self.late(first["ask"])
            self.room.store.events = Evicted(self.room.store.events)
            self.room.store.events.gone = first["ask"]
            second = self.decide(a, tu="t2")
        self.assertEqual((second["decision"], second["ask"], len(self.asks())), ("allow", first["ask"], 1), second)

    def test_a_retry_while_the_ask_is_still_open_does_not_raise_a_second_ask(self):
        with self.fingerprint("fp", "fp"):
            a = self.approvals()
            first = self.decide(a)
            second = self.decide(a, tu="t2")
        self.assertEqual((first["ask"], len(self.asks())), (second["ask"], 1))

    def test_a_tree_that_moved_a_different_command_or_chair_does_not_join(self):
        with self.fingerprint("fp1", "fp2"):                      # the files changed between the ask and the retry
            a = self.approvals()
            first = self.decide(a)
            self.late(first["ask"])
            moved = self.decide(a, tu="t2")
        self.assertEqual((moved["decision"], len(self.asks())), ("deny", 2))
        with self.fingerprint("fp", "fp", "fp"):
            a = self.approvals()
            base = len(self.asks())
            self.decide(a)
            self.decide(a, ti={"command": "python -m unittest room.tests.test_val room.tests.test_mcp"}, tu="t3")
            self.decide(a, chair="cc1", tu="t4")
        self.assertEqual(len(self.asks()), base + 3)

    def test_a_deferred_ask_cannot_be_answered_again_so_the_retry_raises_a_fresh_one(self):
        """Fable F1: the room refuses a second answer, so joining a deferred ask would only wait out the hold."""
        with self.fingerprint("fp", "fp"):
            a = self.approvals()
            first = self.decide(a)
            self.late(first["ask"], "deferred")
            second = self.decide(a, tu="t2")
        self.assertNotEqual(second["ask"], first["ask"])
        self.assertEqual(len(self.asks()), 2)

    def test_a_run_naming_a_gitignored_worktree_never_joins(self):
        """Fable F2: the cwd repo's status cannot see _scratch/wt, so a late grant could join edited files."""
        ti = {"command": "python -m unittest room.tests.test_val _scratch/wt/x"}
        with self.fingerprint("fp", "fp"):
            a = self.approvals()
            first = self.decide(a, ti=ti)
            self.late(first["ask"])
            self.decide(a, ti=ti, tu="t2")
        self.assertEqual(len(self.asks()), 2)

    def test_the_fingerprint_takes_no_index_lock_and_runs_no_fsmonitor(self):
        """Fable F3, F4: every git call is `--no-optional-locks -c core.fsmonitor=false`."""
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            return types.SimpleNamespace(stdout=b"/top\nabc\n" if "rev-parse" in cmd else b"")
        with mock.patch.object(approve.subprocess, "run", fake):
            self.assertIsNotNone(approve.tree_fingerprint("/x"))
        self.assertEqual(len(calls), 2)
        for cmd in calls:
            self.assertEqual(cmd[:4], ["git", "--no-optional-locks", "-c", "core.fsmonitor=false"])

    def test_no_fingerprint_means_no_join(self):
        with self.fingerprint(None, None):                        # git cannot say: today's behavior, a fresh ask each time
            a = self.approvals()
            self.decide(a)
            self.decide(a, tu="t2")
        self.assertEqual(len(self.asks()), 2)

    def test_no_verified_generation_means_no_join_and_a_bad_session_id_is_no_crash(self):
        """Fable F5: a successor must never join its predecessor's ask on a caller-supplied session; an unhashable
        session_id used to raise out of the key."""
        with self.fingerprint("fp", "fp", "fp", "fp"):
            a = self.approvals()
            self.decide(a, generation=None, session="s1")
            self.decide(a, generation=None, session="s1", tu="t2")
            self.assertEqual(len(self.asks()), 2)
            self.decide(a, session=["not", "hashable"], tu="t3")
            self.decide(a, session={"x": 1}, tu="t4")
        self.assertEqual(len(self.asks()), 3)           # t3 asked (a bad session counts as none); t4 has the same key and joined it

    def test_a_late_answer_is_read_however_long_after_the_ask(self):
        """Fable F3: no creation-time clock; the fingerprint and the open ask are the freshness."""
        ft = FakeTime()
        with self.fingerprint("fp", "fp"):
            a = self.approvals(ft)
            first = self.decide(a)
            ft.t += 10 * 3600
            self.late(first["ask"])
            second = self.decide(a, tu="t2")
        self.assertEqual((second["decision"], second["ask"], len(self.asks())), ("allow", first["ask"], 1))

    def test_one_answer_is_claimed_by_one_poller_and_only_for_its_own_ask(self):
        """Fable F2 and F4: a co-holder of the same ask gets no second use, and a stale poller never evicts a newer ask."""
        a = self.approvals()
        key = ("cc2", 1, None, "cwd", "exact", "fp")
        a._val_asks[key] = {"ask": "X"}
        self.assertTrue(a._claim(key, "X"))
        self.assertFalse(a._claim(key, "X"))                  # the co-holder reading the same answer
        a._val_asks[key] = {"ask": "Y"}
        self.assertFalse(a._claim(key, "X"))                  # a stale poller on the older ask
        self.assertEqual(a._val_asks[key]["ask"], "Y")        # and the newer ask's entry is still there

    def test_two_polls_of_one_approved_ask_allow_one_call(self):
        """Fable F2 through the ladder: the second decide to read the answer is denied, not allowed again."""
        with self.fingerprint("fp"):
            a = self.approvals(FakeTime(on_sleep=self.answer("val")))
            with mock.patch.object(a, "_claim", return_value=False):          # a co-holder took the answer first
                out = self.decide(a)
        self.assertEqual(out["decision"], "deny", out)
        self.assertIn("already in flight", out["reason"])

    def test_the_pending_map_is_bounded_by_count(self):
        with mock.patch.object(approve, "VAL_ASKS_MAX", 2), self.fingerprint("a", "b", "c"):
            a = self.approvals()
            for tu in ("t1", "t2", "t3"):
                self.decide(a, tu=tu)
        self.assertEqual(len(a._val_asks), 2)

    def test_the_tree_fingerprint_follows_an_edit_made_below_a_subdirectory_cwd(self):
        """Fable F1: status paths are repo-root relative; from a subdirectory they all missed and hashed as gone."""
        with tempfile.TemporaryDirectory() as d:
            sub = pathlib.Path(d) / "sub"
            sub.mkdir()
            (sub / "f.py").write_text("one\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q", d], check=True)
            subprocess.run(["git", "-C", d, "add", "."], check=True)
            subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                            "commit", "-q", "-m", "x"], check=True)
            (sub / "f.py").write_text("two\n", encoding="utf-8")
            dirty = approve.tree_fingerprint(str(sub))
            (sub / "f.py").write_text("three, longer\n", encoding="utf-8")       # still ` M`: only the bytes moved
            self.assertNotEqual(approve.tree_fingerprint(str(sub)), dirty)

    def test_the_tree_fingerprint_moves_with_a_changed_file_and_is_none_outside_git(self):
        with tempfile.TemporaryDirectory() as d:
            # The seam's TEMP lies inside the checkout (P23-265), so git would find that repo above `d`: a ceiling at d's parent
            # makes `d` the top of the search, as a temp dir outside any repo was.
            with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": pathlib.Path(d).parent.as_posix()}):
                self.assertIsNone(approve.tree_fingerprint(d))
            subprocess.run(["git", "init", "-q", d], check=True)
            subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                            "commit", "-q", "--allow-empty", "-m", "x"], check=True)
            clean = approve.tree_fingerprint(d)
            (pathlib.Path(d) / "f.py").write_text("one\n", encoding="utf-8")
            dirty = approve.tree_fingerprint(d)
            (pathlib.Path(d) / "f.py").write_text("longer text\n", encoding="utf-8")
            self.assertEqual(len({clean, dirty, approve.tree_fingerprint(d)}), 3)


class Absent(Rig):
    def test_no_authority_outage_and_recovery_stay_in_room_log_once(self):
        cfg = roomconfig.current()
        roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "cc2": cfg.chairs["cc2"], "val": cfg.chairs["val"],
            "other": roomconfig.Chair("claude", roles=("DESK",), arc="B_arc")}))
        del self.occ.up["val"]
        a = self.approvals()
        for tu in ("one", "repeat"):
            self.assertEqual(self.decide(a, tu=tu)["decision"], "deny")
        [start] = self.outages("start")
        self.assertEqual((start["to"], start["arc"], start["kind"]), (["room"], ARC, "system"))
        self.assertTrue(start["body"])
        self.assertEqual(self.asks(), [])
        self.occ.up["val"] = None
        self.assertEqual(a._target("cc2", {"to": "@VAL"}), "@VAL")
        self.assertEqual(a._target("cc2", {"to": "@VAL"}), "@VAL")
        [end] = self.outages("end")
        self.assertEqual((end["to"], end["arc"], end["kind"]), (["room"], ARC, "system"))
        self.assertEqual(len(self.outages("start")), 1)

    def test_no_VAL_denies_at_once_never_asks_OC_and_tells_OC_and_the_Desk_once_per_outage(self):
        del self.occ.up["val"]
        a = self.approvals()
        for tu in ("t1", "t2"):
            out = self.decide(a, tu=tu)
            self.assertEqual((out["decision"], out["rung"], out["reason"], out["ask"]),
                             ("deny", "L2 (@VAL)", VAL_ABSENT_DENY, None), out)
        self.assertEqual(self.asks(), [])                                          # nobody was asked, OC included
        start = self.outages("start")
        self.assertEqual(len(start), 1)
        self.assertEqual(start[0]["to"], ["oc", "cc1"])
        self.occ.up["val"] = None                                                  # a VAL boots
        self.assertEqual(a._target("cc2", {"to": "@VAL"}), "@VAL")
        self.assertEqual((len(self.outages("start")), len(self.outages("end"))), (1, 1))

    def test_a_booting_or_capped_VAL_is_no_VAL(self):
        a = self.approvals()
        self.occ.up["val"] = {"path": "manifest"}                                 # its occupant has not acked its boot
        self.assertIs(a._target("cc2", {"to": "@VAL"}), VAL_ABSENT)
        self.occ.up["val"] = None
        self.assertEqual(a._target("cc2", {"to": "@VAL"}), "@VAL")
        self.state["val"]["used"] = CAP
        self.assertIs(a._target("cc2", {"to": "@VAL"}), VAL_ABSENT)

    def test_VAL_does_not_rule_on_its_own_ask(self):
        self.assertIs(self.approvals()._target("val", {"to": "@VAL"}), VAL_ABSENT)


class Cap(Rig):
    def test_VAL_is_capped_like_OC_in_its_own_words_and_takes_no_lease(self):
        self.state["val"]["used"] = CAP
        a = self.approvals()
        out = self.decide(a, chair="val", ti={"command": "whoami"})
        self.assertEqual((out["decision"], out["class"], out["reason"]), ("deny", "cap", VAL_CAP_WHY), out)
        for tool in sorted(CAP_OPEN):
            with self.subTest(tool=tool):
                self.assertNotEqual(self.decide(a, chair="val", tool=tool, ti={"to": "room", "body": "x"})["class"],
                                    "cap")
        self.assertFalse(a.desk_lease())                                           # only a capped OC leases to the Desk
        self.assertEqual(a._target("cc2", {}), "@OC")


class Seat(unittest.TestCase):
    def test_a_VAL_chair_runs_sonnet_1m_and_OC_may_seat_one(self):
        cfg = roomconfig.parse(ROOM)
        self.assertEqual(cfg.holders("VAL", ARC), ("val",))
        self.assertEqual(cfg.profile_of("val"), models.Profile("claude-sonnet-5[1m]", 1_000_000))
        self.assertEqual(models.fallback("claude"), "claude-opus-5-5[1m]")           # the fallback is unchanged
        seatreg._authorize("oc", "val", ["VAL"], cfg, target_arc=cfg.arc_of("val"))                             # in MANAGED: raises if not
        self.assertEqual(seats.label_of(["VAL"]), "Validator")

    def test_a_rule_may_send_to_VAL_and_only_to_a_named_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "rules.toml"
            p.write_text(RULES, encoding="utf-8")
            self.assertEqual(rules.Rules(p).evaluate("Bash", TEST, tmp, tmp)["to"], "@VAL")
            p.write_text(RULES.replace('"@VAL"', '"@QC"'), encoding="utf-8")
            bad = rules.Rules(p)
            self.assertEqual(bad.evaluate("Bash", TEST, tmp, tmp)["disposition"], "escalate")
            self.assertIn("to must be @OC, @VAL, oc or jake", bad.error or "")


class Life(LifeRig):
    def test_VAL_takes_the_OC_path_and_OC_alone_snapshots_its_ledger(self):
        self.watch.cfg = roomconfig.parse(ROOM)
        shots = []
        self.watch.snapshot = lambda seat, sid, n: shots.append(seat)
        self.comps.update({"s-val": 1, "s-oc": 1})
        self.watch.pass_([self.row("val", "VAL", "s-val", 46), self.row("oc", "OC", "s-oc", 41)])   # past each handoff
        self.assertIn(("val", "order", "oc_hard"), self.said())
        self.assertEqual(shots, ["oc"])


if __name__ == "__main__":
    unittest.main()
