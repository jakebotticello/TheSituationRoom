"""U1 (audit 04_usage_review): a Codex chair turns each `thread/tokenUsage/updated` into usage-receipt rows (schema v1,
room/receipts.py): keyed by boot, epoch and update count, `total` read as cumulative, a drop recorded as a reset and never
subtracted, the same total twice kept, the turn marked inferred, a missing count left out, and an all-zero block with a
nonzero total flagged. The numbers are the repo's x1_rollout fixture (synthetic text, real-shaped token counts): total = running sum of lasts.

    python -m unittest room.tests.test_codex_receipts
"""
import pathlib
import tempfile
import unittest

from room import codex
from room.tests.test_codex import FleetWiring


def block(i, c, o, r=0, w=0):
    return {"inputTokens": i, "cachedInputTokens": c, "cacheWriteInputTokens": w, "outputTokens": o,
            "reasoningOutputTokens": r, "totalTokens": i + o}


def update(total, last, window=258400, **extra):
    return {"tokenUsage": {"total": total, "last": last, "modelContextWindow": window}, **extra}


class Rows(unittest.TestCase):
    def setUp(self):
        self.got, self.events = [], []
        self.chair = codex.CodexChair("x1", tempfile.gettempdir(), "u", "t", lambda *a, **k: None,
                                      on_event=lambda chair, method, params: self.events.append(method), validate=False)
        self.chair.thread_id = "thr-1"
        self.chair.on_usage = lambda thread, rows: self.got.append((thread, rows))

    def send(self, params):
        self.chair._notify("thread/tokenUsage/updated", params)
        return self.got[-1][1]

    def test_cached_input_is_taken_out_of_input_so_the_four_counts_sum_to_the_total(self):
        rows = self.send(update(block(30378, 9472, 159, 63), block(10556, 9472, 56, 43)))
        use = rows[-1]["usage"]
        self.assertEqual(use, {"input_tokens": 1084, "cache_read_input_tokens": 9472, "cache_creation_input_tokens": 0,
                               "output_tokens": 56})
        self.assertEqual(sum(use.values()), 10612)                     # the fixture's last total_tokens
        self.assertEqual(rows[-1]["total_tokens"], 30537)

    def test_the_first_update_leaves_a_measure_row_naming_the_params_it_came_with(self):
        first = self.send(update(block(9608, 0, 50), block(9608, 0, 50)))
        self.assertEqual([r["kind"] for r in first], ["measure", "step"])
        self.assertIn("tokenUsage", first[0]["reason"])
        self.assertIn("last,modelContextWindow,total", first[0]["reason"])
        self.assertEqual([r["kind"] for r in self.send(update(block(19822, 0, 103), block(10214, 0, 53)))], ["step"])

    def test_keys_carry_boot_epoch_and_count_and_the_same_total_twice_is_two_rows(self):
        a = self.send(update(block(9608, 0, 50), block(9608, 0, 50)))[-1]
        b = self.send(update(block(9608, 0, 50), block(0, 0, 0)))[-1]       # a zero-use update repeats the total
        self.assertEqual((a["epoch"], b["epoch"], a["total_tokens"], b["total_tokens"]), (0, 0, 9658, 9658))
        self.assertEqual(a["key"].rsplit(":", 2)[1:], ["0", "1"])
        self.assertEqual(b["key"].rsplit(":", 2)[1:], ["0", "2"])
        self.assertTrue(a["key"].startswith(f"codex:x1.thr-1:{self.chair._boot}:"))
        self.assertEqual(b["usage"]["output_tokens"], 0)                    # a real zero stays zero

    def test_a_resumed_occupant_of_the_same_thread_never_reuses_a_key(self):
        """Fable F1: epoch and count restart with each occupant, and the intake remembers keys for the daemon's life."""
        first = self.send(update(block(9608, 0, 50), block(9608, 0, 50)))
        resumed = codex.CodexChair("x1", tempfile.gettempdir(), "u", "t", lambda *a, **k: None, validate=False)
        resumed.thread_id, resumed.on_usage = "thr-1", lambda thread, rows: self.got.append((thread, rows))
        resumed._notify("thread/tokenUsage/updated", update(block(9608, 0, 50), block(9608, 0, 50)))
        again = self.got[-1][1]
        self.assertEqual({r["key"] for r in first} & {r["key"] for r in again}, set())

    def test_a_drop_in_total_is_a_reset_row_and_a_new_epoch_never_a_subtraction(self):
        self.send(update(block(30378, 0, 159), block(10556, 0, 56)))
        rows = self.send(update(block(5000, 0, 10), block(5000, 0, 10)))
        self.assertEqual([r["kind"] for r in rows], ["compact", "step"])
        self.assertEqual((rows[0]["reason"], rows[0]["epoch"], rows[0]["key"].rsplit(":", 2)[1:]), ("reset", 1, ["1", "0"]))
        self.assertEqual((rows[1]["epoch"], rows[1]["key"].rsplit(":", 2)[1:], rows[1]["total_tokens"]), (1, ["1", "1"], 5010))
        self.assertNotIn("usage", rows[0])

    def test_the_turn_is_inferred_from_the_active_turn_unless_the_notification_names_one(self):
        self.assertNotIn("turn_id", self.send(update(block(1, 0, 1), block(1, 0, 1)))[-1])   # no turn live: omitted
        self.chair.turn_id = "t-live"
        row = self.send(update(block(2, 0, 2), block(1, 0, 1)))[-1]
        self.assertEqual((row["turn_id"], row["turn_source"]), ("t-live", "inferred"))
        row = self.send(update(block(3, 0, 3), block(1, 0, 1), turnId="t-vendor"))[-1]
        self.assertEqual((row["turn_id"], row["turn_source"]), ("t-vendor", "vendor"))

    def test_a_count_the_vendor_did_not_send_is_left_out_not_written_as_zero(self):
        row = self.send({"tokenUsage": {"total": {"totalTokens": 5}, "last": {"inputTokens": 5, "totalTokens": 5}}})[-1]
        self.assertEqual(row["usage"], {"input_tokens": 5})
        self.assertNotIn("context_window", row)
        bare = self.send({"tokenUsage": {}})[-1]
        self.assertEqual({k for k in ("usage", "total_tokens") if k in bare}, set())

    ZEROS = {"inputTokens": 0, "cachedInputTokens": 0, "cacheWriteInputTokens": 0, "outputTokens": 0,
             "reasoningOutputTokens": 0, "totalTokens": 16903}        # the live 10-2 compaction row (qca_cx, room:165868)

    def test_all_zero_components_with_a_nonzero_total_are_unknown_and_a_real_zero_is_not_flagged(self):
        flagged = self.send(update(block(50836490, 49933312, 55103), self.ZEROS))[-1]
        self.assertEqual(flagged["reason"], "zero components with a nonzero total: unknown")
        self.assertEqual(flagged["usage"]["output_tokens"], 0)                # the raw counters are kept
        clean = self.send(update(block(0, 0, 0), block(0, 0, 0)))[-1]
        self.assertNotIn("reason", clean)

    def test_the_zero_row_is_labeled_compaction_only_when_a_compaction_was_announced(self):
        self.chair._notify("item/completed", {"item": {"type": "contextCompaction", "id": "i1"}})
        labeled = self.send(update(block(50836490, 49933312, 55103), self.ZEROS))[-1]
        self.assertTrue(labeled["reason"].endswith(": compaction"))
        again = self.send(update(block(50861263, 49945088, 55159), self.ZEROS))[-1]   # the label does not outlive its row
        self.assertTrue(again["reason"].endswith(": unknown"))

    def test_a_failing_sink_costs_a_named_event_never_the_notification(self):
        def boom(thread, rows):
            raise RuntimeError("disk full")
        self.chair.on_usage = boom
        self.chair._notify("thread/tokenUsage/updated", update(block(1, 0, 1), block(1, 0, 1)))
        self.assertIn("room/usageReceiptFailed", self.events)
        self.assertEqual(self.chair.usage["total"]["totalTokens"], 2)        # the live meter still updates

    def test_a_failed_intake_is_a_log_row_naming_the_error(self):
        """Fable F3: room_events had no entry for the method, so the failure left nothing in the log."""
        (row,) = codex.room_events("x1", "room/usageReceiptFailed", {"error": "RuntimeError: disk full"}, generation=2)
        self.assertEqual((row["frm"], row["to"], row["kind"]), ("x1", ["x1"], "system"))
        self.assertEqual((row["meta"]["event"], row["meta"]["error"], row["meta"]["generation"]),
                         ("usage_receipt_failed", "RuntimeError: disk full", 2))
        self.assertIn("not taken", row["body"])

    def test_with_no_sink_the_usage_field_still_updates_and_nothing_else_happens(self):
        self.chair.on_usage = None
        self.chair._notify("thread/tokenUsage/updated", update(block(1, 0, 1), block(1, 0, 1)))
        self.assertEqual((self.got, self.chair.usage["last"]["totalTokens"]), ([], 2))


class Wiring(unittest.TestCase):
    """The fleet hands every chair it spawns the room's intake, with the chair, the generation and a whole batch. The
    rig is FleetWiring's (a fleet over the fake app-server), borrowed without its tests."""
    setUp, tearDown, spawn = FleetWiring.setUp, FleetWiring.tearDown, FleetWiring.spawn

    def test_a_spawned_chair_posts_its_usage_batch_through_the_fleet_callback(self):
        taken = []
        self.fleet.receipt = lambda chair, generation, batch: taken.append((chair, generation, batch))
        self.spawn(g=3)
        self.made[0]._notify("thread/tokenUsage/updated", update(block(9608, 0, 50), block(9608, 0, 50)))
        chair, generation, batch = taken[0]
        self.assertEqual((chair, generation, batch["v"], batch["session_id"], batch["counts"]), ("x1", 3, 1, "thr-1", {}))
        self.assertEqual([r["kind"] for r in batch["rows"]], ["measure", "step"])

    def test_with_no_intake_a_spawned_chair_has_no_sink(self):
        self.spawn()
        self.assertIsNone(self.made[0].on_usage)


if __name__ == "__main__":
    unittest.main()
