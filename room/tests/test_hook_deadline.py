"""oc#147: the PreToolUse hook has ONE wall deadline, from before its stdin read through the response body. A stalled stdin
or a response trickling under the socket timeout still ends in exactly one complete deny before the vendor's fail-open.

    python -m unittest room.tests.test_hook_deadline
"""
import io
import json
import os
import pathlib
import subprocess
import sys
import time
import unittest
from unittest import mock

from room import hook_pretooluse
from room.tests import hook_room

HOOK = pathlib.Path(hook_pretooluse.__file__)


class Trickle(hook_room.Proving):
    """A room that proves itself, then answers the call with a response that never stalls for a whole socket timeout: one byte every
    0.3 s, under a promised length."""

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


def env(**extra):
    base = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
    return {**base, "ROOM_CHAIR": "c1", "ROOM_CHAIR_TOKEN": "t", "ROOM_ID": hook_room.ROOM, "ROOM_HOOK_DEADLINE_S": "1", **extra}


class WallDeadline(unittest.TestCase):
    def verdict(self, p, started, stalled=False):
        if stalled:           # communicate() closes stdin, which is no stall at all: read stdout to its end, stdin held open
            out = p.stdout.read()
            p.wait(timeout=15)
            p.stdin.close()
        else:
            out, _ = p.communicate(timeout=15)
        took = time.monotonic() - started
        lines = out.decode("utf-8").splitlines()
        self.assertEqual(len(lines), 1, out)                       # exactly one complete verdict, never two
        return json.loads(lines[0])["hookSpecificOutput"], p.returncode, took

    def test_a_stalled_stdin_is_one_deny_at_the_deadline(self):
        started = time.monotonic()
        p = subprocess.Popen([sys.executable, str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env(ROOM_URL="http://127.0.0.1:9"))
        out, rc, took = self.verdict(p, started, stalled=True)     # nothing written to its stdin, which stays open
        self.assertEqual((out["permissionDecision"], rc), ("deny", 0))
        self.assertIn(hook_pretooluse.NOT_ASKED, out["permissionDecisionReason"])     # Fable F5: no call was ever sent
        self.assertNotIn(hook_pretooluse.PENDING, out["permissionDecisionReason"])
        self.assertLess(took, 6)

    def test_a_response_trickling_under_the_socket_timeout_is_one_deny_at_the_deadline(self):
        url = hook_room.serve(self, Trickle)
        started = time.monotonic()
        p = subprocess.Popen([sys.executable, str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env(ROOM_URL=url))
        p.stdin.write(json.dumps({"tool_name": "Read", "tool_input": {}}).encode("utf-8"))
        p.stdin.close()
        out, rc, took = self.verdict(p, started)
        self.assertEqual((out["permissionDecision"], rc), ("deny", 0))
        self.assertIn(hook_pretooluse.PENDING, out["permissionDecisionReason"])
        self.assertLess(took, 6)                                 # not the ~9 s the server keeps trickling for

    def test_the_verdict_is_written_once(self):
        """The watchdog and the main path race for stdout: whichever is second writes nothing."""
        hook_pretooluse._out["done"] = False
        with mock.patch.object(sys, "stdout", io.StringIO()) as out:
            self.assertTrue(hook_pretooluse.emit("allow", "a"))
            self.assertFalse(hook_pretooluse.emit("deny", "b"))
        self.assertEqual(len(out.getvalue().splitlines()), 1)


class Broken(io.StringIO):
    def write(self, s):
        raise OSError("closed")

    def flush(self):
        raise OSError("closed")


class HardExit(unittest.TestCase):
    """Fable F1-F4 (oc room:195380): the watchdog's exit never hangs on a log line or a lost emit, and a verdict that never
    reached stdout is exit 2, the vendor's blocking deny."""

    def setUp(self):
        hook_pretooluse._out.update(done=False, sent=False, posted=False)

    def expire(self, **patches):
        with (mock.patch.object(hook_pretooluse.os, "_exit") as leave, mock.patch.object(sys, "stderr", patches.get("stderr", io.StringIO())),
              mock.patch.object(sys, "stdout", patches.get("stdout", io.StringIO())) as out):
            hook_pretooluse._expire(1)
        return leave.call_args.args[0], out

    def test_a_broken_stderr_does_not_skip_the_exit(self):
        code, out = self.expire(stderr=Broken())
        self.assertEqual(code, 0)                                    # the verdict was written whole
        self.assertEqual(len(out.getvalue().splitlines()), 1)

    def test_the_exit_runs_when_the_main_path_already_emitted(self):
        with mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertTrue(hook_pretooluse.emit("deny", "main got there first"))
        code, out = self.expire()
        self.assertEqual((code, out.getvalue()), (0, ""))            # lost the emit, still exits, writes nothing more

    def test_a_failed_stdout_write_exits_2_never_0(self):
        code, _ = self.expire(stdout=Broken())
        self.assertEqual(code, 2)

    def test_a_lock_held_behind_a_hung_print_exits_2_after_the_wait(self):
        hook_pretooluse._out["lock"].acquire()
        self.addCleanup(hook_pretooluse._out["lock"].release)
        with mock.patch.object(hook_pretooluse, "LOCK_WAIT_S", 0.1):
            code, out = self.expire()
        self.assertEqual((code, out.getvalue()), (2, ""))

    def test_run_exits_2_with_the_reason_on_stderr_when_no_verdict_reached_stdout(self):
        err = io.StringIO()
        with (mock.patch.object(hook_pretooluse, "main", return_value=0), mock.patch.object(sys, "stderr", err)):
            self.assertEqual(hook_pretooluse.run(), 2)
        self.assertIn("no verdict reached stdout", err.getvalue())

    def test_deny_never_raises_on_a_broken_stderr(self):
        with mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", Broken()):
            self.assertEqual(hook_pretooluse.deny("x"), 0)

    def test_a_failed_write_leaves_the_fallback_exit_not_a_hang(self):
        with mock.patch.object(sys, "stdout", Broken()), mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertFalse(hook_pretooluse.emit("allow", "a"))
            self.assertFalse(hook_pretooluse._out["sent"])


if __name__ == "__main__":
    unittest.main()
