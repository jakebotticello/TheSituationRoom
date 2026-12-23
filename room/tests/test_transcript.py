"""TranscriptTailer: sparse reads, stable cursors and metadata eviction."""
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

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
        self.assertEqual(t._files[p]["total"], 1)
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
        probe = TranscriptTailer()
        probe.read(paths[0])
        one = probe.stats()["cache_bytes"]
        t = TranscriptTailer(max_bytes=one * 3)
        for p in paths:
            t.read(p)
        s = t.stats()
        self.assertLessEqual(s["cache_bytes"], one * 3)
        self.assertGreater(s["evictions"], 20)
        # An evicted file rebuilds to the same indexes: a cursor taken before the eviction still points at the same line.
        got = t.read(paths[0], since=15, limit=2)
        self.assertEqual([ln["n"] for ln in got["lines"]], [15, 16])
        self.assertIn("line 0 15", got["lines"][0]["text"])

    def test_cold_reread_keeps_codex_raw_call_dedup(self):
        fx = os.path.join(os.path.dirname(__file__), "fixtures", "codex", "direct_mcp_excerpt.jsonl")
        warm = TranscriptTailer(rollout.compact_line, raw_call_id=rollout.raw_call_id)
        want = warm.read(fx, 0, 2000)
        cold = TranscriptTailer(rollout.compact_line, max_bytes=0, raw_call_id=rollout.raw_call_id)
        other = self.path("o.jsonl", jl("x"))
        cold.read(fx, 0, 2000)
        cold.read(other)                    # over budget: fx is dropped
        self.assertNotIn(fx, cold._files)
        got = cold.read(fx, 0, 2000)
        self.assertEqual(got["lines"], want["lines"])

    def test_call_id_strings_are_part_of_the_eviction_budget(self):
        records = [{"type": "response_item", "payload": {"type": "function_call", "call_id": f"call-{n}-" + "x" * 100,
                                                         "name": "fixture", "arguments": "{}"}} for n in range(100)]
        p = self.path("ids.jsonl", "".join(json.dumps(row) + "\n" for row in records))
        plain = TranscriptTailer(rollout.compact_line)
        plain.read(p)
        indexed = TranscriptTailer(rollout.compact_line, raw_call_id=rollout.raw_call_id,
                                   max_bytes=plain.stats()["cache_bytes"] + 10_000)
        self.assertEqual(indexed.read(p)["total"], 100)
        self.assertEqual((indexed._files, indexed._locks), ({}, {}))

    def test_append_keeps_prior_checkpoints_without_duplicate_counts(self):
        p = self.path("a.jsonl", jl("one"))
        t = TranscriptTailer()
        t.read(p)
        kept = list(t._files[p]["checkpoints"])
        self.path("a.jsonl", jl("two"), mode="a")
        t.read(p)
        self.assertEqual(t._files[p]["checkpoints"], kept)
        self.assertEqual(t._files[p]["total"], 2)

    def test_one_file_over_budget_is_returned_then_evicted(self):
        p = self.path("big.jsonl", jl(*["x" * 100] * 10))
        t = TranscriptTailer(max_bytes=100)
        got = t.read(p)
        self.assertEqual((got["cursor"], len(got["lines"])), (10, 10))
        self.assertEqual((t.stats()["files"], t.stats()["over_budget"]), (0, False))
        self.assertEqual(t.read(p, since=8)["cursor"], 10)

    def test_sweep_skips_a_pinned_reader_and_post_read_sweep_releases_it(self):
        p = self.path("pinned.jsonl", jl("one"))
        t = TranscriptTailer(max_bytes=0)

        def compact(d, n, context):
            t.sweep()
            self.assertEqual((t.stats()["files"], t.stats()["over_budget"]), (1, True))
            return {"n": n, "text": d["message"]["content"]}

        t._compact = compact
        self.assertEqual(t.read(p)["lines"], [{"n": 0, "text": "one"}])
        self.assertEqual((t._files, t._locks), ({}, {}))

    def test_cache_retains_neither_transcript_content_nor_unfinished_line(self):
        marker = "CONTENT_ONLY_MARKER"
        p = self.path("large.jsonl", jl(*[marker + "x" * 1000] * 600) + marker * 100)
        t = TranscriptTailer()
        got = t.read(p, since=590, limit=2)
        self.assertIn(marker, got["lines"][0]["text"])
        self.assertEqual((got["cursor"], got["total"]), (592, 600))
        self.assertNotIn(marker, repr(t._files))
        self.assertLess(t.stats()["cache_bytes"], os.path.getsize(p) // 20)

    def test_partial_utf8_line_is_reread_when_completed(self):
        p = self.path("partial.jsonl", jl("first"))
        raw = (json.dumps({"type": "user", "message": {"content": "fox 🦊 done"}}, ensure_ascii=False) + "\n").encode()
        split = raw.index("🦊".encode()) + 2
        with open(p, "ab") as output:
            output.write(raw[:split])
        t = TranscriptTailer()
        first = t.read(p)
        self.assertEqual((first["cursor"], first["total"]), (1, 1))
        self.assertEqual(t.read(p, since=1)["lines"], [])
        with open(p, "ab") as output:
            output.write(raw[split:])
        got = t.read(p, since=1)
        self.assertEqual((got["cursor"], got["total"], got["lines"][0]["text"]), (2, 2, "fox 🦊 done"))

    def test_blank_lines_and_bookkeeping_do_not_stop_the_renderable_page(self):
        p = self.path("hidden.jsonl", (" \r\n" + json.dumps({"type": "progress"}) + "\n") * 600 + jl("shown"))
        got = TranscriptTailer().read(p, limit=1)
        self.assertEqual((got["cursor"], got["total"]), (601, 601))
        self.assertEqual([line["text"] for line in got["lines"]], ["shown"])

    def test_request_readers_close_even_when_compaction_raises(self):
        p = self.path("closed.jsonl", jl("one", "two"))
        opened, real_open = [], open

        def tracked(*args, **kwargs):
            reader = real_open(*args, **kwargs)
            opened.append(reader)
            return reader

        def fail(d, n, context):
            list(context["lines"][0:n + 1])       # a nested prefix reader must close too
            raise RuntimeError("fixture compactor failed")

        with mock.patch("builtins.open", tracked):
            with self.assertRaisesRegex(RuntimeError, "fixture compactor failed"):
                TranscriptTailer(fail).read(p)
        self.assertGreaterEqual(len(opened), 3)
        self.assertTrue(all(reader.closed for reader in opened))

    @unittest.skip("deferred A5 (home W2/transcript; trigger: a stale transcript seen live after an append)")
    def test_same_size_rewrite_that_then_grows_is_seen(self):
        p = self.path("a.jsonl", jl("A"))
        t = TranscriptTailer()
        t.read(p)
        self.path("a.jsonl", jl("B", "grown"))      # first bytes differ, size now past the old offset
        self.assertEqual(t.read(p)["lines"][0]["text"], "B")

    def test_idle_entries_drop_without_another_transcript_read(self):
        now = [0.0]
        a = self.path("a.jsonl", jl("a"))
        t = TranscriptTailer(idle_s=60, clock=lambda: now[0])
        t.read(a)
        now[0] = 100.0
        t.sweep()
        self.assertEqual((t._files, t._locks, t.stats()["evictions"]), ({}, {}, 1))
        self.assertEqual(t.read(a)["lines"][0]["text"], "a")


if __name__ == "__main__":
    unittest.main()
