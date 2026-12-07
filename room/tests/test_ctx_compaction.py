"""oc#263: a Codex rollout's compactions are its parsed top-level `compacted` lines; unreadable is unknown.

    python -m unittest room.tests.test_ctx_compaction
"""
import json

from room.tests.test_lifecycle import Rig

T1, T2 = "01a11730-009e-7781-adb6-a79544bd6b83", "01a11730-009e-7781-adb6-a79544bd6b84"
COMPACT = {"separators": (",", ":")}                       # a rollout line is compact JSON, as the vendor writes it
DONE = json.dumps({"timestamp": "t", "type": "compacted", "payload": {}}, **COMPACT) + "\n"
QUOTED = json.dumps({"type": "response_item", "payload": {"text": '{"type":"compacted"}'}}, **COMPACT) + "\n"


class Comp(Rig):
    def rollout(self, *lines, name=None, tid=T1):
        p = self.dir / (name or f"rollout-2026-10-07T12-26-24-{tid}.jsonl")
        p.write_text("".join(lines), encoding="utf-8")
        return str(p)

    def test_zero_one_and_a_quoted_marker_that_is_not_one(self):
        w = self.new_watch()
        self.assertEqual(w._codex_comp(self.rollout(QUOTED), T1), 0)
        self.assertEqual(w._codex_comp(self.rollout(QUOTED, DONE), T1), 1)

    def test_no_rollout_or_no_thread_id_is_unknown_never_zero(self):
        w = self.new_watch()
        for path in (None, str(self.dir / "gone.jsonl"), self.rollout(DONE, name="rollout-no-id.jsonl")):
            self.assertIsNone(w._codex_comp(path, T1))

    def test_a_partial_last_line_waits_for_its_newline(self):
        w = self.new_watch()
        p = self.rollout(DONE.rstrip("\n"))
        self.assertEqual(w._codex_comp(p, T1), 0)
        self.rollout(DONE)
        self.assertEqual(w._codex_comp(p, T1), 1)
