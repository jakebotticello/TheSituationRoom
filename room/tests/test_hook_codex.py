"""P23-206: the Codex pane's approval hook (room/hook_codex.py). Synthetic only: a stand-in room (hook_room.Proving) on an ephemeral
loopback port, a synthetic token; no live file, port or credential, and no Codex process.

    python -m unittest room.tests.test_hook_codex
"""
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from unittest import mock

from room import approve, config, hook_codex, hook_pretooluse
from room.tests import hook_room

HOOK = pathlib.Path(hook_codex.__file__)
EVENT = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo hi"}, "session_id": "s1",
         "turn_id": "t9", "tool_use_id": "u1", "cwd": "C:/work", "permission_mode": "default", "transcript_path": "x"}


class Answers(hook_room.Proving):
    """A room that records the body of the real call and answers with `reply_json`."""
    reply_json = {"decision": "allow", "reason": "ok", "rung": "L1", "rule": "default", "class": "default", "ask": None}

    def real(self, body):
        self.server.bodies.append(body)
        self.reply(200, json.dumps(self.reply_json).encode())


def serve(test, handler):
    url = hook_room.serve(test, handler)
    test.last_server.bodies = []
    return url


class Broken(io.StringIO):
    def write(self, s):
        raise OSError("closed")

    def flush(self):
        raise OSError("closed")


class Base(unittest.TestCase):
    def setUp(self):
        hook_codex._out.update(done=False, sent=False, posted=False, event=None, seen={})

    def run_hook(self, event, url, stdin=EVENT, **env):
        raw = stdin if isinstance(stdin, bytes) else json.dumps(stdin).encode("utf-8")
        stdin_file = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")
        with (mock.patch.dict(os.environ, hook_room.env(url, **env)), mock.patch.object(sys, "stdin", stdin_file),
              mock.patch.object(sys, "stdout", io.StringIO()) as out, mock.patch.object(sys, "stderr", io.StringIO())):
            self.assertEqual(hook_codex.main(event), 0)
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue().strip() else None


class Shapes(Base):
    def test_a_room_allow_on_pretooluse_prints_nothing_because_codex_rejects_a_printed_allow(self):
        """L1 (codex 0.164.0): `permissionDecision: allow` on PreToolUse is "unsupported", a failed hook. The room's allow is silence."""
        self.assertIsNone(self.run_hook("PreToolUse", serve(self, Answers)))
        self.assertTrue(hook_codex._out["sent"])                                         # a whole verdict was reached: exit 0, not 2

    def test_pretooluse_deny_carries_the_rooms_reason(self):
        class Denies(Answers):
            reply_json = {"decision": "deny", "reason": "ROOM: delete rule #6", "rung": "L1", "rule": "#6", "class": "delete", "ask": None}
        out = self.run_hook("PreToolUse", serve(self, Denies))
        self.assertEqual((out["permissionDecision"], out["permissionDecisionReason"]), ("deny", "ROOM: delete rule #6"))

    def test_permission_request_allow_is_a_bare_behavior_and_deny_carries_the_message(self):
        self.assertEqual(self.run_hook("PermissionRequest", serve(self, Answers)),
                         {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}})
        class Denies(Answers):
            reply_json = {"decision": "deny", "reason": "nope"}
        out = self.run_hook("PermissionRequest", serve(self, Denies))
        self.assertEqual(out, {"hookEventName": "PermissionRequest", "decision": {"behavior": "deny", "message": "nope"}})


class Forwarding(Base):
    def test_only_the_keys_the_room_accepts_are_forwarded_and_the_event_name_is_not(self):
        self.run_hook("PermissionRequest", serve(self, Answers))
        body = self.last_server.bodies[0]
        self.assertTrue(set(body) <= set(approve.PAYLOAD_KEYS))
        self.assertEqual(body, {k: EVENT[k] for k in ("tool_name", "tool_input", "tool_use_id", "session_id", "cwd", "permission_mode")})
        for dropped in ("hook_event_name", "turn_id", "transcript_path"):
            self.assertNotIn(dropped, body)

    def test_a_key_codex_did_not_send_is_left_out_not_invented(self):
        self.run_hook("PermissionRequest", serve(self, Answers), stdin={"tool_name": "Bash", "tool_input": {}})
        self.assertEqual(self.last_server.bodies[0], {"tool_name": "Bash", "tool_input": {}})

    def test_a_proved_room_gets_the_bearer_after_the_proof_only(self):
        self.run_hook("PreToolUse", serve(self, Answers))
        self.assertEqual([p for p, _ in self.last_server.seen], ["/api/chair/prove", "/api/approve"])
        self.assertEqual([a for _, a in self.last_server.seen], [None, "Bearer t"])


class DenyOnAnyFailure(Base):
    def deny(self, url, event="PreToolUse", **kw):
        out = self.run_hook(event, url, **kw)
        text = out.get("permissionDecision") or out["decision"]["behavior"]
        self.assertEqual(text, "deny")
        return out.get("permissionDecisionReason") or out["decision"]["message"]

    def test_a_squatter_gets_no_bearer_and_nothing_is_asked(self):
        class Squatter(Answers):
            token = "not-the-chair-key"
        why = self.deny(serve(self, Squatter))
        self.assertIn("did not prove itself", why)
        self.assertEqual(self.last_server.seen, [("/api/chair/prove", None)])
        self.assertFalse(hook_codex._out["posted"])

    def test_a_non_200_is_a_deny_even_if_its_json_says_allow(self):
        class Refuses(hook_room.Proving):
            def real(self, body):
                self.reply(403, b'{"decision":"allow","detail":"nope"}')
        self.assertIn("403: nope", self.deny(serve(self, Refuses), "PermissionRequest"))

    def test_an_answer_that_is_not_allow_or_deny_is_a_deny(self):
        for answer, words in (({"decision": "escalate"}, "not allow or deny"), ({"reason": "x"}, "not allow or deny"),
                              ([], "no readable decision"), ("allow", "no readable decision")):
            with self.subTest(answer=answer):
                class Odd(Answers):
                    reply_json = answer
                self.assertIn(words, self.deny(serve(self, Odd)))

    def test_an_unreadable_tool_call_is_a_deny_and_nothing_is_dialed(self):
        for raw in (b"{not json", b"[]", b'"x"'):
            with self.subTest(raw=raw), mock.patch.object(hook_codex.hook_batch, "call") as dial:
                self.assertIn("could not read", self.deny("http://127.0.0.1:9", stdin=raw))
                dial.assert_not_called()

    def test_a_missing_or_malformed_room_setting_is_a_deny(self):
        self.assertIn("not set or malformed", self.deny("http://127.0.0.1:9", ROOM_ID=""))

    def test_a_call_that_began_to_leave_and_stalled_is_a_pending_ask(self):
        class Stall(hook_room.Proving):
            def real(self, body):
                self.close_connection = True
        self.deny(serve(self, Stall))
        self.assertTrue(hook_codex._out["posted"])

    def test_a_200_over_the_cap_is_a_named_deny(self):
        class Huge(hook_room.Proving):
            def real(self, body):
                self.reply(200, b'{"decision":"allow","reason":"' + b"x" * (hook_codex.hook_batch.ANSWER_CAP + 10) + b'"}')
        self.assertIn("bytes and was not read", self.deny(serve(self, Huge)))


class LocalLog(Base):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = pathlib.Path(tmp.name) / "hook.log"

    def lines(self):
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]

    def test_each_verdict_leaves_one_line_keyed_by_the_input_hash_never_its_text(self):
        class Ask(Answers):
            reply_json = {"decision": "allow", "reason": "ok", "rung": "OC", "rule": "#52", "class": "shell write", "ask": "room:7"}
        event = dict(EVENT, tool_input={"command": "echo SECRETTEXT > x"})
        self.run_hook("PermissionRequest", serve(self, Ask), stdin=event, ROOM_HOOK_LOG=str(self.log))
        (line,) = self.lines()
        import hashlib
        want = hashlib.sha256(json.dumps(event["tool_input"], sort_keys=True).encode("utf-8")).hexdigest()
        self.assertEqual({k: line[k] for k in ("event", "decision", "tool", "tool_use_id", "session_id", "input_sha256", "rung", "rule",
                                              "class", "ask")},
                         {"event": "PermissionRequest", "decision": "allow", "tool": "Bash", "tool_use_id": "u1", "session_id": "s1",
                          "input_sha256": want, "rung": "OC", "rule": "#52", "class": "shell write", "ask": "room:7"})
        self.assertNotIn("SECRETTEXT", self.log.read_text(encoding="utf-8"))

    def test_a_deny_is_logged_too(self):
        class Squatter(Answers):
            token = "no"
        self.run_hook("PreToolUse", serve(self, Squatter), ROOM_HOOK_LOG=str(self.log))
        (line,) = self.lines()
        self.assertEqual((line["event"], line["decision"], line["tool"]), ("PreToolUse", "deny", "Bash"))

    def test_no_log_without_the_env_and_an_unwritable_log_never_changes_the_verdict(self):
        self.assertIsNone(self.run_hook("PreToolUse", serve(self, Answers)))             # a room allow: silence
        self.assertFalse(self.log.exists())
        hook_codex._out.update(done=False, sent=False, posted=False, event=None, seen={})
        out = self.run_hook("PreToolUse", serve(self, Answers), ROOM_HOOK_LOG=str(self.log.parent))   # a directory: cannot be opened
        self.assertIsNone(out)


class Registration(unittest.TestCase):
    def test_both_events_register_with_the_explicit_timeout_and_the_event_on_argv(self):
        for event in hook_codex.EVENTS:
            with self.subTest(event=event):
                entry = tomllib.loads("hooks = " + hook_codex.hook_table("python", "C:/r/room/hook_codex.py", event))["hooks"]
                (spec,) = entry
                (hook,) = spec["hooks"]
                self.assertEqual((spec["matcher"], hook["type"], hook["timeout"]), (".*", "command", 300))
                self.assertEqual(hook["command"], f"python C:/r/room/hook_codex.py {event}")      # plain: a quoted one is a PowerShell parse error

    def test_a_part_a_shell_would_read_differently_is_refused_not_quoted(self):
        for bad in ("C:/Program Files/Python/python.exe", "x;y", 'a"b', "$HOME", "a b", ""):
            with self.subTest(part=bad), self.assertRaises(ValueError):
                hook_codex.hook_table(bad, "C:/r/room/hook_codex.py", "PreToolUse")
        with self.assertRaises(ValueError):
            hook_codex.hook_table("python", "C:/My Repo/room/hook_codex.py", "PreToolUse")

    def test_the_registered_command_runs_in_each_shell_codex_may_use(self):
        """The L1 defect: the quoted form exited 1 in PowerShell, which fails the hook open. Run the real command string in every shell
        found, with no room settings, and require the hook's own deny and exit 0."""
        hook = tomllib.loads("h = " + hook_codex.hook_table("python", HOOK.as_posix(), "PreToolUse"))["h"][0]["hooks"][0]["command"]
        base = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
        shells = {"cmd": hook, "powershell": ["powershell", "-NoProfile", "-Command", hook], "pwsh": ["pwsh", "-NoProfile", "-Command", hook]}
        if not shutil.which("python"):
            self.skipTest("no bare `python` on PATH, which is what the hook command names")
        ran = 0
        for name, argv in shells.items():
            if name != "cmd" and not shutil.which(argv[0]):
                continue
            with self.subTest(shell=name):
                done = subprocess.run(argv, shell=name == "cmd", input=json.dumps(EVENT).encode(), capture_output=True, env=base, timeout=60)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
                ran += 1
        self.assertGreaterEqual(ran, 1)

    def test_the_budgets_nest_hold_inside_the_deadline_inside_the_timeout(self):
        self.assertEqual(hook_codex.HOOK_TIMEOUT_S, 300)
        self.assertEqual(hook_codex.HOOK_DEADLINE_S, config.HOOK_DEADLINE_S)
        self.assertLess(config.HOLD_MAX_S, hook_codex.HOOK_DEADLINE_S)
        self.assertLess(hook_codex.HOOK_DEADLINE_S, hook_codex.HOOK_TIMEOUT_S)
        with mock.patch.dict(os.environ, {"ROOM_HOOK_DEADLINE_S": "9999"}):
            self.assertEqual(hook_pretooluse.deadline_s(), config.HOOK_DEADLINE_S)       # the env can only shorten it


class Trickle(hook_room.Proving):
    def real(self, body):
        self.send_response(200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        try:
            for _ in range(30):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.3)
        except OSError:
            pass


def sub_env(**extra):
    base = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
    return {**base, "ROOM_CHAIR": "c1", "ROOM_CHAIR_TOKEN": "t", "ROOM_ID": hook_room.ROOM, "ROOM_HOOK_DEADLINE_S": "1", **extra}


class WallDeadline(unittest.TestCase):
    def start(self, event, url):
        return subprocess.Popen([sys.executable, str(HOOK), event], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=sub_env(ROOM_URL=url))

    def one_verdict(self, p, started, stalled=False):
        if stalled:                                   # stdin stays open and empty: a hook whose event never arrives
            out = p.stdout.read()
            p.wait(timeout=15)
            p.stdin.close()
        else:
            out, _ = p.communicate(timeout=15)
        lines = out.decode("utf-8").splitlines()
        self.assertEqual(len(lines), 1, out)           # exactly one complete verdict, never two
        return json.loads(lines[0])["hookSpecificOutput"], p.returncode, time.monotonic() - started

    def test_a_stalled_stdin_is_one_deny_in_the_events_own_shape_at_the_deadline(self):
        for event in hook_codex.EVENTS:
            with self.subTest(event=event):
                started = time.monotonic()
                out, rc, took = self.one_verdict(self.start(event, "http://127.0.0.1:9"), started, stalled=True)
                self.assertEqual(rc, 0)
                self.assertLess(took, 6)
                if event == "PreToolUse":
                    self.assertEqual(out["permissionDecision"], "deny")
                    self.assertIn(hook_pretooluse.NOT_ASKED, out["permissionDecisionReason"])
                else:
                    self.assertEqual(out["decision"]["behavior"], "deny")
                    self.assertIn(hook_pretooluse.NOT_ASKED, out["decision"]["message"])

    def test_a_response_trickling_under_the_socket_timeout_is_one_deny_at_the_deadline(self):
        url = hook_room.serve(self, Trickle)
        started = time.monotonic()
        p = self.start("PermissionRequest", url)
        p.stdin.write(json.dumps(EVENT).encode("utf-8"))
        p.stdin.close()
        out, rc, took = self.one_verdict(p, started)
        self.assertEqual((out["decision"]["behavior"], rc), ("deny", 0))
        self.assertIn(hook_pretooluse.PENDING, out["decision"]["message"])
        self.assertLess(took, 6)


class Exits(Base):
    def run_main(self, argv, **patches):
        with (mock.patch.object(sys, "stdout", patches.get("stdout", io.StringIO())) as out, mock.patch.object(sys, "stderr", io.StringIO()),
              mock.patch.dict(os.environ, hook_room.env("http://127.0.0.1:9"))):
            code = hook_codex.run(argv)
        return code, out.getvalue()

    def test_the_verdict_is_written_once(self):
        hook_codex._out["event"] = "PermissionRequest"
        with mock.patch.object(sys, "stdout", io.StringIO()) as out:
            self.assertTrue(hook_codex.emit("allow", "a"))
            self.assertFalse(hook_codex.emit("deny", "b"))
        self.assertEqual(len(out.getvalue().splitlines()), 1)

    def test_after_a_silent_pretooluse_allow_a_later_deny_writes_nothing(self):
        hook_codex._out.update(done=False, sent=False, event="PreToolUse", seen={})
        with mock.patch.object(sys, "stdout", io.StringIO()) as out:
            self.assertTrue(hook_codex.emit("allow", "a"))
            self.assertFalse(hook_codex.emit("deny", "the watchdog lost the race"))
        self.assertEqual(out.getvalue(), "")

    def test_an_event_the_hook_does_not_know_is_a_deny_never_a_pass(self):
        for argv in (["hook_codex.py"], ["hook_codex.py", "Bogus"], ["hook_codex.py", "PreToolUse", "extra"]):
            with self.subTest(argv=argv), mock.patch.object(hook_codex.hook_batch, "call") as dial:
                code, out = self.run_main(argv)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
                dial.assert_not_called()

    def test_any_exception_is_a_deny_in_the_events_shape(self):
        with mock.patch.object(hook_codex, "_decide", side_effect=RuntimeError("boom")):
            code, out = self.run_main(["hook_codex.py", "PermissionRequest"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["decision"]["behavior"], "deny")

    def test_a_verdict_that_never_reached_stdout_is_exit_2(self):
        code, out = self.run_main(["hook_codex.py", "PreToolUse"], stdout=Broken())
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
