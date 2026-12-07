"""TranscriptTailer: serialized reads, replacement detection, and a bounded cache with stable cursors."""
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from room import rollout
from room.transcript import TranscriptTailer


def jl(*texts):
    return "".join(json.dumps({"type": "user", "message": {"role": "user", "content": t}}) + "\n" for t in texts)


class TranscriptTailerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def path(self, name, body, mode="w"):
        p = os.path.join(self.dir.name, name)
        with open(p, mode, encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        return p

    def test_overlapping_readers_cache_each_line_once(self):
        p = self.path("a.jsonl", jl("one"))
        t = TranscriptTailer()
        gate = threading.Barrier(2, timeout=5)
        real = t._read_locked

        def slow(path, since, limit):
            try:
                gate.wait(timeout=0.3)      # a second reader reaching here at once is the A3 race
            except threading.BrokenBarrierError:
                pass
            return real(path, since, limit)

        t._read_locked = slow
        with ThreadPoolExecutor(2) as pool:
            got = list(pool.map(lambda _: t.read(p), range(2)))
        self.assertEqual(len(t._files[p]["lines"]), 1)
        self.assertEqual([g["cursor"] for g in got], [1, 1])
        self.assertEqual([[ln["text"] for ln in g["lines"]] for g in got], [["one"], ["one"]])

    def test_a_line_that_is_not_an_object_is_an_unparseable_row_and_the_page_goes_on(self):
        odd = [json.dumps(v) + "\n" for v in (None, 123, "x", [])]
        tr = json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": [{"type": "text", "text": None}, {"type": "text", "text": 7}]},
            {"type": "text", "text": None}]}}) + "\n"
        p = self.path("a.jsonl", "".join(odd) + tr + jl("after"))
        got = TranscriptTailer().read(p)
        self.assertEqual([ln["type"] for ln in got["lines"]], ["unparseable"] * 4 + ["user", "user"])
        self.assertTrue(all(ln["uuid"] is None for ln in got["lines"][:4]))
        self.assertEqual(got["lines"][-1]["text"], "after")
        self.assertEqual(got["cursor"], 6)

    def test_same_size_replacement_is_seen(self):
        p = self.path("a.jsonl", jl("A"))
        t = TranscriptTailer()
        self.assertEqual(t.read(p)["lines"][0]["text"], "A")
        st = os.stat(p)
        self.path("a.jsonl", jl("B"))
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertEqual(t.read(p)["lines"][0]["text"], "B")

    def test_truncate_and_regrow_returns_the_new_file(self):
        p = self.path("a.jsonl", jl("old one", "old two"))
        t = TranscriptTailer()
        t.read(p)
        self.path("a.jsonl", jl("new"))
        got = t.read(p)
        self.assertEqual((got["total"], got["lines"][0]["text"]), (1, "new"))

    def test_append_after_read_is_picked_up_once(self):
        p = self.path("a.jsonl", jl("one"))
        t = TranscriptTailer()
        t.read(p)
        self.path("a.jsonl", jl("two"), mode="a")
        got = t.read(p, since=1)
        self.assertEqual((got["cursor"], [ln["text"] for ln in got["lines"]]), (2, ["two"]))

    def test_many_files_plateau_under_the_budget_and_cursors_survive_eviction(self):
        paths = [self.path(f"{i}.jsonl", jl(*[f"line {i} {k} " + "x" * 200 for k in range(20)])) for i in range(30)]
        one = os.path.getsize(paths[0])
        t = TranscriptTailer(max_bytes=one * 3)
        for p in paths:
            t.read(p)
        s = t.stats()
        self.assertLessEqual(s["cache_bytes"], one * 4)
        self.assertGreater(s["evictions"], 20)
        # An evicted file rebuilds to the same indexes: a cursor taken before the eviction still points at the same line.
        got = t.read(paths[0], since=15, limit=2)
        self.assertEqual([ln["n"] for ln in got["lines"]], [15, 16])
        self.assertIn("line 0 15", got["lines"][0]["text"])

    def test_cold_reread_keeps_codex_raw_call_dedup(self):
        fx = os.path.join(os.path.dirname(__file__), "fixtures", "codex", "direct_mcp_excerpt.jsonl")
        warm = TranscriptTailer(rollout.compact_line)
        want = warm.read(fx, 0, 2000)
        cold = TranscriptTailer(rollout.compact_line, max_bytes=0)
        other = self.path("o.jsonl", jl("x"))
        cold.read(fx, 0, 2000)
        cold.read(other)                    # over budget: fx is dropped
        self.assertNotIn(fx, cold._files)
        got = cold.read(fx, 0, 2000)
        self.assertEqual(got["lines"], want["lines"])

    def test_append_keeps_the_entry(self):
        p = self.path("a.jsonl", jl("one"))
        t = TranscriptTailer()
        t.read(p)
        kept = t._files[p]["lines"]
        self.path("a.jsonl", jl("two"), mode="a")
        t.read(p)
        self.assertIs(t._files[p]["lines"], kept)

    def test_one_active_file_over_budget_is_kept_and_reported(self):
        p = self.path("big.jsonl", jl(*["x" * 100] * 10))
        t = TranscriptTailer(max_bytes=100)
        t.read(p)
        self.assertEqual((t.stats()["files"], t.stats()["over_budget"]), (1, True))

    @unittest.skip("deferred A5 (home W2/transcript; trigger: a stale transcript seen live after an append)")
    def test_same_size_rewrite_that_then_grows_is_seen(self):
        p = self.path("a.jsonl", jl("A"))
        t = TranscriptTailer()
        t.read(p)
        self.path("a.jsonl", jl("B", "grown"))      # first bytes differ, size now past the old offset
        self.assertEqual(t.read(p)["lines"][0]["text"], "B")

    def test_idle_entries_drop_and_the_file_being_read_stays(self):
        now = [0.0]
        a, b = self.path("a.jsonl", jl("a")), self.path("b.jsonl", jl("b"))
        t = TranscriptTailer(idle_s=60, clock=lambda: now[0])
        t.read(a)
        now[0] = 100.0
        t.read(b)
        self.assertEqual((set(t._files), t.stats()["evictions"]), ({b}, 1))
        now[0] = 1000.0
        t.read(b)
        self.assertIn(b, t._files)


if __name__ == "__main__":
    unittest.main()
