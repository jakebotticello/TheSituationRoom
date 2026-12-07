"""P23-206 stage 2 (S2.2a): the SessionStart receipt hook (room/hook_codex_session.py) and the POSITIVE TRIPWIRES the step-1 inspection relies
on: a hook that ran leaves a file, shown here by running the real registered command in exactly the inspection's environment. Synthetic
only: temp directories and no Codex process.

    python -m unittest room.tests.test_hook_codex_session
"""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import tomllib
import unittest

from room import codex_pane, hook_codex, hook_codex_session

HOOKS = pathlib.Path(hook_codex.__file__).parent
SCRIPT, SESSION = (HOOKS / "hook_codex.py").as_posix(), (HOOKS / "hook_codex_session.py").as_posix()
EVENT = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo hi"}, "session_id": "s1"}


def registered_command(event, script):
    """The command string the room registers for `event`, read back out of its own table."""
    return codex_pane.registered("python", script, SESSION)[event][1]


def step1_env(evidence):
    """The inspection's environment: no ROOM_* but the two tripwires."""
    base = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
    return dict(base, ROOM_HOOK_LOG=os.path.join(evidence, "hooklog.jsonl"), ROOM_CHAIR_DIR=os.path.join(evidence, "chairdir"))


class Receipt(unittest.TestCase):
    def test_only_the_named_string_fields_survive_and_the_rest_of_the_payload_never_does(self):
        raw = json.dumps({"session_id": "s1", "cwd": "C:/w", "transcript_path": "C:/r.jsonl", "source": "startup", "model": 5,
                          "prompt": "SECRETTEXT", "extra": {"a": 1}}).encode()
        got = hook_codex_session.receipt_of(raw, now=7.0)
        self.assertEqual(got, {"session_id": "s1", "cwd": "C:/w", "transcript_path": "C:/r.jsonl", "source": "startup", "at": 7.0,
                               "pid": os.getpid()})
        self.assertNotIn("SECRETTEXT", json.dumps(got))

    def test_unreadable_input_still_makes_a_receipt_with_no_session_id(self):
        for raw in (b"", b"{not json", b"[1]", b"\xff\xfe"):
            with self.subTest(raw=raw):
                got = hook_codex_session.receipt_of(raw, now=1.0)
                self.assertNotIn("session_id", got)
                self.assertEqual(set(got), {"at", "pid"})

    def test_a_long_value_is_capped(self):
        got = hook_codex_session.receipt_of(json.dumps({"session_id": "x" * 5000}).encode())
        self.assertEqual(len(got["session_id"]), hook_codex_session.CAP)


class Tripwires(unittest.TestCase):
    """The step-1 evidence is only evidence if each hook, when it runs, leaves something. Run the REAL registered command."""
    def setUp(self):
        if not shutil.which("python"):
            self.skipTest("no bare `python` on PATH, which is what the hook command names")
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "chairdir").mkdir()
        self.env = step1_env(str(self.tmp))

    def run_cmd(self, command, stdin):
        return subprocess.run(command, shell=True, input=stdin, capture_output=True, env=self.env, timeout=60)

    def test_the_session_hook_leaves_its_receipt_with_a_session_id(self):
        done = self.run_cmd(registered_command("SessionStart", SESSION), json.dumps({"session_id": "s9", "cwd": "C:/w"}).encode())
        self.assertEqual((done.returncode, done.stdout), (0, b""))
        self.assertEqual(json.loads((self.tmp / "chairdir" / "codex_session.json").read_text(encoding="utf-8"))["session_id"], "s9")
        self.assertEqual([p.name for p in (self.tmp / "chairdir").iterdir()], ["codex_session.json"])      # no temp file left behind

    def test_the_session_hook_leaves_the_file_even_with_unreadable_stdin(self):
        done = self.run_cmd(registered_command("SessionStart", SESSION), b"\xff garbage")
        self.assertEqual(done.returncode, 0)
        self.assertNotIn("session_id", json.loads((self.tmp / "chairdir" / "codex_session.json").read_text(encoding="utf-8")))

    def test_each_approval_hook_denies_and_logs_in_the_inspection_environment(self):
        for event in hook_codex.EVENTS:
            with self.subTest(event=event):
                log = self.tmp / "hooklog.jsonl"
                log.unlink(missing_ok=True)
                done = self.run_cmd(registered_command(event, SCRIPT), json.dumps(dict(EVENT, hook_event_name=event)).encode())
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(json.loads(done.stdout)["hookSpecificOutput"].get("permissionDecision")
                                 or json.loads(done.stdout)["hookSpecificOutput"]["decision"]["behavior"], "deny")
                (line,) = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
                self.assertEqual((line["event"], line["decision"]), (event, "deny"))

    def test_the_tripwires_start_absent_so_a_hit_means_a_hook_ran(self):
        self.assertFalse((self.tmp / "hooklog.jsonl").exists())
        self.assertEqual(list((self.tmp / "chairdir").iterdir()), [])


class Refusals(unittest.TestCase):
    def test_the_wrong_event_or_extra_arguments_exit_2_and_write_nothing(self):
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.dict(os.environ, {"ROOM_CHAIR_DIR": d}):
            for argv in (["x"], ["x", "PreToolUse"], ["x", "SessionStart", "y"]):
                with self.subTest(argv=argv):
                    self.assertEqual(hook_codex_session.run(argv, stdin=_Stream(b"{}")), 2)
            self.assertEqual(os.listdir(d), [])

    def test_no_chair_dir_writes_nothing_and_exits_0(self):
        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ROOM_CHAIR_DIR", None)
            self.assertEqual(hook_codex_session.run(["x", "SessionStart"], stdin=_Stream(b"{}")), 0)

    def test_an_unwritable_chair_dir_exits_0_with_no_receipt(self):
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.dict(os.environ, {"ROOM_CHAIR_DIR": os.path.join(d, "missing")}):
            self.assertEqual(hook_codex_session.run(["x", "SessionStart"], stdin=_Stream(b"{}")), 0)


class _Stream:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


import unittest.mock  # noqa: E402  (used above through unittest.mock.patch)

if __name__ == "__main__":
    unittest.main()
