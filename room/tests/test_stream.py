"""Wake C 1+2 (oc#245): the stream adapter's spawn and per-message turn-start receipt, the hook that carries it, the shared
vendor argv and the seat flag. No real claude runs: a fake process stands in for the pipes."""
import hashlib
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

from room import adapter, config, context, feed, hook_streamrx, mcp, roomconfig, spawn, stream, stream_view, usage
from room.tests.test_seatreg import Base as SeatBase

CHAIR = {"chair": "c1", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "model": "claude-sonnet-5-5", "generation": 1}


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rx(text):
    """The stream's hook_response for one UserPromptSubmit whose hook wrote the receipt line for `text`."""
    return {"type": "system", "subtype": "hook_response", "hook_event": "UserPromptSubmit",
            "stderr": f"{stream.PREFIX}{sha(text)}\n"}


class FakeProc:
    pid, returncode = 4242, None

    def __init__(self, lines=()):
        self.stdin, self.stdout = io.BytesIO(), list(lines)
        self.stdin.close = lambda: None            # a BytesIO's data is read after the "close"

    def open_stdout(self):
        """A stdout that stays open, as a live process's does: the reader thread blocks on it instead of seeing EOF."""
        gate = threading.Event()

        def lines():
            gate.wait()
            return
            yield
        self.stdout = lines()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode if self.returncode is not None else 0

    def sent(self):
        return [json.loads(ln) for ln in self.stdin.getvalue().decode("utf-8").splitlines()]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.events, self.now = [], [0.0]
        prepared = {"argv": ["claude"], "cwd": str(self.tmp), "env": {}, "cdir": str(self.tmp), "session_id": "sid"}
        self.p = stream.StreamProc("c1", 1, prepared, lambda e, t, **m: self.events.append((e, m)), clock=lambda: self.now[0])
        self.p.proc, self.p.state = FakeProc(), "idle"

    def names(self):
        return [e for e, _ in self.events]


class Receipt(Base):
    def test_duplicate_text_is_receipted_in_order_by_message_id(self):
        for t in ("same", "same", "other"):
            self.p.send(t)
        for t in ("same", "same", "other"):
            self.p._event(rx(t))
        self.assertEqual([(m["msg"]) for e, m in self.events if e == "stream_receipt"], ["m1", "m2", "m3"])
        self.assertFalse(self.p.pending)

    def test_a_receipt_joins_its_inject_by_the_room_digest(self):
        from room import prompts
        self.p.send("  #room: 1 new  ")
        self.p._event(rx("  #room: 1 new  "))
        self.assertEqual(self.events[0][1]["digest"], prompts.digest("  #room: 1 new  "))

    def test_non_ascii_bytes_match(self):
        text = "línea ✓ 日本語 \"q\" \\b\\ {x}\n  end \n"
        self.p.send(text)
        self.p._event(rx(text))
        self.assertEqual(self.names(), ["stream_receipt"])
        self.assertEqual(self.p.proc.sent()[0]["message"]["content"], text)

    def test_out_of_order_bytes_are_a_named_mismatch_and_nothing_is_dropped(self):
        self.p.send("a")
        self.p.send("b")
        self.p._event(rx("b"))
        self.assertEqual(self.names(), ["stream_receipt_mismatch"])
        self.assertEqual((self.events[0][1]["expected"], self.events[0][1]["later"]), ("m1", "m2"))
        self.assertEqual(len(self.p.pending), 2)

    def test_a_turn_on_bytes_never_sent_is_unsolicited(self):
        self.p._event(rx("the owner typed this"))
        self.assertEqual(self.names(), ["stream_unsolicited_turn"])

    def test_other_hooks_and_events_are_not_receipts(self):
        self.p.send("a")
        self.p._event({"type": "system", "subtype": "hook_response", "hook_event": "Stop", "stderr": "ROOMRX x"})
        self.p._event({"type": "system", "subtype": "hook_response", "hook_event": "UserPromptSubmit", "stderr": ""})
        self.assertEqual(self.events, [])

    def test_a_result_never_receipts_and_a_queued_message_keeps_the_chair_busy(self):
        self.p.send("a")
        self.p._event({"type": "result", "subtype": "success"})
        self.assertEqual((self.p.state, len(self.p.pending)), ("busy", 1))
        self.p._event(rx("a"))
        self.p._event({"type": "result", "subtype": "success", "usage": {"output_tokens": 3}})
        self.assertEqual((self.p.state, self.p.last_result["usage"]), ("idle", {"output_tokens": 3}))


class Alert(Base):
    def test_no_turn_start_in_sixty_seconds_is_one_alert_and_nothing_is_held(self):
        self.p.send("a")
        self.now[0] = stream.RECEIPT_ALERT_S - 1
        self.p.check_alerts()
        self.assertEqual(self.events, [])
        self.now[0] = stream.RECEIPT_ALERT_S + 1
        self.p.check_alerts()
        self.p.check_alerts()
        self.assertEqual(self.names(), ["stream_no_receipt"])
        self.p.send("b")                                   # still takes the next turn: no hold
        self.assertEqual(len(self.p.pending), 2)


class Process(Base):
    def test_send_to_a_dead_process_or_a_broken_pipe_raises_and_queues_nothing(self):
        self.p.proc.returncode = 1
        with self.assertRaises(stream.StreamError):
            self.p.send("a")
        self.p.proc.returncode = None
        self.p.proc.stdin.write = mock.Mock(side_effect=OSError("broken"))
        with self.assertRaises(stream.StreamError):
            self.p.send("a")
        self.assertFalse(self.p.pending)

    def test_interrupt_writes_the_control_request_and_the_flag(self):
        self.p.interrupt()
        req = self.p.proc.sent()[0]
        self.assertEqual((req["type"], req["request"]), ("control_request", {"subtype": "interrupt"}))
        self.assertTrue((self.tmp / stream.INTERRUPTED).is_file())

    def test_an_unasked_exit_is_said_once_and_a_requested_one_is_not(self):
        self.p.proc.returncode = 3
        self.p._read()
        self.assertEqual((self.names(), self.p.state), (["stream_exited"], "gone"))
        self.events.clear()
        self.p.state, self.p.closing = "idle", True
        self.p._read()
        self.assertEqual(self.events, [])

    def test_a_bad_event_line_never_ends_the_reader(self):
        self.p.proc.stdout = [b"not json\n", json.dumps(rx("a")).encode() + b"\n"]
        self.p.send("a")
        self.p._read()
        self.assertIn("stream_receipt", self.names())

    def test_start_names_an_immediate_exit_with_the_stderr_tail(self):
        (self.tmp / "stream.err").write_bytes(b"error: unknown option '--bogus'\n")
        dead = FakeProc()
        dead.returncode = 2
        p = stream.StreamProc("c1", 1, self.p.prepared, self.p.emit, popen=lambda *a, **k: dead)
        with self.assertRaises(stream.StreamError) as cm:
            p.start()
        self.assertIn("unknown option", str(cm.exception))


class Hook(unittest.TestCase):
    def run_hook(self, event, env=None):
        out, err = io.StringIO(), io.StringIO()
        stdin = mock.Mock(buffer=io.BytesIO(json.dumps(event).encode("utf-8")))
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "stderr", err), mock.patch.dict(os.environ, env or {}):
            code = hook_streamrx.run()
        return code, out.getvalue(), err.getvalue()

    def test_the_receipt_is_the_sha256_of_the_utf8_prompt_and_stdout_is_empty(self):
        prompt = "#room: 1 new ✓ 日本語"
        self.assertEqual(self.run_hook({"prompt": prompt}), (0, "", f"ROOMRX {sha(prompt)}\n"))

    def test_the_interrupt_note_is_context_once_and_the_flag_is_consumed(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "interrupted").write_text("1")
            code, out, _ = self.run_hook({"prompt": "x"}, {"ROOM_CHAIR_DIR": d})
            self.assertIn("previous turn was interrupted", json.loads(out)["hookSpecificOutput"]["additionalContext"])
            self.assertFalse((pathlib.Path(d) / "interrupted").exists())
            self.assertEqual(self.run_hook({"prompt": "x"}, {"ROOM_CHAIR_DIR": d})[1], "")


    def test_with_no_chair_dir_the_note_is_a_no_op_and_touches_no_file_in_the_cwd(self):
        with tempfile.TemporaryDirectory() as d:
            flag = pathlib.Path(d) / "interrupted"
            flag.write_text("1")
            cwd = os.getcwd()
            os.chdir(d)
            self.addCleanup(os.chdir, cwd)
            with mock.patch.dict(os.environ):
                os.environ.pop("ROOM_CHAIR_DIR", None)
                self.assertEqual(self.run_hook({"prompt": "x"})[1], "")
            self.assertTrue(flag.exists())
            os.chdir(cwd)


class Launch(unittest.TestCase):
    def prepared(self, **extra):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        return spawn.stream_launch(dict(CHAIR, stream=True, **extra), claude="claude", python="py", wallaby={"command": "w"},
                                   chairs=d), pathlib.Path(d)

    def test_the_argv_is_the_shared_vendor_argv_plus_the_stream_flags(self):
        got, d = self.prepared()
        files = {"settings": d / "c1" / "g1" / "settings.json", "mcp_config": d / "c1" / "g1" / "mcp.json"}
        want = spawn.vendor_argv("claude", got["session_id"], None, files, "c1.g1", "claude-sonnet-5-5",
                                 room=config.PROJECT) + list(spawn.STREAM_FLAGS)
        self.assertEqual(got["argv"], want)
        self.assertIn("--permission-mode", want)
        self.assertEqual(want[want.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(got["env"]["CLAUDE_CODE_FORCE_SESSION_PERSISTENCE"], "1")

    def test_the_pane_argv_still_carries_the_same_vendor_list(self):
        got, d = self.prepared()
        files = {"settings": d / "c1" / "g1" / "settings.json", "mcp_config": d / "c1" / "g1" / "mcp.json"}
        pane = spawn.build_argv("c1", d, d, files, got["session_id"], False, "claude", "py", "n", "c1.g1", headless=True,
                                model="claude-sonnet-5-5", room=config.PROJECT)
        self.assertEqual(pane[pane.index("--") + 1:], spawn.vendor_argv("claude", got["session_id"], None, files, "c1.g1",
                                                                         "claude-sonnet-5-5", room=config.PROJECT))

    def test_only_a_stream_chair_gets_the_receipt_hook(self):
        got, d = self.prepared()
        hooks = json.loads((d / "c1" / "g1" / "settings.json").read_text())["hooks"]["UserPromptSubmit"]
        self.assertEqual(len(hooks), 2)
        self.assertIn("hook_streamrx.py", hooks[1]["hooks"][0]["command"])
        pane = spawn.chair_files("c1", d / "pane", CHAIR["room_mcp"], {}, {"command": "w"}, "py")
        self.assertEqual(len(json.loads(pane["settings"].read_text())["hooks"]["UserPromptSubmit"]), 1)

    def test_a_stream_chair_refuses_a_pane_only_spec(self):
        for extra in ({"terminal": True}, {"mail": "native", "mods": True}):
            with self.assertRaises(spawn.SpawnError):
                spawn.validate(dict(CHAIR, stream=True, **extra))


class Seat(unittest.TestCase):
    BASE = '[chairs.a]\nvendor = "claude"\n'

    def test_the_flag_is_off_by_default_and_parsed_as_a_bool_on_a_claude_chair(self):
        self.assertIs(roomconfig.parse(self.BASE).stream_of("a"), False)
        self.assertIs(roomconfig.parse(self.BASE + "stream = true\n").stream_of("a"), True)
        self.assertIs(roomconfig.parse(self.BASE).stream_of("nobody"), False)
        for bad in (self.BASE + 'stream = "yes"\n', '[chairs.x]\nvendor = "codex"\nstream = true\n',
                    self.BASE + 'mods = true\nmail = "native"\nstream = true\n'):
            with self.assertRaises(roomconfig.RoomConfigError):
                roomconfig.parse(bad)

    def test_build_makes_a_stream_adapter_only_where_the_factory_says(self):
        root = pathlib.Path(tempfile.mkdtemp())
        made = adapter.build(("a", "b"), mock.Mock(names=(), adapter=None), root=root,
                             make=lambda c, **kw: stream.StreamAdapter(c, **kw) if c == "a" else adapter.ClaudeAdapter(c, **kw))
        self.assertEqual((type(made["a"]), type(made["b"])), (stream.StreamAdapter, adapter.ClaudeAdapter))
        self.assertEqual((made["a"].host, made["b"].host), ("stream", "pane"))
        self.assertEqual(set(made["a"].capabilities()), set(adapter.VERBS))


class Adapter(unittest.TestCase):
    def test_spawn_returns_a_live_handle_and_deliver_goes_through_the_receipt_queue(self):
        d = pathlib.Path(tempfile.mkdtemp())
        fake = FakeProc()
        fake.open_stdout()
        a = stream.StreamAdapter("c1", launch=lambda spec: {"argv": ["claude"], "cwd": str(d), "env": {}, "cdir": str(d),
                                                            "session_id": "sid", "echo": {"chair": "c1", "session_id": "sid"}},
                                 popen=lambda *args, **kw: fake, model_of=lambda c: "claude-sonnet-5-5")
        with mock.patch.object(stream, "START_GRACE_S", 0.0):
            echo, h = a.spawn(adapter.SpawnRequest("c1", "tok", "http://127.0.0.1:8787", generation=1))
        self.assertEqual((echo["pid"], a.state(h), a.handle_of({})), (4242, "idle", None))
        got = a.deliver(h, "#room: 1 new")
        self.assertEqual((got["msg"], got["sha256"], a.state(h)), ("m1", sha("#room: 1 new"), "busy"))
        a.interrupt(h)
        self.assertEqual(fake.sent()[-1]["request"], {"subtype": "interrupt"})
        fake.returncode = 0
        self.assertEqual(a.state(h), "gone")
        with self.assertRaises(adapter.AdapterError):
            a.deliver(h, "again")
        self.assertTrue(a.exited(h))


RESULT = {"type": "result", "subtype": "success", "is_error": False,
          "usage": {"input_tokens": 99, "cache_read_input_tokens": 9999, "cache_creation_input_tokens": 99,
                    "iterations": [{"input_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20},
                                   {"input_tokens": 8, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 30}]},
          "modelUsage": {"claude-sonnet-5-5": {"contextWindow": 1000000}}}
RATE = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
    "five_hour": {"utilization": 0.16, "resetsAt": 1791390600}, "seven_day": {"utilization": 0.04, "resetsAt": 1791954000}}}}


class Status(unittest.TestCase):
    def test_context_is_the_last_api_call_in_the_window_the_model_reported(self):
        s = stream_view.status_of({}, RESULT, "sid", 5.0)
        self.assertEqual(s["context_window"], {"context_window_size": 1000000, "current_usage": {
            "input_tokens": 8, "cache_creation_input_tokens": 30, "cache_read_input_tokens": 1000}})
        got = context.from_status(s, 1.0)
        self.assertEqual((got["used"], got["window"], got["source"]), (1038, 1000000, "statusline"))

    def test_rate_limits_are_used_percentages_the_usage_reader_takes(self):
        s = stream_view.status_of({}, RATE, "sid", 5.0)
        self.assertEqual(s["rate_limits"]["five_hour"], {"used_percentage": 16.0, "resets_at": 1791390600})
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "status.json").write_text(json.dumps(s))
            got = usage.claude({"cs1": {"dir": d}})
        self.assertEqual([(w["id"], w["used_pct"]) for w in got["windows"]], [("five_hour", 16.0), ("seven_day", 4.0)])

    def test_an_event_that_carries_neither_changes_nothing_and_the_two_merge(self):
        self.assertIsNone(stream_view.status_of({}, {"type": "assistant"}, "sid", 1.0))
        self.assertIsNone(stream_view.status_of({}, {"type": "result", "usage": {}}, "sid", 1.0))
        both = stream_view.status_of(stream_view.status_of({}, RATE, "sid", 1.0), RESULT, "sid", 2.0)
        self.assertEqual(set(both), {"context_window", "rate_limits", "session_id", "_room_read_at"})


class Screen(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.d, ignore_errors=True))

    def text(self, chunk):
        import base64
        return base64.b64decode(chunk["data"]).decode("utf-8")

    def test_render_shows_text_tool_calls_results_and_the_end_of_a_turn_cut_to_a_line(self):
        e = {"type": "assistant", "message": {"content": [{"type": "text", "text": "hello"},
                                                         {"type": "tool_use", "name": "Bash", "input": {"command": "x" * 900}}]}}
        out = stream_view.render(e)
        self.assertIn("hello", out)
        self.assertIn("Bash", out)
        self.assertLess(len(out), 500)
        res = stream_view.render({"type": "user", "message": {"content": [{"type": "tool_result", "content": "a\n\nb"}]}})
        self.assertIn("a b", res)
        self.assertIn("turn done", stream_view.render(RESULT))
        self.assertIsNone(stream_view.render({"type": "system", "subtype": "init"}))

    def test_the_feed_is_served_by_the_pane_reader_as_is(self):
        v = stream_view.View(self.d, "sid")
        v.sent("#room: 1 new")
        v.event({"type": "assistant", "message": {"content": [{"type": "text", "text": "line1\nline2"}]}})
        chunk = feed.read(self.d)
        self.assertTrue(chunk["reset"])
        self.assertIn("line1\r\nline2", self.text(chunk))
        self.assertIn("#room: 1 new", feed.tail_text(self.d))

    def test_a_segment_rolls_at_the_cap_and_a_resume_starts_a_new_one(self):
        v = stream_view.View(self.d, "sid")
        with mock.patch.object(stream_view, "FEED_MAX", 50):
            v.show("a" * 40 + "\n")
            v.show("b" * 40 + "\n")
        ix = json.loads((self.d / "feed.json").read_text())
        self.assertEqual(ix["segment"], 1)
        self.assertFalse((self.d / "feed.0.vt").exists())
        self.assertEqual(stream_view.View(self.d, "sid").segment, 2)
        self.assertTrue((self.d / "feed.2.vt").exists())          # the index never names a segment that is not there


class Handle(unittest.TestCase):
    def test_a_stream_handle_is_a_pane_shaped_dict_that_compares_by_identity(self):
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        prepared = {"argv": ["claude"], "cwd": str(d), "env": {}, "cdir": str(d), "session_id": "sid"}
        a, b = (stream.StreamProc("c1", 1, prepared, lambda *x, **k: None) for _ in range(2))
        self.assertEqual((a["key"], a["generation"], a["dir"]), ("c1.g1", 1, str(d)))
        self.assertIsInstance(a, dict)
        self.assertNotEqual(a, b)
        self.assertEqual(len({a, b}), 2)

    def test_the_screen_refuses_keys_for_a_stream_chair_by_name(self):
        import contextlib
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        h = stream.StreamProc("c1", 1, {"argv": [], "cwd": str(d), "env": {}, "cdir": str(d), "session_id": "s"},
                              lambda *x, **k: None)
        ref = mock.Mock(handle=h)
        occ = mock.Mock(ref=lambda chair, role="current": ref,
                        current_ref=lambda chair, gen, why: contextlib.nullcontext(ref))
        with self.assertRaises(feed.FeedError) as cm:
            feed.keys(occ, "c1", 1, "x")
        self.assertIn("read-only", str(cm.exception))


class SeatTool(SeatBase):
    def test_oc_sets_the_flag_on_another_seat_and_it_persists_for_the_next_restart(self):
        self.occ.busy["cc1"] = ["it has a current occupant"]
        self.adapters["cc1"] = before = ("adapter", "cc1")
        self.seats.apply("oc", "stream", {"name": "cc1", "stream": True})
        self.assertIs(roomconfig.current().stream_of("cc1"), True)
        self.assertIs(self.adapters["cc1"], before)                 # nothing rebuilds until the restart
        self.assertIs(json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["cc1"]["stream"], True)
        to, body, meta = self.rows[-1]
        self.assertEqual((to, meta["event"], meta["old"], meta["new"]), (["cc1"], "seat_stream", False, True))
        self.assertIn("next room restart", body)

    def test_a_bad_ask_changes_nothing(self):
        was, disk = roomconfig.current(), self.path.read_bytes()
        for by, req, status, word in (("oc", {"name": "cc1", "stream": "yes"}, 400, "stream"),
                                      ("oc", {"name": "cc1"}, 400, "needs stream"),
                                      ("oc", {"name": "cxc2", "stream": True}, 400, "stream"),
                                      ("cc1", {"name": "occ", "stream": True}, 403, "holds no OC")):
            with self.subTest(req=req):
                self.refused(by, "stream", req, status, word)
                self.assertIs(roomconfig.current(), was)
                self.assertEqual(self.path.read_bytes(), disk)

    def test_the_seat_tool_offers_it(self):
        tool = mcp.Room.TOOLS["seat"]["properties"]
        self.assertIn("stream", tool["op"]["enum"])
        self.assertEqual(tool["stream"], {"type": "boolean"})


if __name__ == "__main__":
    unittest.main()
