"""The receipt check (P18-9 stage 2): a chair's usage receipts beside its own transcript, numbers only."""
import json
import pathlib
import tempfile
import types
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from room import config, db, mcp, receipts, transcript
from room.store import Store

T0 = 1790000000                                    # epoch seconds of the first step
USE = {"input_tokens": 3, "output_tokens": 40, "cache_read_input_tokens": 9000, "cache_creation_input_tokens": 7}


def step(i, agent=None, sid="s1", use=USE):
    return {"kind": "step", "key": f"{sid}:{agent or 'main'}:t1:{i}", "ts": (T0 + i * 10) * 1000, "turn_id": "t1", "index": i,
            "agent_id": agent, "usage": use}


def batch(*rows, sid="s1", dropped=0):
    return {"v": 1, "session_id": sid, "counts": {"sent": 0, "queued": len(rows), "dropped": dropped}, "rows": list(rows)}


def line(i, mid, use=USE, kind="assistant", model="claude-sonnet-5-5"):
    stamp = datetime.fromtimestamp(T0 + i * 10 - 1, timezone.utc).isoformat()   # written just before its step's receipt ts
    return json.dumps({"type": kind, "timestamp": stamp, "message": {"id": mid, "model": model, "usage": use}})


class Check(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        self.room.occupancy = types.SimpleNamespace(seating=types.SimpleNamespace(workspace=lambda chair: "C:/work/c1"))
        patcher = patch.object(config, "PROJECTS_DIR", self.tmp / "projects")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = pathlib.Path(transcript.transcript_path("C:/work/c1", "s1"))
        self.path.parent.mkdir(parents=True)

    def write(self, *lines, path=None):
        (path or self.path).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def check(self, **a):
        r = mcp.handle(self.room, "c1", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "receipts", "arguments": a}})["result"]
        return r["structuredContent"] if not r["isError"] else r["content"][0]["text"]

    def test_receipts_and_transcript_agree_and_a_repeated_message_line_counts_once(self):
        self.room.receipt("c1", batch(step(0), step(1), step(2)))
        self.write(line(0, "m0"), line(1, "m1"), line(1, "m1"), line(2, "m2"), line(2, "<ignored>", kind="user"))
        out = self.check()
        self.assertEqual(out["receipts"]["main"]["requests"], 3)
        self.assertEqual(out["transcript"]["main"]["requests"], 3)
        self.assertEqual(out["transcript"]["main"]["cache_read_input_tokens"], 27000)
        self.assertEqual(set(out["delta"]["main"].values()), {0})
        self.assertEqual((out["dropped_last"], out["session"]), (0, "s1"))
        self.assertTrue(out["per_turn"].startswith("unavailable"))

    def test_a_streamed_request_takes_each_components_maximum_never_a_sum(self):
        self.room.receipt("c1", batch(step(0)))
        partial = dict(USE, output_tokens=5, cache_creation_input_tokens=0)
        self.write(line(0, "m0", use=partial), line(0, "m0", use=USE), line(0, "m0", use=partial))
        got = self.check()["transcript"]["main"]
        self.assertEqual((got["requests"], got["output_tokens"], got["cache_creation_input_tokens"]), (1, 40, 7))

    def test_a_request_in_the_pad_but_outside_the_receipts_is_labelled_a_boundary(self):
        self.room.receipt("c1", batch(step(1), step(2)))
        stamp = datetime.fromtimestamp(T0 + 10 - 1.5, timezone.utc).isoformat()      # 1.5 s before the first receipt
        edge = json.dumps({"type": "assistant", "timestamp": stamp, "message": {"id": "edge", "usage": USE}})
        self.write(edge, line(1, "m1"), line(2, "m2"))
        got = self.check()["transcript"]["main"]
        # line() stamps a request 1 s BEFORE its step's receipt, so m1 (9 s) sits before the first receipt (10 s) as well
        self.assertEqual((got["requests"], got["boundary_requests"]), (3, 2))

    def test_a_persisted_duplicate_key_and_a_missing_step_are_named_not_summed(self):
        self.room.receipt("c1", batch(step(0), step(2)))
        self.room.receipts._seen.clear()          # a daemon restart forgets its dedupe keys; the log keeps the rows
        self.room.receipt("c1", batch(step(2), dropped=3))
        self.write(line(0, "m0"), line(2, "m2"))
        out = self.check()
        self.assertEqual((out["duplicate_rows_persisted"], out["step_index_gaps"]), (1, 1))
        self.assertEqual((out["receipts"]["main"]["requests"], out["dropped_last"], out["dropped_max"]), (2, 3, 3))

    def test_a_step_row_with_no_index_is_not_in_the_gap_check_and_never_makes_it_negative(self):
        loose = {"kind": "step", "key": "s1:main:t1:loose", "ts": (T0 + 5) * 1000, "turn_id": "t1", "agent_id": None, "usage": USE}
        self.room.receipt("c1", batch(step(0), step(1), loose))
        self.write(line(0, "m0"), line(1, "m1"))
        self.assertEqual(self.check()["step_index_gaps"], 0)

    def test_steps_with_no_ts_say_so_instead_of_blaming_missing_receipts(self):
        self.room.receipt("c1", batch({"kind": "step", "key": "s1:main:t1:0", "turn_id": "t1", "index": 0, "agent_id": None, "usage": USE}))
        self.assertEqual(self.check()["transcript"], "no step carries a ts, so no window")

    def test_subagent_files_past_the_cap_are_named_unreadable(self):
        self.room.receipt("c1", batch(step(0)))
        self.write(line(0, "m0"))
        sub = self.path.with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        for name in ("a", "b", "c"):
            self.write(line(0, name), path=sub / f"agent-{name}.jsonl")
        with patch.object(receipts, "AGENTS_MAX", 2):
            out = self.check()
        self.assertEqual(out["transcript"]["unreadable"], ["1 subagent files past the first 2 were not read"])

    def test_a_difference_shows_as_a_delta_and_a_dropped_count_is_carried(self):
        self.room.receipt("c1", batch(step(0), step(1), dropped=4))
        self.write(line(0, "m0"), line(1, "m1", use=dict(USE, output_tokens=41)))
        out = self.check()
        self.assertEqual(out["delta"]["main"]["output_tokens"], 1)
        self.assertEqual(out["delta"]["main"]["requests"], 0)
        self.assertEqual(out["dropped_last"], 4)

    def test_main_is_listed_first_so_a_delta_limit_never_cuts_it(self):
        self.room.receipt("c1", batch(step(0), step(1, agent="a1")))
        self.write(line(0, "m0"))
        self.assertEqual(list(self.check(limit=1)["delta"]), ["main"])

    def test_lines_outside_the_receipt_window_are_not_counted(self):
        self.room.receipt("c1", batch(step(1), step(2)))
        self.write(line(0, "before"), line(1, "m1"), line(2, "m2"), line(9, "after"))
        self.assertEqual(self.check()["transcript"]["main"]["requests"], 2)

    def test_subagent_rows_are_separate_from_the_main_rows(self):
        self.room.receipt("c1", batch(step(0), step(1, agent="abc"), step(2, agent="abc")))
        self.write(line(0, "m0"))
        sub = self.path.with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        self.write(line(1, "a1"), line(2, "a2"), path=sub / "agent-abc.jsonl")
        out = self.check()
        self.assertEqual((out["receipts"]["main"]["requests"], out["receipts"]["abc"]["requests"]), (1, 2))
        self.assertEqual((out["transcript"]["main"]["requests"], out["transcript"]["abc"]["requests"]), (1, 2))
        self.assertEqual({v for d in out["delta"].values() for v in d.values()}, {0})
        self.assertNotIn("one_side_only", out)
        self.assertIn("not claimed", out["subagents"])

    def test_an_agent_one_side_names_and_the_other_does_not_is_listed(self):
        self.room.receipt("c1", batch(step(0), step(1, agent="abc")))
        self.write(line(0, "m0"))
        self.assertEqual(self.check()["one_side_only"], ["abc"])

    def test_a_missing_transcript_is_named_and_the_receipts_still_show(self):
        self.room.receipt("c1", batch(step(0)))
        out = self.check()
        self.assertIn("FileNotFoundError", out["transcript"]["unreadable"][0])
        self.assertEqual(out["receipts"]["main"]["requests"], 1)

    def test_a_codex_chair_keeps_its_receipt_totals_and_is_named_not_compared(self):
        self.room.occupancy.adapters = {"c1": types.SimpleNamespace(vendor="codex")}
        self.room.receipt("c1", batch(step(0), step(1)))
        self.write(line(0, "m0"))                                      # a Claude-shaped file must not be read for a Codex chair
        out = self.check()
        self.assertEqual(out["receipts"]["main"]["requests"], 2)
        self.assertEqual(out["transcript"], "not compared: c1 is a codex chair and this check reads Claude transcripts only")
        self.assertNotIn("delta", out)

    def test_no_receipts_is_an_error_by_name_and_no_workspace_is_named(self):
        self.assertIn("no usage receipts", self.check()["error"])
        self.room.receipt("c1", batch(step(0)))
        self.room.occupancy = None
        self.assertIn("no transcript path", self.check()["transcript"])

    def test_session_picks_one_and_the_arguments_are_checked(self):
        self.room.receipt("c1", batch(step(0, sid="s1"), sid="s1"))
        self.room.receipt("c1", batch(step(0, sid="s2"), step(1, sid="s2"), sid="s2"))
        self.assertEqual(self.check(session="s1")["receipts"]["main"]["requests"], 1)
        self.assertEqual(self.check()["session"], "s2")
        self.assertIn("limit an integer", self.check(limit="2"))

    def test_another_chairs_receipts_are_not_mixed_in(self):
        self.room.receipt("c2", batch(step(0), step(1)))
        self.assertIn("no usage receipts", self.check()["error"])
        self.assertEqual(self.check(chair="c2")["receipts"]["main"]["requests"], 2)


if __name__ == "__main__":
    unittest.main()
