"""room.testrun: one board file per test file, against throwaway test modules in a temp package.

    python -m room.testrun testrun
"""
import contextlib
import io
import json
import pathlib
import secrets
import subprocess
import sys
import tempfile
import unittest

from room import testrun

OK = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): pass\n"
RED = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): self.fail('red')\n"
BROKEN = "import no_such_module_anywhere\n"


class TestRun(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.top = pathlib.Path(self._tmp.name)
        self.pkg = "tr_" + secrets.token_hex(4)            # a package name no other run has imported
        self.tests = self.top / self.pkg / "tests"
        self.tests.mkdir(parents=True)
        (self.top / self.pkg / "__init__.py").write_text("", encoding="utf-8")
        (self.tests / "__init__.py").write_text("", encoding="utf-8")
        self.out = self.top / "board"

    def tearDown(self):
        sys.path[:] = [p for p in sys.path if p != str(self.top)]
        self._tmp.cleanup()

    def run_board(self, *labels):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return testrun.main(list(labels), tests=self.tests, out=self.out, top=self.top)

    def row(self, label):
        return json.loads((self.out / f"room.{label}.json").read_text(encoding="utf-8"))

    def test_one_file_per_test_file_with_the_contract_shape(self):
        (self.tests / "test_green.py").write_text(OK, encoding="utf-8")
        (self.tests / "test_red.py").write_text(RED, encoding="utf-8")
        self.assertEqual(self.run_board(), 1)                               # a red suite fails the run
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["room.green.json", "room.red.json"])
        g, r = self.row("green"), self.row("red")
        self.assertEqual(set(g), {"suite", "section", "label", "passed", "total", "ok", "ran_at", "checkout", "revision", "dirty"})
        self.assertEqual(g["checkout"], str(self.top.resolve()))
        self.assertEqual((g["revision"], g["dirty"]), ("", True), "no git here: unknown revision, never trusted as clean")
        self.assertEqual((g["suite"], g["section"], g["label"], g["passed"], g["total"], g["ok"]), ("room.green", "room", "green", 2, 2, True))
        self.assertEqual((r["passed"], r["total"], r["ok"]), (1, 2, False))

    def test_provenance_names_the_checkout_its_head_and_whether_it_was_dirty(self):
        repo = self.top / "repo"
        repo.mkdir()
        git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                        capture_output=True, text=True, check=True).stdout.strip()
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "c")
        self.assertEqual(testrun.provenance(repo),
                         {"checkout": str(repo.resolve()), "revision": git("rev-parse", "HEAD"), "dirty": False})
        (repo / "new.py").write_text("x = 1\n", encoding="utf-8")
        self.assertTrue(testrun.provenance(repo)["dirty"], "an untracked file is a change to what ran")

    def test_all_green_exits_0_and_labels_select(self):
        (self.tests / "test_green.py").write_text(OK, encoding="utf-8")
        (self.tests / "test_red.py").write_text(RED, encoding="utf-8")
        self.assertEqual(self.run_board("green"), 0)
        self.assertFalse((self.out / "room.red.json").exists())
        self.assertEqual(self.run_board("nosuch"), 2)

    def test_a_file_that_will_not_import_is_a_red_row_not_a_missing_one(self):
        (self.tests / "test_broken.py").write_text(BROKEN, encoding="utf-8")
        self.assertEqual(self.run_board(), 1)
        self.assertFalse(self.row("broken")["ok"])

    def test_a_syntax_error_is_a_red_row_and_the_run_goes_on(self):
        """Fable on P10-7: a SyntaxError escapes the loader, so the run crashed and the old green row stayed on disk."""
        (self.tests / "test_a_broken.py").write_text("def (:\n", encoding="utf-8")
        (self.tests / "test_z_green.py").write_text(OK, encoding="utf-8")
        (self.out).mkdir()
        (self.out / "room.a_broken.json").write_text('{"ok": true}', encoding="utf-8")        # yesterday's green
        self.assertEqual(self.run_board(), 1)
        broken = self.row("a_broken")
        self.assertEqual((broken["ok"], broken["total"]), (False, 0))
        self.assertIn("SyntaxError", broken["error"])
        self.assertTrue(self.row("z_green")["ok"], "the file after it still ran")

    def test_the_last_run_replaces_the_row(self):
        (self.tests / "test_flip.py").write_text(RED, encoding="utf-8")
        self.run_board()
        self.assertFalse(self.row("flip")["ok"])
        sys.modules.pop(f"{self.pkg}.tests.test_flip", None)
        (self.tests / "test_flip.py").write_text(OK, encoding="utf-8")
        self.run_board()
        self.assertTrue(self.row("flip")["ok"])
        self.assertEqual(len(list(self.out.iterdir())), 1)                  # last result only, no history


if __name__ == "__main__":
    unittest.main()
