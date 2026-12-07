"""Per-seat context and headroom (room/context.py) and live usage (room/usage.py), oc `_666`. Temp files and the checked-in
Codex rollout fixture only: no real transcript, statusline payload or rollout is read here.
"""
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import context, usage

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "codex" / "x1_rollout.jsonl"
NOW = 1790230000.0
CODEX_ROW = {"origin": "room", "vendor": "codex", "session_id": "t1"}      # matches CodexChair's default thread_id


def assistant(model, inp, create, read, ts="2026-09-24T10:00:00Z"):
    return {"type": "assistant", "timestamp": ts, "message": {"model": model, "usage": {
        "input_tokens": inp, "cache_creation_input_tokens": create, "cache_read_input_tokens": read, "output_tokens": 9}}}


class CodexChair:
    """What a room Codex chair's handle carries: the rollout path and the app-server's last token usage."""

    def __init__(self, rollout=None, usage=None, thread_id="t1"):
        self.rollout, self.usage, self.thread_id = rollout, usage, thread_id


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        context._tails.clear()

    def status(self, chair, payload):
        d = self.dir / chair / "g1"
        d.mkdir(parents=True, exist_ok=True)
        (d / "status.json").write_text(json.dumps(payload), encoding="utf-8")
        return {"key": f"{chair}.g1", "dir": str(d)}

    def transcript(self, lines):
        p = self.dir / "t.jsonl"
        p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        return p


class Claude(Base):
    def test_a_room_chair_reads_its_own_statusline_window(self):
        h = self.status("cc5", {"context_window": {"context_window_size": 1000000, "used_percentage": 13.2},
                                "current_usage": {"input_tokens": 2, "cache_creation_input_tokens": 893,
                                                  "cache_read_input_tokens": 131406}, "_room_read_at": NOW})
        c = context.context_of({"origin": "room", "vendor": "claude", "chair": "cc5"}, h, NOW)
        self.assertEqual((c["used"], c["window"], c["pct"], c["source"]), (132301, 1000000, 13.2, "statusline"))
        self.assertEqual(c["read_at"], context.iso(NOW))

    def test_a_statusline_without_token_counts_uses_its_percentage(self):
        h = self.status("cc5", {"context_window": {"context_window_size": 200000, "used_percentage": 50}})
        c = context.context_of({"origin": "room", "vendor": "claude"}, h, NOW)
        self.assertEqual((c["used"], c["window"], c["pct"], c["basis"]), (100000, 200000, 50.0, "percentage"))

    def test_the_documented_nested_current_usage_is_read_and_the_legacy_top_level_one_still_is(self):
        """U6, outside review 10-2: the schema puts current_usage inside context_window; the percentage is only a fallback."""
        usage = {"input_tokens": 2, "cache_creation_input_tokens": 893, "cache_read_input_tokens": 131406}
        for where, payload in (("nested", {"context_window": {"context_window_size": 1000000, "used_percentage": 1,
                                                              "current_usage": usage}}),
                               ("legacy", {"context_window": {"context_window_size": 1000000, "used_percentage": 1},
                                           "current_usage": usage})):
            with self.subTest(where=where):
                c = context.context_of({"origin": "room", "vendor": "claude"}, self.status("cc5", payload), NOW)
                self.assertEqual((c["used"], c["basis"], c["source"]), (132301, "components", "statusline"))

    def test_no_statusline_falls_back_to_the_transcript(self):
        p = self.transcript([assistant("claude-haiku-4-5-20251001", 10, 20, 70)])
        h = self.status("cc6", {"no": "context yet"})
        with mock.patch.object(context, "transcript_path", lambda cwd, sid: str(p)):
            c = context.context_of({"origin": "room", "vendor": "claude", "cwd": "C:\\x", "session_id": "s"}, h, NOW)
        self.assertEqual((c["used"], c["window"], c["source"]), (100, 200000, "transcript"))

    def test_a_frozen_statusline_gives_way_to_a_newer_transcript_of_the_same_session(self):
        """orch#130: status.json can freeze below what the hard stop reads; the watch must see the transcript's newer number.
        The statusline here is only 30 min old, so the gate is the transcript's mtime and its newest line, not the 1 h mark."""
        frozen = {"session_id": "s", "context_window": {"context_window_size": 1000000, "used_percentage": 16.8},
                  "_room_read_at": NOW - 1800}
        row = {"origin": "room", "vendor": "claude", "cwd": "C:\\x", "session_id": "s"}
        h = self.status("oc", frozen)
        p = self.transcript([assistant("claude-opus-5-5", 5, 300000, 100, context.iso(NOW - 60))])
        with mock.patch.object(context, "transcript_path", lambda cwd, sid: str(p)):
            c = context.context_of(row, h, NOW)
        self.assertEqual((c["used"], c["window"], c["pct"], c["source"]), (300105, 1000000, 30.0, "transcript"),
                         "the window stays the statusline's own")
        self.assertEqual(c["read_at"], context.iso(NOW - 60))

    def test_the_statusline_stands_when_the_transcript_is_not_newer(self):
        row = {"origin": "room", "vendor": "claude", "cwd": "C:\\x", "session_id": "s"}
        h = self.status("oc", {"session_id": "s", "context_window": {"context_window_size": 1000000, "used_percentage": 20},
                               "_room_read_at": NOW})
        old_line = self.transcript([assistant("claude-opus-5-5", 5, 900000, 100, context.iso(NOW - 600))])    # new file, old line
        with mock.patch.object(context, "transcript_path", lambda cwd, sid: str(old_line)):
            self.assertEqual(context.context_of(row, h, NOW)["source"], "statusline", "an older newest line never wins")
        old_file = self.transcript([assistant("claude-opus-5-5", 5, 900000, 100, context.iso(NOW + 600))])
        os.utime(old_file, (NOW - 100, NOW - 100))
        with mock.patch.object(context, "transcript_path", lambda cwd, sid: str(old_file)):
            self.assertEqual(context.context_of(row, h, NOW)["source"], "statusline", "a file within the lag is not read")
        with mock.patch.object(context, "transcript_path", lambda cwd, sid: str(self.dir / "absent.jsonl")):
            self.assertEqual(context.context_of(row, h, NOW)["used"], 200000, "no transcript: the statusline stands")
        self.assertEqual(context.context_of({**row, "cwd": None}, h, NOW)["source"], "statusline", "no cwd: nothing to read")

    def test_a_predecessors_statusline_on_a_successors_row_is_no_reading(self):
        """oc g85 room:72971: generation N's handle paired with generation N+1's row yields no used or pct."""
        h = self.status("cc6", {"session_id": "s-gen-n", "context_window": {"context_window_size": 1000000,
                                                                            "used_percentage": 45}})
        mine = context.context_of({"origin": "room", "vendor": "claude", "session_id": "s-gen-n", "state": "busy"}, h, NOW)
        self.assertEqual(mine["used"], 450000, "control: its own session's payload still reads")
        c = context.context_of({"origin": "room", "vendor": "claude", "session_id": "s-gen-n1", "state": "busy"}, h, NOW)
        self.assertNotIn("used", c)
        self.assertNotIn("pct", c)
        self.assertIn("error", c)

    def test_the_newest_real_turn_counts_and_a_synthetic_one_does_not(self):
        p = self.transcript([assistant("claude-haiku-4-5", 1, 1, 1000, "2026-09-24T09:00:00Z"),
                             {"type": "user", "message": {"content": "hi"}},
                             assistant("claude-haiku-4-5", 1, 1, 5000, "2026-09-24T10:00:00Z"),
                             assistant("<synthetic>", 0, 0, 0, "2026-09-24T10:01:00Z")])
        c = context.from_transcript(str(p))
        self.assertEqual((c["used"], c["read_at"]), (5002, "2026-09-24T10:00:00Z"))

    def test_a_window_the_model_id_does_not_settle_is_unknown_with_a_reason(self):
        c = context.from_transcript(str(self.transcript([assistant("claude-opus-5-5", 2, 893, 131406)])))
        self.assertEqual((c["used"], c["window"], c["pct"]), (132301, None, None))
        self.assertIn("200k or 1M", c["why"])

    def test_the_window_rules(self):
        self.assertEqual(context.window_of("claude-opus-5-5[1m]", 10), (1000000, None))
        self.assertEqual(context.window_of("claude-sonnet-5", 250000), (1000000, None))    # past 200k: only 1M holds it
        self.assertEqual(context.window_of("claude-haiku-4-5", 10), (200000, None))
        self.assertIsNone(context.window_of("gpt-5.6-sol", 10)[0])
        self.assertIsNone(context.window_of(None, 10)[0])

    def test_no_turn_with_usage_is_an_error_naming_the_file(self):
        p = self.transcript([{"type": "user", "message": {"content": "hi"}}])
        self.assertIn(str(p), context.from_transcript(str(p))["error"])

    def test_an_unchanged_file_is_read_once(self):
        p = self.transcript([assistant("claude-haiku-4-5", 1, 1, 1)])
        context.from_transcript(str(p))
        with mock.patch("builtins.open", side_effect=AssertionError("re-read an unchanged file")):
            self.assertEqual(context.from_transcript(str(p))["used"], 3)


class Codex(Base):
    def test_a_room_codex_chair_reads_its_rollouts_newest_token_count(self):
        c = context.context_of(CODEX_ROW, CodexChair(str(FIXTURE)), NOW)
        self.assertEqual((c["window"], c["source"]), (258400, "rollout"))
        self.assertIsInstance(c["used"], int)
        self.assertEqual(c["pct"], round(100 * c["used"] / 258400, 1))

    def test_without_a_rollout_the_app_server_count_serves(self):
        u = {"last": {"totalTokens": 25840}, "total": {}, "modelContextWindow": 258400}
        c = context.context_of(CODEX_ROW, CodexChair(None, u), NOW)
        self.assertEqual((c["used"], c["pct"], c["source"]), (25840, 10.0, "app-server"))

    def test_a_relay_codex_seat_or_a_silent_one_says_why(self):
        self.assertIn("relay", context.context_of({"vendor": "codex"}, None, NOW)["error"])
        self.assertIn("no token count", context.context_of(CODEX_ROW, CodexChair(), NOW)["error"])

    def test_oc281_another_threads_handle_is_never_read_for_this_row(self):
        """The roster pass takes handles before rows: a handoff between them pairs g1's handle with g2's row. Neither
        source (rollout, app-server usage) may be read, and no count comes back."""
        u = {"last": {"totalTokens": 206000}, "total": {}, "modelContextWindow": 258400}
        g2_row = {"origin": "room", "vendor": "codex", "session_id": "thread-g2"}
        for handle in (CodexChair(str(FIXTURE), None, "thread-g1"), CodexChair(None, u, "thread-g1")):
            with self.subTest(rollout=handle.rollout):
                c = context.context_of(g2_row, handle, NOW)
                self.assertIn("is not this row's session", c["error"])
                self.assertNotIn("used", c)

    def test_oc281_a_missing_thread_or_session_id_refuses_never_none_equals_none(self):
        u = {"last": {"totalTokens": 25840}, "total": {}, "modelContextWindow": 258400}
        for thread, sid in ((None, "t1"), ("t1", None), (None, None), ("", ""), ("t1", "")):
            with self.subTest(thread=thread, sid=sid):
                c = context.context_of({"vendor": "codex", "session_id": sid}, CodexChair(str(FIXTURE), u, thread), NOW)
                self.assertIn("is not this row's session", c["error"])
                self.assertNotIn("used", c)


class Annotate(Base):
    def test_role_lifecycle_points_ride_with_context_without_changing_window(self):
        rows = [{"role": "ENG"}, {"role": "OC"}, {"role": "OTHER"}]
        with mock.patch.object(context, "context_of", return_value={"used": 360000, "window": 1000000, "pct": 36.0}):
            out = context.annotate(rows, {}, NOW)
        self.assertEqual((out[0]["context"]["seam"], out[0]["context"]["limit"]), (350000, 450000))
        self.assertEqual((out[1]["context"]["seam"], out[1]["context"]["limit"]), (300000, 400000))
        self.assertNotIn("limit", out[2]["context"])
        self.assertEqual(out[0]["context"]["window"], 1000000)

    def test_hidden_rows_are_not_read_and_a_failure_stays_on_its_row(self):
        rows = [{"chair": "c1", "hidden": True}, {"chair": "cc5", "origin": "room", "vendor": "claude", "state": "busy"},
                {"chair": "cc6", "origin": "room", "vendor": "claude", "state": "vacant"}]
        with mock.patch.object(context, "context_of", side_effect=[RuntimeError("boom"), {"error": "x"}]):
            out = context.annotate(rows, {}, NOW)
        self.assertNotIn("context", out[0])
        self.assertEqual(out[1]["context"], {"error": "RuntimeError: boom"})
        self.assertEqual(out[2]["context"], {"error": "x"})

    def test_a_vacant_chair_has_nothing_to_read(self):
        self.assertIn("no session", context.context_of({"vendor": "claude", "state": "vacant"}, None, NOW)["error"])

    def test_handles_of_the_occupancy(self):
        class Ref:
            handle = {"dir": "d"}

        class Occ:
            def ref(self, c):
                return Ref() if c == "cc5" else None
        self.assertEqual(context.handles_of(Occ(), ["cc5", "cc4"]), {"cc5": {"dir": "d"}, "cc4": None})
        self.assertEqual(context.handles_of(None, ["cc5"]), {})


class Usage(Base):
    """oc#54 (owner room:13795; oc room:14252/14559, cxc2 room:14212; the contract is cc5 room:14747): ONE canonical
    collection, {reporters: [...], absent: {id: why}}. There's no `claude`/`codex`/`carried`/top-level windows. A reporter
    is present iff its source read something; a present reporter's zero is still shown; none → [], so the card hides."""

    def claude_status(self):
        return self.status("cc6", {"rate_limits": {"five_hour": {"used_percentage": 12.5, "resets_at": NOW + 3600},
                                                   "seven_day": {"used_percentage": 41}}, "_room_read_at": NOW})

    def ids(self, u):
        return [r["id"] for r in u["reporters"]]

    def test_the_shape_is_the_one_collection_and_nothing_else(self):
        u = usage.build_usage({})
        self.assertEqual(set(u), {"reporters", "absent"})
        self.assertEqual(u["reporters"], [], "none reporting: an empty collection, and the web hides the card")
        self.assertIn("no room Claude chair is seated", u["absent"]["claude"])
        self.assertIn("no room Codex chair", u["absent"]["codex"])

    def test_claude_only(self):
        old = self.status("cc5", {"rate_limits": {"five_hour": {"used_percentage": 5}}, "_room_read_at": NOW - 60})
        u = usage.build_usage({"cc5": old, "cc6": self.claude_status(), "cc4": self.status("cc4", {})})
        self.assertEqual(self.ids(u), ["claude"])
        (c,) = u["reporters"]
        self.assertEqual((c["label"], c["source"], c["read_at"], c["plan"]),
                         ("Claude", "cc6's statusline", context.iso(NOW), None))
        self.assertEqual(c["windows"], [
            {"id": "five_hour", "label": "Session", "minutes": 300, "used_pct": 12.5, "resets_at": context.iso(NOW + 3600)},
            {"id": "seven_day", "label": "Weekly", "minutes": 10080, "used_pct": 41.0, "resets_at": None}])
        self.assertIn("codex", u["absent"])

    def test_codex_only(self):
        u = usage.build_usage({"x1": CodexChair(str(FIXTURE))})
        self.assertEqual(self.ids(u), ["codex"])
        (x,) = u["reporters"]
        self.assertEqual((x["label"], x["plan"], x["source"]), ("Codex", "testplan", "x1's rollout"))
        w = x["windows"][0]
        self.assertEqual((w["id"], w["label"], w["minutes"]), ("w10080", "Weekly", 10080))
        self.assertIsInstance(w["used_pct"], float)
        self.assertNotIn("pct", w, "`used_pct` only: the direction is in the name (cxc2 room:14781)")
        self.assertEqual(x["refresh"], "on_turn", "Codex moves only on a turn (P23-82)")
        self.assertIn("claude", u["absent"])

    def test_both_in_registry_order(self):
        u = usage.build_usage({"cc6": self.claude_status(), "x1": CodexChair(str(FIXTURE))})
        self.assertEqual(self.ids(u), ["claude", "codex"])
        self.assertEqual(u["absent"], {})

    def test_a_zero_valued_report_is_present_and_shown(self):
        zero = self.status("cc6", {"rate_limits": {"five_hour": {"used_percentage": 0}, "seven_day": {"used_percentage": 0}},
                                   "_room_read_at": NOW})
        (c,) = usage.build_usage({"cc6": zero})["reporters"]
        self.assertEqual([w["used_pct"] for w in c["windows"]], [0.0, 0.0], "0 is a reading, never 'no reading'")

    def test_a_registered_third_vendor_renders_with_no_other_change(self):
        stub = usage.Source("jev", "JEV", lambda handles: {"source": "stub", "read_at": context.iso(NOW), "plan": "x",
                                                            "windows": [usage.window("w60", 60, 7.0, None)]})
        u = usage.build_usage({"cc6": self.claude_status()}, sources=(*usage.SOURCES, stub))
        self.assertEqual(self.ids(u), ["claude", "jev"])
        jev = u["reporters"][1]
        self.assertEqual((jev["label"], jev["windows"]), ("JEV", [{"id": "w60", "label": "1h", "minutes": 60,
                                                                     "used_pct": 7.0, "resets_at": None}]))

    def test_a_source_that_raises_is_absent_by_class_only_never_a_crash_and_never_its_message(self):
        def broken(handles):
            raise OSError(r"C:\Users\secret\token.txt: disk gone")
        u = usage.build_usage({}, sources=(usage.Source("bad", "Bad", broken),))
        self.assertEqual((u["reporters"], u["absent"]), ([], {"bad": "its source failed (OSError)"}))

    def test_a_duplicate_reporter_id_is_rejected_deterministically(self):
        """oc room:14795: the FIRST source under an id is used; a later one is never read, and it's named in `absent`."""
        called = []

        def second(handles):
            called.append("second")
            return {"source": "x", "read_at": None, "plan": None, "windows": []}
        claude2 = usage.Source("claude", "Claude again", second)
        u = usage.build_usage({"cc6": self.claude_status()}, sources=(*usage.SOURCES, claude2))
        self.assertEqual(self.ids(u), ["claude"])
        self.assertEqual(u["reporters"][0]["label"], "Claude")
        self.assertEqual(called, [], "the duplicate is never read")
        self.assertIn("claude#duplicate", u["absent"])

    def test_absent_reasons_are_bounded(self):
        u = usage.build_usage({}, sources=(usage.Source("long", "Long", lambda h: "x " * 500),))
        self.assertLessEqual(len(u["absent"]["long"]), usage.ABSENT_MAX)


if __name__ == "__main__":
    unittest.main()
