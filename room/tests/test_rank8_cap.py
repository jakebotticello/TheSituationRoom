"""P55-3 rank 8, slice A: `approval_pending` is a capped kind (eviction.CAPPED) and a chair's own `mediated` row passes the
eviction guard. A permission call's record is its approval_calls row, so an old, still-open one resolves after its event
dict has left the Store's memory. Every approval test first proves the dict is gone.

    python -m unittest room.tests.test_rank8_cap
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import codex, db, eviction, mcp, seats
from room.store import Store, StoreError
from room.tests.test_approval_overrule import OverruleRig
from room.tests.test_slice3 import ARC

PENDING, MEDIATED = ("event", "approval_pending"), ("event", "mediated")


def capped(store, log):
    """The daemon's own registration with a cap of one, so the second row of a kind pushes the first out."""
    with mock.patch.multiple(eviction, CAP=1, HYSTERESIS=0), mock.patch("room.steward.is_steward_room", return_value=False):
        eviction.register(store, log)
    eviction.settle(store)


class Evicted(OverruleRig):
    def setUp(self):
        super().setUp()
        capped(self.store, self.log)

    def push_out(self, pending):
        """One newer denied call, after which `pending`'s dict is no longer in memory."""
        self.decide({**self.payload, "tool_name": "AskUserQuestion", "tool_input": {"questions": ["a newer call"]},
                     "tool_use_id": "newer"})
        self.assertNotIn(pending, self.store.events)

    def state(self, pending):
        return self.room.log.approval_read("SELECT state FROM approval_calls WHERE id=?", (pending,))[0][0]


class HeldCall(Evicted):
    def setUp(self):
        super().setUp()
        self.payload.update(tool_name="Write", tool_input={"file_path": self.outside, "content": "pending"})
        self.a._target = lambda chair, verdict: "oc"

    def held(self, act):
        """A real held call; `act(pending)` runs during the hold, once the call's event dict has left memory."""
        seen = []

        def during():
            pending = self.target(pending=True)
            self.push_out(pending)
            seen.append(pending)
            act(pending)

        self.ft.actions = [during]
        out = self.decide()
        self.assertEqual(len(seen), 1, "the hold never ran the action")
        return out, seen[0]

    def test_an_overrule_releases_the_original_call(self):
        listed = []

        def click(pending):
            listed.extend((v["approval"], v["state"]) for v in self.lists()["approvals"])
            self.assertEqual(self.issue(pending)["mode"], "held")

        out, pending = self.held(click)
        self.assertIn((pending, "pending"), listed)
        self.assertEqual((out["decision"], out["rung"]), ("allow", "Jake overrule"))

    def test_the_ocs_approve_resolves_it(self):
        out, pending = self.held(lambda _: self.answer("approve"))
        self.assertEqual((out["decision"], self.state(pending)), ("allow", "allowed"))

    def test_the_ocs_deny_resolves_it(self):
        out, pending = self.held(lambda _: self.answer("deny"))
        self.assertEqual((out["decision"], self.state(pending)), ("deny", "denied"))


class DeniedCall(Evicted):
    def denied(self):
        self.assertEqual(self.decide()["decision"], "deny")
        return self.target(pending=True), self.target()

    def test_a_flagged_deny_lists_issues_and_is_retried_once(self):
        pending, target = self.denied()
        self.flag(target)
        self.push_out(pending)
        self.assertIn(target, [v["approval"] for v in self.lists()["approvals"]])
        self.assertEqual(self.issue(target)["mode"], "retry")
        self.assertEqual(self.retry()["rung"], "Jake overrule")
        self.assertEqual(self.retry(tool_use_id="again")["decision"], "deny")

    def test_a_deny_can_still_be_dismissed(self):
        pending, target = self.denied()
        self.push_out(pending)
        sha = self.a.overrules.preview(target)["call_sha256"]
        out = self.a.overrules.dismiss({"approval": target, "call_sha256": sha}, principal="jake")
        self.assertEqual(out["state"], "dismissed")


class MediatedRows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)                     # registered first, so it runs after the log closes
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store, self.whole = Store(), Store()        # whole: the uncapped control, fed the same events in the same order
        capped(self.store, self.log)
        self.quiet = self.mediated("cx2", "quiet")
        self.old, self.middle, self.newest = (self.mediated("cx1", f"row{i}") for i in range(3))

    def record(self, chair, method, params):
        (kw,) = codex.room_events(chair, method, params, 1)
        ev = db.record(self.log, self.store, arc=ARC, **kw)
        self.whole.upsert_event(ev)
        return ev["id"]

    def mediated(self, chair, what):
        return self.record(chair, codex.MEDIATED,
                           {"kind": "shell", "decision": "accept", "targets": [what], "rungs": ["L1"], "itemId": what, "turnId": "t1"})

    def test_old_rows_leave_memory_and_each_chairs_newest_stays(self):
        self.assertEqual(list(self.store.events), [self.quiet, self.newest])
        with self.assertRaises(StoreError):
            self.store.bucket(MEDIATED)

    def test_old_rows_read_as_they_did_uncapped(self):
        self.assertEqual(self.store.get(self.old), self.whole.get(self.old))
        for args in ({}, {"since": 0}, {"q": "row0"}):
            with self.subTest(args=args):
                got, want = (mcp.log_page(store, args, ARC) for store in (self.store, self.whole))
                self.assertIn(self.old, [e["id"] for e in want["events"]])
                self.assertEqual((got["events"], got["cursor"]), (want["events"], want["cursor"]))
        newest = [seats._fold(store.all_events(), ARC)[0] for store in (self.store, self.whole)]
        self.assertEqual(newest[0], newest[1])

    def test_a_chairs_system_row_of_another_event_is_still_kept(self):
        eid = self.record("cx1", codex.DECLINED, {"method": "m", "why": "w", "turnId": "t1"})
        self.assertEqual(Store.evict_guard(self.store.get(eid), ("event", "declined")), "shape")


if __name__ == "__main__":
    unittest.main()
