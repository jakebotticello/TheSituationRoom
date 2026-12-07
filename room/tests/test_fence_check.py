"""tools/fence_check.py: a room passes only when up, identity-matched, one full sha and a descendant of the fence commit.

    python -m unittest room.tests.test_fence_check
"""
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tools import fence_check

SHA_A = "a" * 40
SHA_B = "b" * 40


def row(room_id="r1", **over):
    base = {"id": room_id, "port": 9001, "up": True, "boot_id": "x", "code_ref": SHA_A, "error": None}
    return {**base, **over}


def yes(repo, ancestor, ref):
    return True, ""


class Judge(unittest.TestCase):
    def test_a_descendant_row_passes(self):
        self.assertEqual(fence_check.judge(row(), ".", yes), (True, ""))

    def test_every_other_row_fails_by_name(self):
        cases = {
            "error": row(up=False, error="port 9001 reports room_id 'z', expected 'r1'"),
            "down": row(up=False),
            "unknown ref": row(code_ref="unknown"),
            "short ref": row(code_ref="abc1234"),
            "no ref": row(code_ref=None),
            "upper-case sha": row(code_ref="A" * 40),
        }
        for name, bad in cases.items():
            with self.subTest(name):
                passed, reason = fence_check.judge(bad, ".", yes)
                self.assertFalse(passed)
                self.assertTrue(reason)

    def test_a_row_that_is_not_a_descendant_fails(self):
        self.assertEqual(fence_check.judge(row(), ".", lambda *a: (False, "older"))[0], False)


class Check(unittest.TestCase):
    def test_one_result_per_room_and_an_empty_registry_fails(self):
        out = fence_check.check(".", lambda: [row("a"), row("b", up=False)], yes)
        self.assertEqual([(i, p) for i, p, _ in out], [("a", True), ("b", False)])
        self.assertFalse(fence_check.check(".", lambda: [], yes)[0][1])

    def test_an_unreadable_registry_exits_2_and_a_failed_row_exits_1(self):
        def boom(repo):
            raise OSError("will not read")
        with mock.patch.object(fence_check, "check", boom), mock.patch("builtins.print"):
            self.assertEqual(fence_check.main([]), 2)
        with mock.patch.object(fence_check, "check", lambda repo: [("a", True, ""), ("b", False, "x")]), mock.patch("builtins.print"):
            self.assertEqual(fence_check.main([]), 1)
        with mock.patch.object(fence_check, "check", lambda repo: [("a", True, "")]), mock.patch("builtins.print"):
            self.assertEqual(fence_check.main([]), 0)


class Stopped(unittest.TestCase):
    """P25-2: a room PROVED stopped prints STOPPED with its evidence and has no chair to try; unproved down rooms still FAIL."""
    STOPPED = row("s", up=False, code_ref=None, stopped=True, stopped_why="task Disabled; no pane")

    def test_a_proved_stopped_room_is_stopped_with_its_evidence_and_never_judged_for_a_ref(self):
        out = fence_check.check(".", lambda: [row("a"), self.STOPPED], yes)          # judge would FAIL this row: it is down with no ref
        self.assertEqual(out, [("a", True, ""), ("s", None, "task Disabled; no pane")])

    def test_a_down_room_that_is_not_proved_still_fails_with_its_reason(self):
        out = fence_check.check(".", lambda: [row("d", up=False, stopped_why="its task is 'Ready', not Disabled")], yes)
        self.assertEqual(out[0][:2], ("d", False))

    def test_exit_codes_zero_needs_a_pass_and_no_fail_one_is_a_fail_or_nothing_verified(self):
        stopped = ("s", None, "x")
        self.assertEqual(fence_check.exit_code([("a", True, ""), stopped]), 0)
        self.assertEqual(fence_check.exit_code([stopped, stopped]), 1)             # every room STOPPED: no active room was verified
        self.assertEqual(fence_check.exit_code([("a", True, ""), ("b", False, "x"), stopped]), 1)
        self.assertEqual(fence_check.exit_code([("(none)", False, "empty")]), 1)

    def test_main_prints_stopped_and_exits_by_that_rule(self):
        for results, code in (([("a", True, ""), ("s", None, "ev")], 0), ([("s", None, "ev")], 1)):
            with mock.patch.object(fence_check, "check", lambda repo, r=results: r), mock.patch("builtins.print") as printed:
                self.assertEqual(fence_check.main([]), code)
            self.assertIn(mock.call("STOPPED s: ev"), printed.call_args_list)

    def test_the_builtin_steward_row_is_dropped_unless_it_collides_with_a_registered_id(self):
        builtin = row("steward", builtin=True)
        with mock.patch.object(fence_check.switchboard, "fleet_rows", return_value=[row("a"), builtin]):
            self.assertEqual([r["id"] for r in fence_check._registered_rows()], ["a"])
        with mock.patch.object(fence_check.switchboard, "fleet_rows", return_value=[row("a"), row("steward"), builtin]):
            out = fence_check._registered_rows()
        self.assertEqual([r["id"] for r in out], ["a", "steward", "steward"])
        self.assertIn("both a registry row and the builtin Steward", out[2]["error"])
        self.assertFalse(fence_check.judge(out[2], ".", yes)[0])


class Launch(unittest.TestCase):
    def test_the_documented_script_entry_starts_from_any_cwd(self):
        """`python tools/fence_check.py` as a real subprocess, --help only: no registry read and no probe. A unit import does not
        prove the script launches, since sys.path[0] is tools/ when it is run as a file."""
        with tempfile.TemporaryDirectory() as elsewhere:
            done = subprocess.run([sys.executable, fence_check.__file__, "--help"], cwd=elsewhere,
                                  capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("usage", done.stdout)


class RealGit(unittest.TestCase):
    """The ancestor call against a real repo: positive and negative controls, and a ref git does not know."""

    def git(self, *args):
        return subprocess.run(["git", "-C", self.tmp.name, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "fence")
        self.fence = self.git("rev-parse", "HEAD")
        self.git("commit", "-q", "--allow-empty", "-m", "later")
        self.later = self.git("rev-parse", "HEAD")

    def test_descendant_true_older_false_unknown_false_with_a_reason(self):
        self.assertEqual(fence_check._is_ancestor(self.tmp.name, self.fence, self.later), (True, ""))
        self.assertFalse(fence_check._is_ancestor(self.tmp.name, self.later, self.fence)[0])
        passed, reason = fence_check._is_ancestor(self.tmp.name, self.fence, SHA_B)
        self.assertFalse(passed)
        self.assertIn("could not compare", reason)

    def test_the_fence_commit_is_one_full_sha(self):
        self.assertRegex(fence_check.FENCE_COMMIT, r"[0-9a-f]{40}")


if __name__ == "__main__":
    unittest.main()
