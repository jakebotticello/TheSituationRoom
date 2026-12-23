"""Own-user producer uses a clean export repo, never a destination or credential."""
import os
import pathlib
import stat
import tempfile
import types
import unittest

from unittest.mock import patch

from room import push_bundle
from pushbroker import policy
from tools import push_bundle as hand_run


OID = "a" * 40


class Producer(unittest.TestCase):
    def test_checkout_config_and_refs_are_not_passed_to_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / ".git" / "objects").mkdir(parents=True)
            calls = []
            def run(args, **kw):
                calls.append((args, kw))
                if "cat-file" in args:
                    return "commit\n"
                if "bundle" in args and "create" in args:
                    path = pathlib.Path(args[args.index("create") + 2])
                    path.write_bytes(b"# v2 git bundle\n" + OID.encode() + b" refs/heads/broker-export\n\nPACK")
                return ""
            path = push_bundle.produce(root, "r", OID, root / "git.exe", run=run)
            self.assertEqual(path, root / "_scratch" / "push-bundles" / "r" / (OID + ".bundle"))
            for args, kw in calls:
                self.assertNotIn("--all", args)
                self.assertNotIn("push", args)
                self.assertNotIn(str(root / ".git"), args)
                self.assertEqual(kw["env"]["GIT_OBJECT_DIRECTORY"], str(root / ".git" / "objects"))

    def test_alternates_refused_without_running_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / ".git" / "objects" / "info").mkdir(parents=True)
            (root / ".git" / "objects" / "info" / "alternates").write_text("elsewhere")
            with self.assertRaisesRegex(policy.Refused, "alternates"):
                push_bundle.produce(root, "r", OID, root / "git.exe", run=lambda *a, **k: self.fail("ran git"))


class Build(unittest.TestCase):
    """What the push tool calls: Git by absolute path, and a failure that names a reason and never a path or message."""

    def test_git_comes_from_path_as_an_absolute_path_and_the_bundle_is_returned(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            git = pathlib.Path(tmp) / "git.exe"
            git.touch()
            with patch.object(push_bundle.shutil, "which", return_value=str(git)):
                path = push_bundle.build("W", "r", OID, produce=lambda *a: calls.append(a) or "bundle")
        self.assertEqual(path, "bundle")
        self.assertEqual(calls, [("W", "r", OID, git.resolve())])

    def test_missing_git_is_named(self):
        with patch.object(push_bundle.shutil, "which", return_value=None):
            with self.assertRaisesRegex(policy.Refused, "^push bundle not produced: git unavailable$"):
                push_bundle.build("W", "r", OID, produce=lambda *a: self.fail("produced"))

    def test_a_refusal_keeps_its_fixed_text_and_any_other_failure_is_generic(self):
        def refuse(*a):
            raise policy.Refused("source alternates, shallow or grafts unsupported")

        def explode(*a):
            raise OSError("C:\\private\\path detail")
        with patch.object(push_bundle.shutil, "which", return_value="C:\\git.exe"):
            with self.assertRaisesRegex(policy.Refused, "^push bundle not produced: source alternates, shallow or grafts unsupported$"):
                push_bundle.build("W", "r", OID, produce=refuse)
            with self.assertRaises(policy.Refused) as caught:
                push_bundle.build("W", "r", OID, produce=explode)
        self.assertEqual(str(caught.exception), "push bundle not produced: producer failed")
        self.assertNotIn("private", str(caught.exception))


class HandRun(unittest.TestCase):
    def test_the_wrapper_still_runs_the_same_producer(self):
        with patch.object(hand_run, "produce", return_value="made") as made, \
             patch("sys.argv", ["push_bundle", "W", "r", OID, "--git", "G"]), patch("builtins.print") as shown:
            hand_run.main()
        made.assert_called_once_with("W", "r", OID, "G")
        shown.assert_called_once_with("made")


class Retention(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name) / "own-room"
        self.folder = self.root / "_scratch" / "push-bundles" / "repo"
        self.folder.mkdir(parents=True)
        self.now = 2_000_000.0

    def bundle(self, n, *, age=172800, folder=None):
        path = (folder or self.folder) / (f"{n:040x}" + ".bundle")
        path.write_bytes(b"x" * n)
        os.utime(path, (self.now - age + n, self.now - age + n))
        return path

    def sweep(self):
        return push_bundle.prune(self.root, now=lambda: self.now)

    def test_old_removed_newest_three_kept_and_bytes_remeasured(self):
        paths = [self.bundle(n) for n in range(1, 6)]
        [report] = self.sweep()
        self.assertEqual([p.exists() for p in paths], [False, False, True, True, True])
        self.assertEqual((report["before_count"], report["after_count"], report["removed"]), (5, 3, 2))
        self.assertEqual((report["before_bytes"], report["after_bytes"], report["bytes_change"]), (15, 12, 3))
        self.assertEqual((report["failed"], report["changed"], report["error"]), (0, 0, None))

    def test_fresh_exact_cutoff_and_future_files_are_kept(self):
        paths = [self.bundle(n, age=60) for n in range(1, 5)]
        paths += [self.bundle(5, age=86405), self.bundle(6, age=-60)]
        [report] = self.sweep()
        self.assertTrue(all(p.exists() for p in paths))
        self.assertEqual((report["removed"], report["bytes_change"]), (0, 0))

    def test_non_oid_non_regular_and_other_rooms_files_are_untouched(self):
        paths = [self.bundle(n) for n in range(1, 6)]
        ignored = [self.folder / "manual.bundle", self.folder / ("F" * 40 + ".bundle"),
                   self.folder / ("a" * 40 + ".partial")]
        for path in ignored:
            path.write_bytes(b"leave")
        directory = self.folder / ("b" * 40 + ".bundle")
        directory.mkdir()
        (directory / "keep").write_bytes(b"leave")
        other = pathlib.Path(self.tmp.name) / "other-room" / "_scratch" / "push-bundles" / "repo"
        other.mkdir(parents=True)
        others = [self.bundle(n, folder=other) for n in range(1, 6)]
        [report] = self.sweep()
        self.assertEqual(report["removed"], 2)
        self.assertTrue(all(p.read_bytes() == b"leave" for p in ignored))
        self.assertEqual((directory / "keep").read_bytes(), b"leave")
        self.assertTrue(all(p.read_bytes() == b"x" * n for n, p in enumerate(others, 1)))
        self.assertEqual(sum(p.exists() for p in paths), 3)

    def test_each_repo_keeps_its_own_three(self):
        other_repo = self.folder.parent / "second"
        other_repo.mkdir()
        for folder in (self.folder, other_repo):
            for n in range(1, 6):
                self.bundle(n, folder=folder)
        reports = self.sweep()
        self.assertEqual([(r["repo"], r["after_count"]) for r in reports], [("repo", 3), ("second", 3)])

    def test_reparse_directories_and_files_are_not_followed(self):
        paths = [self.bundle(n) for n in range(1, 6)]
        lstat = pathlib.Path.lstat
        reparse = types.SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch.object(pathlib.Path, "lstat", autospec=True,
                          side_effect=lambda p: reparse if p == self.folder else lstat(p)):
            self.assertEqual(self.sweep(), [])
        reparse.st_mode = stat.S_IFREG
        with patch.object(pathlib.Path, "lstat", autospec=True,
                          side_effect=lambda p: reparse if p == paths[0] else lstat(p)):
            [report] = self.sweep()
        self.assertTrue(paths[0].exists())
        self.assertEqual((report["before_count"], report["after_count"], report["removed"]), (4, 3, 1))

    def test_rebuilt_candidate_is_kept_after_the_metadata_recheck(self):
        paths = [self.bundle(n) for n in range(1, 6)]
        snapshot = push_bundle._bundles
        calls = []
        def rebuild(folder):
            rows = snapshot(folder)
            if not calls:
                paths[0].write_bytes(b"rebuilt")
                os.utime(paths[0], (self.now, self.now))
            calls.append(None)
            return rows
        with patch.object(push_bundle, "_bundles", side_effect=rebuild):
            [report] = self.sweep()
        self.assertEqual(paths[0].read_bytes(), b"rebuilt")
        self.assertEqual((report["changed"], report["removed"], report["after_bytes"]), (1, 1, 19))

    def test_failed_unlink_does_not_claim_its_bytes(self):
        paths = [self.bundle(n) for n in range(1, 6)]
        unlink = pathlib.Path.unlink
        def remove(path, *args, **kwargs):
            if path == paths[0]:
                raise PermissionError("fixture")
            return unlink(path, *args, **kwargs)
        with patch.object(pathlib.Path, "unlink", autospec=True, side_effect=remove):
            [report] = self.sweep()
        self.assertEqual((report["removed"], report["failed"], report["after_count"], report["bytes_change"]), (1, 1, 4, 2))
        self.assertTrue(paths[0].exists())

    def test_later_unreadable_folder_keeps_earlier_cleanup_receipt(self):
        later = self.folder.parent / "zzz"
        later.mkdir()
        for folder in (self.folder, later):
            for n in range(1, 6):
                self.bundle(n, folder=folder)
        lstat = pathlib.Path.lstat
        def inspect(path):
            if path == later:
                raise PermissionError("fixture")
            return lstat(path)
        with patch.object(pathlib.Path, "lstat", autospec=True, side_effect=inspect):
            first, failed = self.sweep()
        self.assertEqual((first["repo"], first["removed"], first["after_count"], first["bytes_change"]), ("repo", 2, 3, 3))
        self.assertEqual((failed["repo"], failed["removed"]), ("zzz", 0))
        self.assertIsNone(failed["before_count"])
        self.assertIsNone(failed["after_bytes"])
        self.assertIn("unverified", failed["error"])
        self.assertEqual(len(list(later.iterdir())), 5)

    def test_candidate_disappearing_during_enumeration_is_not_an_error(self):
        paths = [self.bundle(n) for n in range(1, 6)]
        lstat = pathlib.Path.lstat
        def inspect(path):
            if path == paths[0]:
                path.unlink()
                raise FileNotFoundError("fixture")
            return lstat(path)
        with patch.object(pathlib.Path, "lstat", autospec=True, side_effect=inspect):
            [report] = self.sweep()
        self.assertEqual((report["before_count"], report["after_count"], report["removed"], report["failed"]), (4, 3, 1, 0))
        self.assertEqual((report["after_bytes"], report["error"]), (12, None))

    def test_candidate_disappearing_before_recheck_counts_as_changed(self):
        paths = [self.bundle(n) for n in range(1, 6)]
        snapshot = push_bundle._bundles
        calls = []
        def disappear(folder):
            rows = snapshot(folder)
            if not calls:
                paths[0].unlink()
            calls.append(None)
            return rows
        with patch.object(push_bundle, "_bundles", side_effect=disappear):
            [report] = self.sweep()
        self.assertEqual((report["removed"], report["changed"], report["failed"], report["after_count"]), (1, 1, 0, 3))
        self.assertEqual((report["after_bytes"], report["error"]), (12, None))

    def test_an_unreadable_after_measurement_reports_unknown_bytes(self):
        for n in range(1, 6):
            self.bundle(n)
        snapshot = push_bundle._bundles(self.folder)
        with patch.object(push_bundle, "_bundles", side_effect=[snapshot, PermissionError("fixture")]):
            [report] = self.sweep()
        self.assertEqual(report["removed"], 2)
        self.assertIsNone(report["after_count"])
        self.assertIsNone(report["after_bytes"])
        self.assertIsNone(report["bytes_change"])
        self.assertIn("unverified", report["error"])

    def test_missing_cache_is_quiet_and_relative_workspace_is_refused(self):
        self.assertEqual(push_bundle.prune(self.root / "absent"), [])
        with self.assertRaisesRegex(policy.Refused, "absolute workspace"):
            push_bundle.prune("relative")


if __name__ == "__main__":
    unittest.main()
