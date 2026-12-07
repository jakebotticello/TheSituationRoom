"""U1: each reviewer model call leaves one usage-receipt row (schema v1): the model, the attempt, how long, and how it ended
(ok, quota, failed, timeout). Never tokens: the CLI runs with text output, so none reaches the room.

    python -m unittest room.tests.test_reviewer_receipts
"""
import subprocess
import time
import unittest
from unittest import mock

from room import config, reviewer
from room.tests.test_fable import Base


def run_of(*results):
    """A fake `run`: each call gives the next (rc, out, err), or raises it when it is an exception."""
    queue = list(results)

    def run(argv, timeout, data, cwd=None):
        got = queue.pop(0)
        if isinstance(got, Exception):
            raise got
        return got
    return run


class Attempts(unittest.TestCase):
    def setUp(self):
        self.rows = []
        patch = mock.patch.object(config, "FABLE_MODELS", ("m1", "m2"))
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, *results):
        return reviewer.call_model("p", run_of(*results), time.monotonic() + 60, self.rows.append, "abc123")

    def test_a_good_answer_is_one_ok_row_with_the_model_attempt_and_duration_and_no_tokens(self):
        self.assertEqual(self.call((0, "the review", "")), ("m1", "the review"))
        (row,) = self.rows
        self.assertEqual((row["kind"], row["source"], row["model"], row["index"], row["reason"]),
                         ("turn", "reviewer", "m1", 1, "ok"))
        self.assertEqual(sorted(set(row) - {"key", "ts", "duration_ms"}), ["index", "kind", "model", "reason", "source"])
        self.assertTrue(row["key"].startswith("reviewer:abc123:m1:1:") and row["duration_ms"] >= 0)

    def test_a_quota_wall_is_a_quota_row_then_the_next_model_is_attempt_two(self):
        wall = "Credit balance is too low"
        self.assertEqual(self.call((1, "", wall), (0, "ok text", "")), ("m2", "ok text"))
        self.assertEqual([(r["model"], r["index"], r["reason"]) for r in self.rows], [("m1", 1, "quota"), ("m2", 2, "ok")])
        self.assertEqual(len({r["key"] for r in self.rows}), 2)

    def test_any_other_failure_is_one_failed_row_and_no_second_model(self):
        self.assertEqual(self.call((1, "", "boom"))[0], None)
        self.assertEqual([(r["model"], r["reason"]) for r in self.rows], [("m1", "failed")])

    def test_a_timeout_is_a_timeout_row_and_still_raises(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.call(subprocess.TimeoutExpired("claude", 3))
        self.assertEqual([(r["model"], r["reason"]) for r in self.rows], [("m1", "timeout")])

    def test_with_no_receipt_the_call_behaves_as_before(self):
        self.assertEqual(reviewer.call_model("p", run_of((0, "x", "")), time.monotonic() + 60), ("m1", "x"))


class Carried(Base):
    """fable.carry hands the reviewer a receipt that lands in the room's real intake, and never lets it fail a review."""

    def logged(self):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "usage_receipt"]

    def test_a_review_leaves_a_usage_receipt_from_room_in_the_decisions_arc(self):
        out = self.carried()
        (ev,) = self.logged()
        (row,) = ev["meta"]["rows"]
        self.assertEqual((out["meta"]["status"], ev["meta"]["chair"], ev["arc"], ev["meta"]["generation"]),
                         ("reviewed", "room", "HARNESS_tsar", None))
        self.assertEqual((row["source"], row["kind"], row["reason"], row["model"]), ("reviewer", "turn", "ok", "fable"))
        self.assertTrue(ev["meta"]["session_id"].startswith("reviewer:"))

    def test_a_receipt_that_fails_is_named_in_errors_and_the_review_still_lands(self):
        with mock.patch.object(self.room.receipts, "take", side_effect=RuntimeError("intake down")):
            out = self.carried()
        self.assertEqual(out["meta"]["status"], "reviewed")
        self.assertIn("intake down", str(self.store.errors))


if __name__ == "__main__":
    unittest.main()
