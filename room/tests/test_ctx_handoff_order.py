"""oc#263: one Codex compaction orders one hand-off, once, even from a spaced vendor line.

    python -m unittest room.tests.test_ctx_handoff_order
"""
import json

from room import roomconfig
from room.tests.test_ctx_compaction import DONE, QUOTED, T1, Comp
from room.tests.test_ctx_limits import WINDOW

CX = roomconfig.parse('[chairs.cc5]\nvendor = "codex"\nroles = ["ENG"]\n')


class Order(Comp):
    def test_a_spaced_vendor_line_counts_too(self):
        spaced = json.dumps({"type": "compacted", "payload": {}}) + "\n"
        self.assertEqual(self.new_watch()._codex_comp(self.rollout(QUOTED, spaced), T1), 1)

    def test_one_compaction_orders_one_handoff_even_after_a_restart(self):
        r = self.row("cc5", "ENG", T1, 20, window=WINDOW)       # a Codex session id IS its thread id (codex.py:1316)
        r["vendor"] = "codex"
        r["context"]["rollout"] = self.rollout(DONE)
        for w in (self.new_watch(cfg=CX), self.new_watch(cfg=CX)):
            w.pass_([r])
        self.assertEqual(self.said(), [("cc5", "order", "cc_compactions"), ("oc", "say", "cc_compactions")])
