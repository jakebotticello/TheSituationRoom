"""The Codex chair's shoulder-surf: its rollout, read from the path the app-server recorded, drawn as daemon lines.

Every fixture under fixtures/codex/ is SYNTHETIC: the record shapes, order, ids' pairing and token numbers of real Codex rollouts, with every
free-text value, path, account field and id replaced by a stand-in (the release carries no recorded session):
    x1_rollout.jsonl              a whole rollout of a room Codex chair: two turns, each reading the inbox
    probe_excerpt.jsonl           three whole turns: an aborted turn, a declined patch, a request_user_input call
    command_turn_excerpt.jsonl    one whole turn: three shell commands
    direct_mcp_excerpt.jsonl      two direct MCP calls, each written twice (the raw function_call, then its McpToolCall item)
"""
import json
import os
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from unittest import mock

from room import config, db, mcp, rollout, server
from room.server import make_server
from room.store import Store
from room.transcript import TranscriptTailer

FX = pathlib.Path(__file__).parent / "fixtures" / "codex"
X1 = "019c0000-0000-7000-8000-000000000001"


def render(name, since=0):
    return TranscriptTailer(rollout.compact_line, raw_call_id=rollout.raw_call_id).read(str(FX / name), since, 2000)["lines"]


def texts(lines):
    return [ln["text"] for ln in lines]


def spawn_event(log, session_id, path, action="spawn", chair="x1"):
    log.append(frm="room", to=[chair], kind="system", body=f"{action} {chair}",
               meta={"event": "spawn", "chair": chair, "action": action, "session_id": session_id, "rollout": path})


class RenderTest(unittest.TestCase):
    def test_x1s_rollout_shows_what_it_did(self):
        lines = render("x1_rollout.jsonl")
        t = texts(lines)
        self.assertEqual(len(lines), 18)
        self.assertEqual(t.count("[tool_use room.inbox] {\"limit\": 20}"), 2)   # the call the exec script made
        i = t.index("[tool_use room.inbox] {\"limit\": 20}")
        self.assertTrue(t[i + 1].startswith('[tool_result] {"events": [{"id": "room:101"'), t[i + 1])
        self.assertEqual(sum(x.startswith("[tool_use exec] ") for x in t), 3)   # the code-mode scripts themselves
        for want in ("#room: 1 new for you. Call mcp__room__inbox.", "PROJECT=no SKILLS=yes CLEAN=yes",
                     "turn completed in 18.2 s", "Inbox read.", "turn completed in 7.9 s"):
            self.assertIn(want, t)
        self.assertEqual(lines[1]["role"], "user")

    def test_instructions_and_settings_never_render(self):
        """The developer messages, the base instructions and turn settings stay in the file."""
        hidden = []
        for raw in (FX / "x1_rollout.jsonl").read_text(encoding="utf-8").splitlines():
            d = json.loads(raw)
            p = d.get("payload") or {}
            if d["type"] == "session_meta":
                hidden.append((p.get("base_instructions") or {}).get("text") if isinstance(p.get("base_instructions"), dict)
                              else p.get("base_instructions"))
            if d["type"] == "response_item" and p.get("type") == "message" and p.get("role") == "developer":
                hidden += [c.get("text") for c in p.get("content") or []]
        hidden = [h for h in hidden if isinstance(h, str) and len(h) > 80]
        self.assertGreaterEqual(len(hidden), 2, "the instrument must find instructions to look for")
        shown = "\n".join(texts(render("x1_rollout.jsonl")))
        for h in hidden:
            self.assertNotIn(h[20:80], shown)
        self.assertNotIn("encrypted_content", shown)

    def test_a_command_renders_once_with_its_exit_code(self):
        t = texts(render("command_turn_excerpt.jsonl"))
        uses = [i for i, x in enumerate(t) if x.startswith("[tool_use shell] ")]
        self.assertEqual(len(uses), 3)
        for i in uses:
            self.assertTrue(t[i + 1].startswith("[tool_result] exit 0"), t[i + 1])
        self.assertIn("[tool_result] exit 0 12:00:00 ET", t)

    def test_a_declined_patch_an_aborted_turn_and_a_question(self):
        t = texts(render("probe_excerpt.jsonl"))
        self.assertEqual(sum(x.startswith("[tool_use patch] ") for x in t), 1)
        self.assertIn("[tool_result] (declined) 1 file(s)", t)
        self.assertIn("turn aborted (interrupted) in 0.4 s", t)
        self.assertEqual(sum(x.startswith("[tool_use request_user_input] ") for x in t), 1)

    def test_a_direct_call_written_twice_renders_once(self):
        t = texts(render("direct_mcp_excerpt.jsonl"))
        self.assertEqual([x.split("]")[0] for x in t if x.startswith("[tool_use")], ["[tool_use cua_repl.js"] * 2)
        self.assertEqual(sum(x.startswith("[tool_result]") for x in t), 2)

    def test_a_page_that_starts_after_the_raw_call_still_skips_its_item(self):
        """The item (line 2) follows its raw call (line 1); a page from line 2 must not draw the call again."""
        t = texts(render("direct_mcp_excerpt.jsonl", since=2))
        self.assertEqual(sum(x.startswith("[tool_use") for x in t), 1)          # only the second call's raw line

    def test_prefix_and_page_readers_keep_independent_positions_across_checkpoints(self):
        raw = {"type": "response_item", "payload": {"type": "function_call", "call_id": "earlier-call",
                                                      "name": "fixture", "arguments": "{}"}}
        records = [raw] + [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "AgentMessage", "id": f"message-{n}", "content": [{"text": f"line {n}"}]}}}
            for n in range(1, 600)]
        records.append({"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "McpToolCall", "id": "earlier-call", "server": "fixture", "tool": "fixture"}}})
        records += [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "AgentMessage", "id": f"after-{n}", "content": [{"text": f"after {n}"}]}}}
            for n in range(3)]
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "prefix.jsonl")
            path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
            warm = TranscriptTailer(rollout.compact_line, raw_call_id=rollout.raw_call_id)
            warm.read(str(path), limit=2)
            got = warm.read(str(path), since=599, limit=3)
            self.assertEqual((got["cursor"], got["total"]), (603, 604))
            self.assertEqual(texts(got["lines"]), ["line 599", "after 0", "after 1"])
            self.assertEqual(warm._files[str(path)]["_calls"], {"earlier-call"})
            self.assertNotIn("lines", warm._files[str(path)])
            cold = TranscriptTailer(rollout.compact_line, max_bytes=0, raw_call_id=rollout.raw_call_id)
            self.assertEqual(cold.read(str(path), since=599, limit=3)["lines"], got["lines"])
            self.assertEqual((cold._files, cold._locks), ({}, {}))

    def test_repeated_late_pages_read_only_the_checkpoint_window(self):
        records = [{"type": "response_item", "payload": {"type": "function_call", "call_id": "earlier",
                                                           "name": "fixture", "arguments": "{}"}}]
        records += [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "AgentMessage", "id": f"message-{n}", "content": [{"text": str(n)}]}}} for n in range(1, 4096)]
        records += [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "McpToolCall", "id": "earlier", "server": "fixture", "tool": "fixture"}}},
            {"type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "AgentMessage", "id": "last", "content": [{"text": "last"}]}}}]
        reads, real_open = [], open

        class Counted:
            def __init__(self, reader):
                self.reader = reader

            def __getattr__(self, name):
                return getattr(self.reader, name)

            def __enter__(self):
                self.reader.__enter__()
                return self

            def __exit__(self, *args):
                return self.reader.__exit__(*args)

            def readline(self, *args):
                row = self.reader.readline(*args)
                reads.append(len(row))
                return row

        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "long.jsonl")
            path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
            tailer = TranscriptTailer(rollout.compact_line, raw_call_id=rollout.raw_call_id)
            tailer.read(str(path), limit=1)
            for _ in range(2):
                reads.clear()
                with mock.patch("builtins.open", side_effect=lambda *a, **kw: Counted(real_open(*a, **kw))):
                    got = tailer.read(str(path), since=4090, limit=10)
                self.assertEqual(texts(got["lines"]), [str(n) for n in range(4090, 4096)] + ["last"])
                self.assertLess(len(reads), 270, "a warm late page must not read its whole prefix")

    def test_appended_ids_are_indexed_once_after_the_line_completes(self):
        raw = json.dumps({"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "new-call",
                          "name": "fixture", "input": "ARG_CONTENT_MARKER" * 100}}).encode() + b"\n"
        item = {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "McpToolCall", "id": "new-call", "server": "fixture", "tool": "fixture"}}}
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "append.jsonl")
            path.write_bytes(raw[:-2])
            collector = mock.Mock(wraps=rollout.raw_call_id)
            tailer = TranscriptTailer(rollout.compact_line, raw_call_id=collector)
            self.assertEqual(tailer.read(str(path))["total"], 0)
            collector.assert_not_called()
            with path.open("ab") as output:
                output.write(raw[-2:] + (json.dumps(item) + "\n").encode())
            got = tailer.read(str(path))
            self.assertEqual((got["total"], len(got["lines"])), (2, 1))
            self.assertEqual(collector.call_count, 2)
            entry = tailer._files[str(path)]
            self.assertEqual(entry["_calls"], {"new-call"})
            self.assertNotIn("ARG_CONTENT_MARKER", repr(entry))
            retained_bytes = tailer.stats()["cache_bytes"]
            collector.reset_mock()
            self.assertEqual(tailer.read(str(path), since=1)["lines"], [])
            collector.assert_not_called()
            self.assertEqual(tailer.stats()["cache_bytes"], retained_bytes)

    def test_replacement_and_truncation_discard_the_old_ids(self):
        def call(identity):
            return {"type": "response_item", "payload": {"type": "function_call", "call_id": identity,
                                                          "name": "fixture", "arguments": "{}"}}

        def item(identity):
            return {"type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "McpToolCall", "id": identity, "server": "fixture", "tool": "fixture"}}}

        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "reset.jsonl")
            for reset in ("truncate", "replace"):
                with self.subTest(reset=reset):
                    path.write_text("".join(json.dumps(call("old")) + "\n" for _ in range(20)), encoding="utf-8")
                    tailer = TranscriptTailer(rollout.compact_line, raw_call_id=rollout.raw_call_id)
                    tailer.read(str(path))
                    content = "".join(json.dumps(row) + "\n" for row in (call("new"), item("old"), item("new")))
                    replacement = pathlib.Path(directory, "replacement.jsonl") if reset == "replace" else path
                    replacement.write_text(content, encoding="utf-8")
                    if reset == "replace":
                        os.replace(replacement, path)
                    got = tailer.read(str(path))
                    self.assertEqual(tailer._files[str(path)]["_calls"], {"new"})
                    self.assertEqual(sum(text.startswith("[tool_use") for text in texts(got["lines"])), 2)

    def test_an_unknown_item_type_is_named_not_dropped(self):
        d = {"timestamp": "2026-09-23T16:00:00Z", "type": "event_msg",
             "payload": {"type": "item_completed", "item": {"type": "HologramCall", "id": "exec-x"}}}
        self.assertEqual(rollout.compact_line(d, 0, {"lines": []})["text"], "[HologramCall]")

    def test_a_claude_transcript_reads_as_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "s.jsonl")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "assistant", "timestamp": "t", "message": {"role": "assistant", "content": [
                    {"type": "text", "text": "hello"}, {"type": "tool_use", "name": "Read", "input": {"file_path": "x"}}]}}) + "\n")
            out = TranscriptTailer().read(p)["lines"]
        self.assertEqual([ln["text"] for ln in out], ['hello\n[tool_use Read] {"file_path": "x"}'])


class LocateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.row = {"chair": "x1", "instance": "x1", "vendor": "codex", "session_id": X1}
        self.path = str(FX / "x1_rollout.jsonl")

    def test_the_recorded_path_is_read(self):
        spawn_event(self.log, X1, self.path)
        self.assertEqual(rollout.locate(self.log, self.row), self.path)

    def test_the_newest_spawn_or_resume_for_this_session_wins(self):
        spawn_event(self.log, X1, str(FX / "probe_excerpt.jsonl"))
        spawn_event(self.log, X1, self.path, action="resume")
        spawn_event(self.log, "another-thread", str(FX / "command_turn_excerpt.jsonl"))   # newest, not ours
        self.assertEqual(rollout.locate(self.log, self.row), self.path)

    def test_a_handoff_successor_is_found_by_its_candidate_event(self):
        """A promoted candidate has no `spawn` event, only `occupant_candidate` carrying its session and rollout (Stew g34)."""
        self.log.append(frm="room", to=["x1"], kind="system", body="cand",
                        meta={"event": "occupant_candidate", "chair": "x1", "session_id": X1, "rollout": self.path})
        self.assertEqual(rollout.locate(self.log, self.row), self.path)

    def test_the_newest_recorded_path_wins_and_a_candidate_without_one_does_not_hide_it(self):
        spawn_event(self.log, X1, str(FX / "probe_excerpt.jsonl"))
        self.log.append(frm="room", to=["x1"], kind="system", body="cand",
                        meta={"event": "occupant_candidate", "chair": "x1", "session_id": X1, "rollout": self.path})
        self.log.append(frm="room", to=["x1"], kind="system", body="cand",
                        meta={"event": "occupant_candidate", "chair": "x1", "session_id": X1, "rollout": None})
        self.assertEqual(rollout.locate(self.log, self.row), self.path)          # newest event WITH a path
        self.log.append(frm="room", to=["x1"], kind="system", body="other",
                        meta={"event": "occupant_activated", "chair": "x1", "session_id": X1, "rollout": "ignored"})
        self.assertEqual(rollout.locate(self.log, self.row), self.path)          # an activation is not read as a spawn

    def test_no_recorded_rollout_names_its_branch(self):
        with self.assertRaisesRegex(rollout.NotRecorded, "^rollout not recorded for x1: no spawn event for session " + X1[:8] + "$"):
            rollout.locate(self.log, self.row)
        spawn_event(self.log, "another-thread", self.path)                       # a spawn, but not this session's
        with self.assertRaisesRegex(rollout.NotRecorded, "no spawn event for session"):
            rollout.locate(self.log, self.row)
        spawn_event(self.log, X1, None)                                          # spawned before the field existed
        with self.assertRaisesRegex(rollout.NotRecorded, "^rollout not recorded for x1: its spawn event has no rollout path$"):
            rollout.locate(self.log, self.row)

    def test_a_missing_file_is_named_with_its_path(self):
        gone = str(FX / "no_such_rollout.jsonl")
        spawn_event(self.log, X1, gone)
        with self.assertRaisesRegex(rollout.NotRecorded, "^rollout missing: "):
            rollout.locate(self.log, self.row)


class RouteTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.srv = make_server(self.store, "t", port=0, room=mcp.Room(self.store, self.log, "T_arc"))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.store.roster = [{"chair": "x1", "instance": "x1", "origin": "room", "vendor": "codex", "session_id": X1,
                              "cwd": r"C:\nowhere\x1"}]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def get(self, chair="x1"):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.port}/api/chair/{chair}/transcript?since=0&limit=200", headers={"X-Room-Token": "t"})) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_a_codex_chair_is_served_its_rollout(self):
        spawn_event(self.log, X1, str(FX / "x1_rollout.jsonl"))
        code, body = self.get()
        self.assertEqual(code, 200)
        self.assertIn("PROJECT=no SKILLS=yes CLEAN=yes", texts(body["lines"]))
        self.assertEqual(body["session_id"], X1)

    def test_the_fallback_is_a_404_naming_its_case(self):
        code, body = self.get()
        self.assertEqual(code, 404)
        self.assertIn("rollout not recorded for x1", json.dumps(body))
        spawn_event(self.log, X1, str(FX / "gone.jsonl"))
        code, body = self.get()
        self.assertEqual(code, 404)
        self.assertIn("rollout missing: ", json.dumps(body))

    def test_a_claude_chair_is_still_served_its_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, config.PROJECTS_DIR = config.PROJECTS_DIR, pathlib.Path(tmp)
            try:
                cwd, sid = r"C:\work\c1", "75766ed8-0000-0000-0000-000000000000"
                d = pathlib.Path(tmp) / "C--work-c1"
                d.mkdir()
                (d / f"{sid}.jsonl").write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "hi"}}) + "\n",
                                               encoding="utf-8")
                self.store.roster.append({"chair": "c1", "instance": "c1", "origin": "room", "vendor": "claude",
                                          "session_id": sid, "cwd": cwd})
                code, body = self.get("c1")
            finally:
                config.PROJECTS_DIR = old
        self.assertEqual(code, 200)
        self.assertEqual(texts(body["lines"]), ["hi"])

    def test_a_claude_chairs_missing_transcript_is_no_activity_just_after_its_spawn_and_an_error_later(self):
        """oc#200: a Claude chair writes no transcript until its first turn, so the Huddle's Activity lane read an error
        for a chair that was only starting. Under TRANSCRIPT_GRACE_S from its spawn it is an empty read; after, a 404."""
        def stamp(age_s):
            return (datetime.now(config.ET) - timedelta(seconds=age_s)).strftime("%Y-%m-%d %H:%M:%S") + " ET   [WH clock]"
        with tempfile.TemporaryDirectory() as tmp:
            old, config.PROJECTS_DIR = config.PROJECTS_DIR, pathlib.Path(tmp)
            try:
                row = {"chair": "c2", "instance": "c2", "origin": "room", "vendor": "claude",
                       "session_id": "75766ed8-1111-1111-1111-000000000000", "cwd": r"C:\work\c2", "spawned_at": stamp(5)}
                self.store.roster.append(row)
                code, body = self.get("c2")
                self.assertEqual((code, body["lines"], body["cursor"], body["total"]), (200, [], 0, 0))
                row["spawned_at"] = stamp(server.TRANSCRIPT_GRACE_S + 30)
                self.assertEqual(self.get("c2")[0], 404)
                row["spawned_at"] = None
                self.assertEqual(self.get("c2")[0], 404, "no recorded spawn time: still an error")
            finally:
                config.PROJECTS_DIR = old


if __name__ == "__main__":
    unittest.main()
