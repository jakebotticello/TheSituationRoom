"""The owner's OC handoff hold: pending cancellation, explicit handoff and safety exit."""

import unittest
import threading

from room import handoff_override
from room.requests import Refused
from room.tests.test_requests import Rig


class Override(Rig):
    def setUp(self):
        super().setUp()
        ref = self.occ.ref("x1")                  # the fake adapter's real occupant: its session id is not a literal
        self.signals = {"generation": ref.generation, "session": ref.session_id, "turn": 50, "pct": 52,
                        "compactions": 0, "context_age": 0, "turn_fresh": True, "now": self.now[0]}
        self.reqs.status_of = lambda chair: dict(self.signals, now=self.now[0])

    def test_set_cancels_pending_self_in_same_record_and_blocks_new_self(self):
        self.busy()
        pending = self.reqs.file("x1", "self", self.doc())["request"]
        out = self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
        self.assertEqual(out["cancelled_requests"], [pending])
        self.assertEqual(self.reqs.get(pending)["state"], "cancelled")
        self.assertEqual(self.reqs.hold_for("x1")["until_turn"], 70)
        with self.assertRaisesRegex(Refused, "the owner is holding"):
            self.reqs.file("x1", "self", self.doc())
        self.busy("idle")
        self.reqs.pass_()
        self.assertEqual(self.reqs.get(pending)["state"], "cancelled")

    def test_cockpit_handoff_clears_the_hold_and_starts(self):
        self.reqs.set_hold("x1", until_pct=75, expires_at=self.now[0] + 3600)
        out = self.reqs.file("x1", "cockpit", self.doc())
        self.assertIsNone(self.reqs.hold_for("x1"))
        self.assertEqual(self.reqs.get(out["request"])["state"], "activated")

    def test_started_request_refuses_hold(self):
        out = self.reqs.file("x1", "self", self.doc())
        self.signals["generation"] = self.occ.ref("x1").generation
        self.signals["session"] = self.occ.ref("x1").session_id
        with self.assertRaisesRegex(Refused, "candidate already started|already started"):
            self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
        self.assertEqual(self.reqs.get(out["request"])["state"], "activated")

    def test_start_claim_winning_the_race_refuses_set(self):
        self.busy()
        rid = self.reqs.file("x1", "self", self.doc())["request"]
        self.busy("idle")
        starting = threading.Event()
        mark = self.reqs._mark

        def mark_and_signal(r, state, **fields):
            out = mark(r, state, **fields)
            if state == "starting":
                starting.set()
            return out

        self.reqs._mark = mark_and_signal
        with self.occ._chair("x1"):
            thread = threading.Thread(target=self.reqs.poke, args=("x1",))
            thread.start()
            self.assertTrue(starting.wait(3))
            with self.assertRaisesRegex(Refused, "already started"):
                self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.reqs.get(rid)["state"], "activated")

    def test_safety_ceiling_and_restart_record(self):
        self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
        fresh = self.make_requests()
        fresh.status_of = self.reqs.status_of
        self.assertEqual(fresh.hold_for("x1")["until_turn"], 70)
        self.signals["pct"] = handoff_override.SAFETY_PCT
        self.assertIsNone(fresh.hold_for("x1"))
        self.assertIsNone(self.reqs.hold_for("x1"))

    def test_each_vendor_has_its_own_ceiling_and_an_unknown_one_has_none(self):
        self.assertEqual(handoff_override.safety_pct("claude"), handoff_override.SAFETY_PCT)
        self.assertEqual(handoff_override.safety_pct("codex"), 85)
        self.assertIsNone(handoff_override.safety_pct("other"))

    def test_a_codex_hold_ends_at_the_codex_ceiling_not_the_claude_one(self):
        self.signals["safety"] = handoff_override.safety_pct("codex")
        self.signals["pct"] = 70
        self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)    # a turn target, so only the ceiling can end it
        self.signals["pct"] = 84
        self.assertEqual(self.reqs.hold_for("x1")["until_turn"], 70)
        self.signals["pct"] = 85                                   # under Claude's 90, at Codex's own hard stop
        self.assertIsNone(self.reqs.hold_for("x1"))

    def test_a_codex_target_above_its_ceiling_is_refused_by_the_ceiling_named(self):
        self.signals["safety"] = handoff_override.safety_pct("codex")
        with self.assertRaisesRegex(Refused, "stay below 85%"):
            self.reqs.set_hold("x1", until_pct=86, expires_at=self.now[0] + 3600)
        self.reqs.set_hold("x1", until_pct=84, expires_at=self.now[0] + 3600)

    def test_an_unusable_ceiling_refuses_and_ends_a_hold_never_looser(self):
        self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
        for bad in (None, "85", float("nan"), True):
            with self.subTest(safety=bad):
                self.signals["safety"] = bad
                with self.assertRaisesRegex(Refused, "safety ceiling unknown"):
                    self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
                self.assertIsNone(self.reqs.hold_for("x1"))
                self.signals.pop("safety")
                self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)

    def test_returned_hold_cannot_change_the_cached_or_durable_hold(self):
        self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
        returned = self.reqs.hold_for("x1")
        returned["until_turn"] = 999
        self.assertEqual(self.reqs.hold_for("x1")["until_turn"], 70)
        self.assertEqual(self.make_requests()._holds()["x1"]["until_turn"], 70)

    def test_first_compaction_and_stale_turn_end_hold(self):
        self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
        self.signals["compactions"] = 1
        self.assertIsNone(self.reqs.hold_for("x1"))
        self.signals["compactions"] = 0
        self.reqs.set_hold("x1", until_turn=70, expires_at=self.now[0] + 3600)
        self.signals["turn_fresh"] = False
        self.assertIsNone(self.reqs.hold_for("x1"))


if __name__ == "__main__":
    unittest.main()
