"""P55-21: the OC-only `claims` tool: list a chair's open batch claims, or release one by a recorded decision.
    python -m unittest room.tests.test_claims_tool
An open claim blocks the chair's new batches until a bound answer settles it or a recorded decision releases it (room/batches.py), and
`batches.release` had no caller. These tests pin that only the verified current OC calls it, that decided_by is never an argument, that a
release names one open claim of one chair on the OC's arc with a decision ref that is the OC's own note or the owner's message, and that every
other shape is refused by name and leaves the claim standing."""
import unittest
from unittest import mock

from room import batches, db, mcp
from room.occupancy import Principal
from room.store import Store
from room.tests import test_team_seat_op as base

ARC = "T_arc"
CHAIR = "cxc2"            # the fixtures' Codex seat
NATIVE = "native"


class ClaimsTool(base.TeamBase):
    def setUp(self):
        super().setUp()
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        self.room.seats = self.seats
        self.arc = self.room._arc("oc")                     # the OC's workspace arc (the fixtures' config), not the Room's own legacy default
        epoch = batches.fence(self.store, self.log, CHAIR, ARC, NATIVE)
        batches.enable(self.store, self.log, CHAIR, ARC, NATIVE, epoch)
        self.mail = db.record(self.log, self.store, frm="oc", to=[CHAIR], kind="order", arc=ARC, body="switch now")
        self.claim = batches.claim(self.store, self.log, CHAIR, ARC, 1.0, 1, "S1", NATIVE, epoch)
        self.batch = self.claim["batch_id"]
        self.note = self.record("oc", {"event": "note", "chair": "oc"}, "note: release it")

    def record(self, frm, meta, body="x", kind="system", arc=None):
        return db.record(self.log, self.store, frm=frm, to=["room"], kind=kind, arc=arc or self.arc, body=body, meta=meta)["id"]

    def call(self, who, args):
        return mcp.handle(self.room, who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "claims", "arguments": args}})["result"]

    def refused(self, who, args, word):
        r = self.call(who, args)
        self.assertTrue(r["isError"], r)
        self.assertIn(word, r["content"][0]["text"])
        self.assertEqual(self.opened(), [self.batch], "a refusal leaves the claim standing")
        self.assertEqual(self.released_events(), [])

    def opened(self):
        return [r["batch_id"] for r in batches.unresolved(self.store, CHAIR)]

    def released_events(self):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == "batch_released"]

    def release(self, **extra):
        return self.call("oc", {"op": "release", "chair": CHAIR, "batch_id": self.batch, "decision": self.note, **extra})

    def test_list_shows_the_open_claim_with_its_mail_ids(self):
        out = self.call("oc", {"op": "list", "chair": CHAIR})["structuredContent"]
        [row] = out["claims"]
        self.assertEqual((out["chair"], out["arc"]), (CHAIR, self.arc))
        self.assertEqual((row["batch_id"], row["claim_id"], row["stage"], row["bound"], row["ids"]),
                         (self.batch, self.claim["claim_id"], "claimed", False, [self.mail["id"]]))
        self.assertIsInstance(row["age_s"], int)

    def test_only_the_current_oc_uses_it_and_a_lease_does_not_cover_it(self):
        for who in ("cc1", "jake", CHAIR):
            self.refused(who, {"op": "list", "chair": CHAIR}, "holds no OC")
            self.refused(who, {"op": "release", "chair": CHAIR, "batch_id": self.batch, "decision": self.note}, "holds no OC")
        self.room.occupancy = None                      # no seating to consult: a predecessor's lease is denied by name
        with self.assertRaises(mcp.ToolError):
            self.room.call(Principal("oc", 3, "prev"), "claims", {"op": "list", "chair": CHAIR})

    def test_release_closes_exactly_that_claim_and_echoes_the_logged_event(self):
        out = self.release()["structuredContent"]
        [event] = self.released_events()
        self.assertEqual((out["released"], out["event"], out["decided_by"], out["batch_id"]), (True, event["id"], "oc", self.batch))
        self.assertEqual((event["meta"]["decided_by"], event["meta"]["decision"], event["meta"]["batch_id"]), ("oc", self.note, self.batch))
        self.assertEqual(self.opened(), [])
        self.assertEqual(self.call("oc", {"op": "list", "chair": CHAIR})["structuredContent"]["claims"], [])

    def test_a_say_or_answer_from_jake_on_this_arc_is_a_decision_too_but_the_caller_is_still_oc(self):
        out = self.release(decision=self.record("jake", {}, "release it", kind="say"))["structuredContent"]
        self.assertEqual((out["released"], out["decided_by"]), (True, "oc"))
        self.assertEqual(self.opened(), [])

    def test_an_answer_from_jake_on_this_arc_releases(self):
        out = self.release(decision=self.record("jake", {}, "approved", kind="answer"))["structuredContent"]
        self.assertTrue(out["released"])

    def test_jake_on_another_arc_or_of_another_kind_is_refused(self):
        elsewhere = self.record("jake", {}, "release it", kind="say", arc="other_arc")
        other_kind = self.record("jake", {}, "do it", kind="order")
        for bad in (elsewhere, other_kind):
            self.refused("oc", {"op": "release", "chair": CHAIR, "batch_id": self.batch, "decision": bad}, "decision is a room:N ref")

    def test_a_none_or_retire_note_decides_nothing(self):
        none = self.record("oc", {"event": "note", "chair": "oc", "none": True}, "note: no material change")
        retire = self.record("oc", {"event": "note", "chair": "oc", "retire": True}, "note: retired room:1")
        for bad in (none, retire):
            self.refused("oc", {"op": "release", "chair": CHAIR, "batch_id": self.batch, "decision": bad}, "decision is a room:N ref")

    def test_a_note_written_under_the_renamed_oc_id_counts(self):
        renamed = self.record("oc", {"event": "note", "chair": "stew"}, "note: release it")
        with mock.patch("room.roomconfig.canonical_chair", lambda c: "stew" if c in ("oc", "stew") else c):
            out = self.release(decision=renamed)["structuredContent"]
        self.assertTrue(out["released"])

    def test_decided_by_is_never_an_argument_and_an_unknown_key_is_refused_by_name(self):
        self.refused("oc", {"op": "release", "chair": CHAIR, "batch_id": self.batch, "decision": self.note, "decided_by": "jake"},
                     "does not take ['decided_by']")
        self.refused("oc", {"op": "list", "chair": CHAIR, "batch_id": self.batch}, "takes only ['chair']")
        self.refused("oc", {"op": "sweep", "chair": CHAIR}, "op is list or release")

    def test_a_closed_claim_a_second_release_and_a_wrong_batch_are_refused(self):
        self.refused("oc", {"op": "release", "chair": CHAIR, "batch_id": "room:999999", "decision": self.note}, "not an open claim")
        self.refused("oc", {"op": "release", "chair": CHAIR, "decision": self.note}, "not an open claim")      # no sweep
        self.release()
        for _ in range(2):
            r = self.release()
            self.assertTrue(r["isError"], r)
            self.assertIn("not an open claim", r["content"][0]["text"])
        self.assertEqual(len(self.released_events()), 1)

    def test_a_claim_of_another_chair_is_not_released_through_this_one(self):
        r = self.call("oc", {"op": "release", "chair": "cc1", "batch_id": self.batch, "decision": self.note})
        self.assertTrue(r["isError"], r)
        self.assertIn("not an open claim", r["content"][0]["text"])
        self.assertEqual(self.opened(), [self.batch])

    def test_a_chair_off_the_arc_or_unknown_is_refused(self):
        for chair in ("engi2", "nobody", 5, None):                       # engi2 is on PROJECT_B
            self.refused("oc", {"op": "list", "chair": chair}, "seat on your own arc")

    def test_a_bad_decision_is_refused_by_name(self):
        say = self.record("oc", {}, "a plain say", kind="say")
        others_note = self.record("cc1", {"event": "note", "chair": "cc1"}, "note: not mine")
        other_arc_note = self.record("oc", {"event": "note", "chair": "oc"}, "note: elsewhere", arc="other_arc")
        for bad in (None, "", "room:abc", "release it", "room:999999", say, others_note, other_arc_note, 7):
            self.refused("oc", {"op": "release", "chair": CHAIR, "batch_id": self.batch, "decision": bad}, "decision is a room:N ref")

    def test_the_tool_is_listed_with_its_two_ops(self):
        self.assertEqual(mcp.Room.TOOLS["claims"]["properties"]["op"]["enum"], ["list", "release"])
        self.assertEqual(mcp.Room.TOOLS["claims"]["required"], ["op", "chair"])
        self.assertIn("OC only", mcp.Room.TOOLS["claims"]["description"])


if __name__ == "__main__":
    unittest.main()
