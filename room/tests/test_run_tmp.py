"""tools/run_tmp.py (P23-265): one disposable temp root per test run, a validated delete, and a sweep that takes only completed roots.

    python -m unittest room.tests.test_run_tmp

BASE and ANCHOR are patched into a temp folder; nothing here touches the real Temp/tsar-seam.
"""
import concurrent.futures
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tools import run_tmp

HOUR = 3600
OTHER_ID = "f" * 32


def junction(link, target):
    """A directory junction (no admin needed); False when this box cannot make one."""
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    return done.returncode == 0 and os.path.lexists(link)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = pathlib.Path(tmp.name).resolve()
        self.anchor = self.top / "_scratch"
        self.anchor.mkdir()
        self.base = self.anchor / "run_tmp"
        for name, value in (("ANCHOR", self.anchor), ("BASE", self.base)):
            patcher = mock.patch.object(run_tmp, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.outside = self.top / "outside"
        self.outside.mkdir()
        self.sentinel = self.outside / "sentinel.txt"
        self.sentinel.write_text("keep", encoding="utf-8")

    def read(self, root, name):
        return json.loads((root.path / name).read_text(encoding="utf-8"))

    def write(self, root, name, data):
        (root.path / name).write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def completed(self, outcome="red", hours=25):
        """A root whose run finished `hours` ago."""
        root = run_tmp.make("seam")
        self.assertIsNone(run_tmp.finish(root, outcome))
        done = self.read(root, "DONE.json")
        done["finished"] = int(time.time() - hours * HOUR)
        self.write(root, "DONE.json", done)
        return root


class Make(Base):
    def test_fifty_concurrent_makes_give_fifty_distinct_roots_each_tied_to_its_run_id(self):
        with concurrent.futures.ThreadPoolExecutor(10) as pool:
            roots = list(pool.map(lambda _: run_tmp.make("seam"), range(50)))
        self.assertEqual(len({r.path for r in roots}), 50)
        for root in roots:
            self.assertEqual(root.path.parent, self.base)
            self.assertTrue(root.path.name.endswith("-" + root.run_id[:8]))
            self.assertEqual(self.read(root, "OWNER.json")["run_id"], root.run_id)
            self.assertTrue((root.path / "tmp").is_dir() and (root.path / "sb").is_dir())

    def test_a_kind_that_is_not_one_to_sixteen_lowercase_letters_is_refused(self):
        for kind in ("", "Seam", "a/b", "x" * 17, "a-b", "a1", None):
            with self.subTest(kind=kind), self.assertRaises(run_tmp.RunTmpError):
                run_tmp.make(kind)
        self.assertFalse(self.base.exists())

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_a_base_that_is_a_junction_is_refused_and_nothing_is_made_through_it(self):
        self.assertTrue(junction(self.base, self.outside))
        with self.assertRaises(run_tmp.RunTmpError):
            run_tmp.make("seam")
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["sentinel.txt"])

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_an_anchor_that_is_a_junction_is_refused(self):
        moved = self.top / "moved"
        self.anchor.rename(moved)
        self.assertTrue(junction(self.anchor, moved))
        with self.assertRaises(run_tmp.RunTmpError):
            run_tmp.make("seam")


class Finish(Base):
    def test_green_writes_done_then_removes_the_root(self):
        root = run_tmp.make("seam")
        seen = {}
        real = run_tmp._delete

        def spy(path, run_id, completed, now=None):
            seen["done"] = self.read(root, "DONE.json")           # the marker is on disk before the delete starts
            return real(path, run_id, completed, now)
        with mock.patch.object(run_tmp, "_delete", spy):
            self.assertIsNone(run_tmp.finish(root, "green"))
        self.assertEqual((seen["done"]["run_id"], seen["done"]["outcome"]), (root.run_id, "green"))
        self.assertFalse(root.path.exists())

    def test_red_and_error_keep_the_root_with_a_done_marker(self):
        for outcome in ("red", "error"):
            with self.subTest(outcome=outcome):
                root = run_tmp.make("seam")
                self.assertIsNone(run_tmp.finish(root, outcome))
                self.assertTrue(root.path.is_dir())
                done = self.read(root, "DONE.json")
                self.assertEqual((done["run_id"], done["outcome"]), (root.run_id, outcome))

    def test_a_delete_that_fails_keeps_the_root_names_it_and_leaves_done_for_the_sweep(self):
        root = run_tmp.make("seam")
        with mock.patch.object(run_tmp.shutil, "rmtree", side_effect=PermissionError(5, "Access is denied")):
            problem = run_tmp.finish(root, "green")
        self.assertIn(str(root.path), problem)
        self.assertTrue(root.path.is_dir())
        self.assertEqual(self.read(root, "DONE.json")["outcome"], "green")

    def test_an_unknown_outcome_is_refused_and_writes_nothing(self):
        root = run_tmp.make("seam")
        self.assertIn("outcome", run_tmp.finish(root, "blue"))
        self.assertFalse((root.path / "DONE.json").exists())
        self.assertTrue(root.path.is_dir())

    def test_a_root_whose_owner_run_id_is_another_valid_id_is_refused_and_kept(self):
        root = run_tmp.make("seam")
        owner = self.read(root, "OWNER.json")
        self.write(root, "OWNER.json", {**owner, "run_id": OTHER_ID})
        self.assertIn("OWNER.json", run_tmp.finish(root, "green"))
        self.assertTrue(root.path.is_dir())
        self.assertFalse((root.path / "DONE.json").exists())

    def test_a_root_that_is_not_under_base_is_refused(self):
        stray = run_tmp.Root(self.outside, "a" * 32)
        self.assertIn("not a run root", run_tmp.finish(stray, "green"))
        self.assertTrue(self.sentinel.exists())

    def test_a_read_only_file_inside_does_not_stop_the_delete(self):
        root = run_tmp.make("seam")
        locked = root.path / "tmp" / "ro.txt"
        locked.write_text("x", encoding="utf-8")
        os.chmod(locked, stat.S_IREAD)
        self.assertIsNone(run_tmp.finish(root, "green"))
        self.assertFalse(root.path.exists())

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_a_junction_inside_a_root_is_unlinked_and_never_followed(self):
        root = run_tmp.make("seam")
        self.assertTrue(junction(root.path / "tmp" / "link", self.outside))
        self.assertIsNone(run_tmp.finish(root, "green"))
        self.assertFalse(root.path.exists())
        self.assertEqual(self.sentinel.read_text(encoding="utf-8"), "keep")

    def test_a_symlink_inside_a_root_is_unlinked_and_never_followed(self):
        root = run_tmp.make("seam")
        try:
            os.symlink(self.outside, root.path / "tmp" / "link", target_is_directory=True)
        except OSError:
            self.skipTest("this box cannot make a symlink")
        self.assertIsNone(run_tmp.finish(root, "green"))
        self.assertFalse(root.path.exists())
        self.assertEqual(self.sentinel.read_text(encoding="utf-8"), "keep")


class Sweep(Base):
    def test_an_old_completed_red_root_is_removed(self):
        root = self.completed("red", hours=25)
        self.assertEqual(run_tmp.sweep(), ([root.path.name], []))
        self.assertFalse(root.path.exists())

    def test_a_root_completed_inside_the_retention_window_is_kept(self):
        root = self.completed("red", hours=1)
        removed, kept = run_tmp.sweep()
        self.assertEqual((removed, [name for name, _ in kept]), ([], [root.path.name]))
        self.assertTrue(root.path.is_dir())

    def test_an_old_root_with_no_done_marker_is_never_touched(self):
        root = run_tmp.make("seam")
        owner = self.read(root, "OWNER.json")
        self.write(root, "OWNER.json", {**owner, "started": int(time.time() - 30 * HOUR)})
        os.utime(root.path, (time.time() - 30 * HOUR,) * 2)
        removed, kept = run_tmp.sweep(now=time.time() + 100 * HOUR)
        self.assertEqual(removed, [])
        self.assertEqual([name for name, _ in kept], [root.path.name])
        self.assertTrue(root.path.is_dir())

    def test_a_missing_base_is_an_empty_sweep(self):
        self.assertEqual(run_tmp.sweep(), ([], []))

    def test_a_foreign_folder_and_a_file_in_base_are_left_alone(self):
        self.base.mkdir()
        (self.base / "notes").mkdir()
        (self.base / "seam-20260101T000000-deadbeef.txt").write_text("x", encoding="utf-8")
        self.assertEqual(run_tmp.sweep(), ([], []))
        self.assertTrue((self.base / "notes").is_dir())

    def test_a_tampered_marker_keeps_its_root(self):
        """Each tamper is a root the sweep would take at 25 h; it is kept, and the reason is named."""
        def owner_other_valid_id(root, owner, done):
            self.write(root, "OWNER.json", {**owner, "run_id": OTHER_ID})

        def owner_other_kind(root, owner, done):
            self.write(root, "OWNER.json", {**owner, "kind": "other"})

        def done_other_run_id(root, owner, done):
            self.write(root, "DONE.json", {**done, "run_id": OTHER_ID})

        def done_unknown_outcome(root, owner, done):
            self.write(root, "DONE.json", {**done, "outcome": "bogus"})

        def done_future(root, owner, done):
            self.write(root, "DONE.json", {**done, "finished": int(time.time() + 10 * HOUR)})

        def done_not_an_int(root, owner, done):
            self.write(root, "DONE.json", {**done, "finished": "1700000000"})

        def done_oversize(root, owner, done):
            self.write(root, "DONE.json", "x" * (run_tmp.MARKER_MAX + 1))

        def done_not_an_object(root, owner, done):
            self.write(root, "DONE.json", "[1]")

        def done_not_json(root, owner, done):
            self.write(root, "DONE.json", "{")

        for tamper in (owner_other_valid_id, owner_other_kind, done_other_run_id, done_unknown_outcome, done_future, done_not_an_int,
                       done_oversize, done_not_an_object, done_not_json):
            with self.subTest(tamper=tamper.__name__):
                root = self.completed("red", hours=25)
                tamper(root, self.read(root, "OWNER.json"), self.read(root, "DONE.json"))
                removed, kept = run_tmp.sweep()
                self.assertEqual(removed, [])
                self.assertIn(root.path.name, [name for name, _ in kept])
                self.assertTrue(root.path.is_dir())

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_a_root_that_is_a_junction_is_kept_and_its_target_is_untouched(self):
        real = self.completed("red", hours=25)
        moved = self.top / "moved_root"
        real.path.rename(moved)
        self.assertTrue(junction(real.path, moved))
        removed, kept = run_tmp.sweep()
        self.assertEqual(removed, [])
        self.assertIn("a link or junction", dict(kept)[real.path.name])
        self.assertTrue((moved / "OWNER.json").exists())

    def test_one_bad_root_does_not_stop_the_good_ones(self):
        bad = self.completed("red", hours=25)
        self.write(bad, "DONE.json", "{")
        good = self.completed("red", hours=25)
        removed, kept = run_tmp.sweep()
        self.assertEqual((removed, [name for name, _ in kept]), ([good.path.name], [bad.path.name]))


class Routing(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        cached = tempfile.tempdir
        self.addCleanup(setattr, tempfile, "tempdir", cached)

    def test_env_names_all_three_variables_and_the_root_tmp(self):
        root = run_tmp.make("seam")
        self.assertEqual(run_tmp.env(root), {key: str(root.path / "tmp") for key in ("TEMP", "TMP", "TMPDIR")})

    def test_the_cached_tempdir_ignores_the_environment_until_route_resets_it(self):
        root = run_tmp.make("seam")
        inside = str(root.path / "tmp")
        before = tempfile.gettempdir()                               # caches
        self.assertFalse(before.startswith(inside))                  # control: it starts elsewhere
        os.environ.update(run_tmp.env(root))
        self.assertEqual(tempfile.gettempdir(), before)              # the environment alone does not move a cached dir
        run_tmp.route(root)
        self.assertEqual(os.path.normcase(tempfile.gettempdir()), os.path.normcase(inside))
        made = pathlib.Path(tempfile.mkdtemp())
        self.assertEqual(os.path.normcase(str(made.parent)), os.path.normcase(inside))

    def test_a_child_process_inherits_the_routing(self):
        root = run_tmp.make("seam")
        run_tmp.route(root)
        out = subprocess.run([sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"], capture_output=True, text=True,
                             check=True).stdout.strip()
        self.assertEqual(os.path.normcase(out), os.path.normcase(str(root.path / "tmp")))


class Wiring(unittest.TestCase):
    def test_seam_run_loads_this_module_from_its_own_folder_by_path(self):
        """seam_run is loaded by path elsewhere (test_seam_state), so it must not rely on tools/ being importable."""
        import importlib.util
        path = pathlib.Path(run_tmp.__file__).resolve().with_name("seam_run.py")
        spec = importlib.util.spec_from_file_location("seam_run_under_test_wiring", path)
        seam = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seam)
        loaded = seam.load_run_tmp()
        self.assertEqual(pathlib.Path(loaded.__file__).resolve(), pathlib.Path(run_tmp.__file__).resolve())
        self.assertTrue(all(callable(getattr(loaded, name)) for name in ("make", "route", "finish", "sweep")))
        self.assertEqual(loaded.BASE, loaded.ANCHOR / "tsar-seam")

    def test_the_base_is_the_profile_temp_never_the_inherited_temp_or_the_repo(self):
        """P23-274: a root under a repo lets git find the checkout and a repo workspace hold a secret root (G3, G4); the inherited TEMP is a chair's own."""
        repo = pathlib.Path(run_tmp.__file__).resolve().parents[1]
        env = {"USERPROFILE": r"C:\Users\someone", "TEMP": str(repo / "_scratch" / "long"), "TMP": str(repo / "_scratch" / "long")}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(run_tmp.profile_temp(), pathlib.Path(r"C:\Users\someone\AppData\Local\Temp"))
        self.assertFalse(run_tmp.profile_temp().is_relative_to(repo))


if __name__ == "__main__":
    unittest.main()
