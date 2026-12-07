"""oc#263: a thread's compaction-seen fact only goes up and binds to the seat's own session.

    python -m unittest room.tests.test_ctx_thread_fact
"""
import os

from room import jsonstore
from room.tests.test_ctx_compaction import DONE, T1, T2, Comp


class Fact(Comp):
    def moved(self, tid):
        return self.rollout(name=f"rollout-2026-10-08T01-00-00-{tid}.jsonl")

    def test_a_seen_compaction_survives_a_restart_and_a_path_change(self):
        self.assertEqual(self.new_watch()._codex_comp(self.rollout(DONE), T1), 1)
        self.assertEqual(self.new_watch()._codex_comp(self.moved(T1), T1), 1)

    def test_a_seen_compaction_survives_an_unreadable_or_foreign_source(self):
        w = self.new_watch()
        p = self.rollout(DONE)
        self.assertEqual(w._codex_comp(p, T1), 1)
        os.remove(p)
        self.assertEqual(w._codex_comp(p, T1), 1)
        self.assertEqual(w._codex_comp(self.rollout(tid=T2), T1), 1)

    def test_none_seen_is_unknown_once_the_path_moves_or_the_rollout_is_foreign(self):
        w = self.new_watch()
        self.assertEqual(w._codex_comp(self.rollout(tid=T2), T2), 0)
        self.assertIsNone(w._codex_comp(self.moved(T2), T2))
        self.assertIsNone(w._codex_comp(self.rollout(DONE, tid=T2), T1))

    def test_compactions_of_picks_the_vendors_witness_for_the_sessions_own_evidence_only(self):
        w = self.new_watch()
        self.assertEqual(w.compactions_of("codex", {"rollout": self.rollout(DONE)}, None, T1), 1)
        self.assertIsNone(w.compactions_of("codex", {"rollout": self.rollout(DONE)}, None, T2))     # another thread's rollout
        self.assertIsNone(w.compactions_of("codex", {}, None, T2))                                   # no rollout: unknown
        self.comps["s-cc"] = 2
        self.assertEqual(w.compactions_of("claude", {}, str(self.dir), "s-cc"), 2)
        self.assertIsNone(w.compactions_of("claude", {}, None, "s-cc"))
        self.assertIsNone(w.compactions_of("other", {"rollout": self.rollout(DONE)}, str(self.dir), T1))

    def test_an_overlapping_writer_loses_neither_a_seen_fact_nor_an_unrelated_row(self):
        w = self.new_watch()
        p = self.rollout(tid=T1)

        def overlap(_rollout):                     # a second writer lands between this read and this write
            jsonstore.update(w.path, lambda d: d.update(_threads={T1: {"path": p, "seen": True, "sure": True}}))
            w._set_pending("seat", {"id": "r1"})
            self.assertTrue(w._fire("s-other", "k"))
            return 0
        w.rollouts = overlap
        self.assertEqual(w._codex_comp(p, T1), 1)                  # the seen fact the other writer recorded is kept
        data = jsonstore.load(w.path)
        self.assertTrue(data["_threads"][T1]["seen"])
        self.assertEqual(data["_handoffs"], {"seat": {"id": "r1"}})
        self.assertEqual(data["s-other"], ["k"])
        self.assertFalse(w._fire("s-other", "k"))                  # and once is still once
