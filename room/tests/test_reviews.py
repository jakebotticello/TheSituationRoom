"""The room's own review records: what is still due, replayed from the room's `review` events.

    python -m unittest room.tests.test_reviews
"""
import pathlib
import tempfile
import unittest

from room import reviews
from room.store import Store

ARC = "HARNESS_tsar"

A, B, C = ("a" * 64), ("b" * 64), ("c" * 64)


class RoomLifecycle(unittest.TestCase):
    """oc#72 (cxc2 room:21869, oc room:22847, 22926): the due list replayed from the room's own `review` events, written
    through the real MCP tool."""

    def setUp(self):
        from room import db, mcp
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store, self.mcp = Store(), mcp
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)

    def call(self, chair, **a):
        return self.room.call(chair, "review", a)

    def refused(self, chair, word, **a):
        with self.assertRaises(self.mcp.ToolError) as cm:
            self.call(chair, **a)
        self.assertIn(word, str(cm.exception))

    def card(self, arc=ARC):
        return reviews.project(self.store.all_events(), arc)

    def due(self, arc=ARC):
        return [(d["path"], d["sha"]) for d in self.card(arc)["due"]]

    def test_a_request_makes_due_and_a_matching_result_clears_it(self):
        self.call("cc6", op="request", review_id="r1", subject="oc#72", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual(self.due(), [("room/a.py", A)])
        self.assertEqual(self.card()["due"][0]["seat"], "cc6")
        self.call("cc6", op="result", review_id="r1", status="pass", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual(self.due(), [])

    def test_op_due_lists_the_due_rows_with_who_owes_them(self):
        asked = self.call("cc6", op="request", review_id="r1", subject="SOURCE f1", reviewer="cxc2",
                          paths=[{"path": "room/a.py", "sha": A}, {"path": "room/b.py", "sha": B}])
        out = self.call("cc1", op="due")
        self.assertEqual((out["arc"], out["due"]), (ARC, self.card()["due"]), "any chair reads exactly what is replayed")
        row = out["due"][0]
        self.assertEqual((row["review_id"], row["path"], row["sha"], row["seat"], row["reviewer"], row["subject"], row["request"]),
                         ("r1", "room/a.py", A, "cc6", "cxc2", "SOURCE f1", asked["id"]))
        self.call("cxc2", op="result", review_id="r1", status="pass", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual([d["path"] for d in self.call("cc1", op="due")["due"]], ["room/b.py"])
        self.refused("cc1", "review_id", op="due", review_id="r1")
        self.assertEqual(len([e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "review"]), 2,
                         "op due records nothing")

    def test_old_bytes_never_clear_new_ones_and_a_new_request_reopens(self):
        self.call("cc6", op="request", review_id="r1", paths=[{"path": "room/a.py", "sha": A}])
        self.call("cc6", op="request", review_id="r2", paths=[{"path": "room/a.py", "sha": B}])   # new bytes: reopened
        self.call("cc6", op="result", review_id="r1", status="pass", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual(self.due(), [("room/a.py", B)], "a result for older bytes leaves the newer ones due")
        self.call("cc6", op="result", review_id="r2", status="object", paths=[{"path": "room/a.py", "sha": B}])
        self.assertEqual(self.due(), [])
        self.call("cc6", op="request", review_id="r3", paths=[{"path": "room/a.py", "sha": C}])
        self.assertEqual(self.due(), [("room/a.py", C)], "a new request for new bytes reopens the work")

    def test_completion_is_per_member(self):
        """oc room:22926: a result ends only the (path, sha) members it echoes; the rest stay due."""
        self.call("cc6", op="request", review_id="r1",
                  paths=[{"path": "room/a.py", "sha": A}, {"path": "room/b.py", "sha": B}])
        self.call("cc6", op="result", review_id="r1", status="pass", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual(self.due(), [("room/b.py", B)])

    def test_a_result_the_request_did_not_name_or_never_requested_is_refused(self):
        self.call("cc6", op="request", review_id="r1", paths=[{"path": "room/a.py", "sha": A}])
        self.refused("cc6", "did not name", op="result", review_id="r1", status="pass",
                     paths=[{"path": "room/a.py", "sha": B}])
        self.refused("cc6", "did not name", op="result", review_id="r1", status="pass",
                     paths=[{"path": "room/z.py", "sha": A}])
        self.refused("cc6", "no review r9", op="result", review_id="r9", status="pass",
                     paths=[{"path": "room/a.py", "sha": A}])
        self.refused("cc6", "status", op="result", review_id="r1", status="ok", paths=[{"path": "room/a.py", "sha": A}])
        self.refused("cc6", "sha256", op="request", review_id="r2", paths=[{"path": "room/a.py", "sha": "abc"}])
        self.refused("cc6", "sha256", op="request", review_id="r2", paths=[{"path": "room/a.py", "sha": A + "\n"}])
        self.refused("cc6", "named twice", op="request", review_id="r2",
                     paths=[{"path": "room/a.py", "sha": A}, {"path": "room/./A.py", "sha": B}])
        self.refused("cc6", "review_id", op="request", review_id="r2\n", paths=[{"path": "room/a.py", "sha": A}])
        self.refused("cc6", "missing", op="result", review_id="r1", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual(self.due(), [("room/a.py", A)], "nothing refused reached the card")

    def test_another_review_of_the_same_bytes_cannot_clear_a_named_reviewers_work(self):
        """Fable on oc#72 (oc room:24716): due is per (review_id, path, sha). cc1's own request for the same bytes, and
        its own pass, leave r1's member open, so a.py stays due until cxc2, r1's named reviewer, posts."""
        self.call("cc6", op="request", review_id="r1", reviewer="cxc2", paths=[{"path": "room/a.py", "sha": A}])
        self.call("cc1", op="request", review_id="r2", paths=[{"path": "room/a.py", "sha": A}])
        self.call("cc1", op="result", review_id="r2", status="pass", paths=[{"path": "room/a.py", "sha": A}])
        card = self.card()
        self.assertEqual([(d["review_id"], d["sha"]) for d in card["due"]], [("r1", A)])
        self.assertEqual((card["due"][0]["seat"], card["due"][0]["reviewer"]), ("cc6", "cxc2"), "oc#72: the card can name who owes it")
        self.call("cxc2", op="result", review_id="r1", status="pass", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual(self.due(), [])

    def test_a_named_reviewer_is_the_only_chair_that_posts_its_result(self):
        """oc room:22926 (1): a named reviewer is authority, not display."""
        self.call("cc6", op="request", review_id="r1", reviewer="cxc2", paths=[{"path": "room/a.py", "sha": A}])
        self.refused("cc6", "only that chair", op="result", review_id="r1", status="pass",
                     paths=[{"path": "room/a.py", "sha": A}])
        self.call("cxc2", op="result", review_id="r1", status="pass", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual(self.due(), [])

    def test_a_review_id_is_immutable_and_an_exact_repeat_is_idempotent(self):
        """oc room:22926 (2)."""
        first = self.call("cc6", op="request", review_id="r1", subject="s", paths=[{"path": "room/a.py", "sha": A}])
        again = self.call("cc6", op="request", review_id="r1", subject="s", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual((again["id"], again.get("repeat")), (first["id"], True))
        n = len([e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "review"])
        self.assertEqual(n, 1, "the repeat recorded nothing")
        for changed in ({"subject": "t", "paths": [{"path": "room/a.py", "sha": A}]},
                        {"subject": "s", "paths": [{"path": "room/a.py", "sha": B}]},
                        {"subject": "s", "reviewer": "cxc2", "paths": [{"path": "room/a.py", "sha": A}]}):
            with self.subTest(changed=changed):
                self.refused("cc6", "immutable", op="request", review_id="r1", **changed)

    def test_arcs_are_isolated(self):
        self.call("cc6", op="request", review_id="r1", paths=[{"path": "room/a.py", "sha": A}])
        self.assertEqual(self.due("OTHER_arc"), [])
        self.assertEqual(len(self.due()), 1)

    def test_a_restart_replays_the_same_card(self):
        """The log is the only store: a fresh Store replayed from the same room.db projects the same card."""
        self.call("cc6", op="request", review_id="r1", paths=[{"path": "room/a.py", "sha": A},
                                                             {"path": "room/b.py", "sha": B}])
        self.call("cc6", op="result", review_id="r1", status="declined", paths=[{"path": "room/b.py", "sha": B}])
        before = self.card()
        fresh = Store()
        for ev in self.log.since(0):
            fresh.upsert_event(ev)
        self.assertEqual(reviews.project(fresh.all_events(), ARC), before)


class PhasesPublish(unittest.TestCase):
    def test_db_revision_and_export_status_refresh_without_file_hash(self):
        store = Store()
        sub = store.subscribe()
        token = {"version": 1, "cursor": 10, "export": {"status": "pending"}}
        store.set_phases(token)
        self.assertEqual(sub.get_nowait(), ("phases", token))
        store.set_phases(dict(token))
        self.assertTrue(sub.empty())
        completed = dict(token, export={"status": "complete"})
        store.set_phases(completed)
        self.assertEqual(sub.get_nowait(), ("phases", completed))

    def test_a_phase_ledger_change_is_published_and_an_unchanged_one_is_not(self):
        store = Store()
        sub = store.subscribe()
        store.set_phases(A)
        self.assertEqual(sub.get_nowait(), ("phases", {"sha256": A}))
        store.set_phases(A)
        self.assertTrue(sub.empty(), "unchanged: nothing sent")
        store.set_phases(B)
        self.assertEqual(sub.get_nowait(), ("phases", {"sha256": B}))


if __name__ == "__main__":
    unittest.main()
