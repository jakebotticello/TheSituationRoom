"""tools/seam_run.py's git_state (oc 199175): HEAD plus the sha256 of every path `git status` lists, captured at run start."""
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import tempfile
import types
import unittest
from unittest import mock

SEAM_RUN = pathlib.Path(__file__).resolve().parents[2] / "tools" / "seam_run.py"


def load():
    spec = importlib.util.spec_from_file_location("seam_run_under_test", SEAM_RUN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)             # main() is guarded: importing arms nothing and runs nothing
    return mod


def sha(data):
    return hashlib.sha256(data).hexdigest()


class GitState(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.wt = pathlib.Path(self._tmp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        for name, data in (("keep.py", b"keep"), ("edit.py", b"one"), ("gone.py", b"bye"), ("old.py", b"moved")):
            (self.wt / name).write_bytes(data)
        self.git("add", ".")
        self.git("commit", "-q", "-m", "base")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.wt), *args], capture_output=True, check=True).stdout.decode().strip()

    def test_a_clean_tree_is_head_and_no_files(self):
        head, files = load().git_state(self.wt)
        self.assertEqual((head, files), (self.git("rev-parse", "HEAD"), {}))

    def test_modified_untracked_deleted_and_renamed_paths_are_each_hashed(self):
        (self.wt / "edit.py").write_bytes(b"two")
        (self.wt / "sub").mkdir()
        (self.wt / "sub" / "new.py").write_bytes(b"fresh")
        (self.wt / "gone.py").unlink()
        self.git("mv", "old.py", "renamed.py")
        head, files = load().git_state(self.wt)
        self.assertEqual(head, self.git("rev-parse", "HEAD"))
        self.assertEqual(files, {"edit.py": sha(b"two"), "sub/new.py": sha(b"fresh"), "gone.py": "absent",
                                 "renamed.py": sha(b"moved")})

    def test_git_that_cannot_say_raises_instead_of_recording_unknown_bytes(self):
        with tempfile.TemporaryDirectory() as bare, self.assertRaises(subprocess.CalledProcessError):
            load().git_state(bare)


class FailingIds(unittest.TestCase):
    """oc#276: the ids of everything that failed come from the result's own records, so a tool that cuts a long output's
    middle cannot lose a name, and the receipt carries the same list."""

    def run_inner(self):
        class Inner(unittest.TestCase):
            def test_a_fail(self):
                self.fail("x")

            def test_b_error(self):
                raise RuntimeError("y")

            def test_c_pass(self):
                pass

            def test_d_family(self):
                for p in ("a", "b", "c"):
                    with self.subTest(p=p):
                        self.assertEqual(p, "a")                     # b and c fail, a passes

            @unittest.expectedFailure
            def test_e_unexpected(self):
                pass
        return unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(unittest.defaultTestLoader.loadTestsFromTestCase(Inner))

    def test_a_fail_an_error_distinct_subtests_and_an_unexpected_pass_are_named_sorted_and_without_the_passes(self):
        ids = load().failing_ids(self.run_inner())
        stem = f"{__name__}.FailingIds.run_inner.<locals>.Inner"
        self.assertEqual(ids, sorted([f"{stem}.test_a_fail", f"{stem}.test_b_error", f"{stem}.test_d_family (p='b')",
                                      f"{stem}.test_d_family (p='c')", f"{stem}.test_e_unexpected"]))

    def test_a_duplicate_record_is_named_once_and_a_green_run_names_nothing(self):
        mod, result = load(), self.run_inner()
        result.failures.append(result.failures[0])
        self.assertEqual(len(mod.failing_ids(result)), len(set(mod.failing_ids(result))))
        self.assertEqual(len(mod.failing_ids(result)), 5)
        green = unittest.TextTestRunner(stream=io.StringIO()).run(unittest.TestSuite())
        self.assertEqual(mod.failing_ids(green), [])

    def test_every_name_of_a_long_run_is_listed_and_rides_in_the_receipt(self):
        mod = load()
        many = types.SimpleNamespace(
            testsRun=60, failures=[(types.SimpleNamespace(id=lambda n=n: f"m.C.t{n:02d}"), "tb") for n in range(60)],
            errors=[], skipped=[], unexpectedSuccesses=[], wasSuccessful=lambda: False)
        self.assertEqual(mod.failing_ids(many), [f"m.C.t{n:02d}" for n in range(60)])
        with tempfile.TemporaryDirectory() as out:
            mod.RECEIPTS = pathlib.Path(out)
            nonce = "ab" * 16
            with mock.patch.dict(os.environ, {"SEAM_RUN_ID": nonce}):
                mod.write_receipt(many, True, ("h" * 40, {}), "2026-12-12T00:00:00+00:00")
            row = json.loads((pathlib.Path(out) / f"{nonce}.json").read_text(encoding="utf-8"))
        self.assertEqual((row["failed"], row["failures"]), (mod.failing_ids(many), 60))
        self.assertEqual(row["started_at"], "2026-12-12T00:00:00+00:00")


class Roots(unittest.TestCase):
    def test_the_tools_dirs_derive_from_its_own_checkout_and_match_the_one_the_room_reads(self):
        """P49-15 D-Q: no owner path is a literal; the receipts dir the tool writes is the one seam_gate checks."""
        from room import config, seam_gate
        mod = load()
        self.assertEqual(mod.REPO, pathlib.Path(__file__).resolve().parents[2])
        # The room reads receipts under config.SOURCE_ROOT, which a runner's env (ROOM_PROJECT_DIR) can point
        # elsewhere; pin it to this checkout so the test measures the layout, not the runner's env.
        with mock.patch.object(config, "SOURCE_ROOT", mod.REPO):
            self.assertEqual(mod.RECEIPTS, seam_gate.receipts_dir())


if __name__ == "__main__":
    unittest.main()
