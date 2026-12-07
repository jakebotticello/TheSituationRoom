"""room/worktrees.py (oc#148): the Desk's binding of a worktree to the chair that builds in it, over a real git repo with a
real linked worktree. An unbound worktree has no owner; a binding is refused for a path git does not list and for the main
checkout; and a worktree removed and cut again at the same path, detached or on a branch, reads as unbound.
"""
import contextlib
import pathlib
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from room import worktrees


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


class Owners(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.repo, self.path = root / "repo", root / "owners.json"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "first")
        self.wt = root / "wt one"
        git(self.repo, "worktree", "add", "-q", "--detach", str(self.wt))
        self.name = next(p for p in worktrees.projectmap.dirs(self.repo) if p.endswith("wt one"))
        self.on_root(self.wt.parent)

    def on_root(self, folder):
        """The room's worktrees root is `folder` for the rest of the test: a new bind must sit directly under it."""
        patch = mock.patch.object(worktrees, "root", return_value=worktrees.resolve.real(str(folder)))
        patch.start()
        self.addCleanup(patch.stop)

    def bind(self, chair="cc12"):
        return worktrees.bind(self.repo, self.name, chair, "dsk", path=self.path)

    def owner(self):
        return worktrees.owner(self.repo, self.name, path=self.path)

    def test_a_worktree_nobody_bound_has_no_owner(self):
        self.assertIsNone(self.owner())
        self.assertEqual(worktrees.bound(self.repo, path=self.path), {})

    def test_strict_bound_fails_closed_on_an_unreadable_file_and_reads_a_never_written_one_as_empty(self):
        self.bind()
        want = {self.name: "cc12"}
        self.assertEqual(worktrees.bound(self.repo, path=self.path, strict=True), want)
        self.path.write_text("{ not json", encoding="utf-8")
        self.assertEqual(worktrees.bound(self.repo, path=self.path), {})                  # the default still reads it as nobody bound
        for bad in ("{ not json", "[]"):
            self.path.write_text(bad, encoding="utf-8")
            with self.assertRaisesRegex(worktrees.WorktreeError, "bindings file cannot be read"):
                worktrees.bound(self.repo, path=self.path, strict=True)
        self.path.unlink()
        self.assertEqual(worktrees.bound(self.repo, path=self.path, strict=True), {})     # never written: a true empty

    def test_strict_bound_names_a_file_that_cannot_be_opened(self):
        self.bind()
        with mock.patch.object(worktrees.jsonstore, "load", side_effect=PermissionError("sharing violation")):
            with self.assertRaisesRegex(worktrees.WorktreeError, "PermissionError"):
                worktrees.bound(self.repo, path=self.path, strict=True)

    def test_a_bind_and_an_unbind_refuse_an_unreadable_bindings_file_and_leave_it_byte_identical(self):
        """P46-7 F5: the writers read strict, so a file that cannot be read never reads as {} and is never overwritten from it."""
        self.bind()
        for bad in ("{ not json", "[]"):
            self.path.write_text(bad, encoding="utf-8")
            for label, verb in (("bind", lambda: self.bind("cc1")), ("unbind", lambda: worktrees.unbind(self.repo, self.name, path=self.path))):
                with self.subTest(bad=bad, verb=label):
                    with self.assertRaisesRegex(worktrees.WorktreeError, "bindings file cannot be read"):
                        verb()
                    self.assertEqual(self.path.read_text(encoding="utf-8"), bad)
        self.path.unlink()
        self.assertEqual(self.bind("cc1")["chair"], "cc1")                                   # a file never written is a true empty: the first bind works

    def test_a_binding_names_its_chair_and_survives_a_second_read(self):
        self.assertEqual(self.bind(), {"worktree": self.name, "chair": "cc12", "by": "dsk"})
        self.assertEqual(self.owner(), "cc12")
        self.assertEqual(worktrees.bound(self.repo, path=self.path), {self.name: "cc12"})

    def test_roots_of_is_the_resolved_live_roots_of_one_chair_and_a_failed_listing_raises(self):
        self.assertEqual(worktrees.roots_of("cc12", self.repo, path=self.path), [])            # unbound: a successful empty
        self.bind("cc12")
        self.assertEqual(worktrees.roots_of("cc12", self.repo, path=self.path), [worktrees.resolve.real(str(self.wt))])
        self.assertEqual(worktrees.roots_of("cc1", self.repo, path=self.path), [])
        with self.assertRaises(worktrees.WorktreeError):                                        # never an empty success on error
            worktrees.roots_of("cc12", self.repo / "nowhere", path=self.path)

    def test_a_rebind_replaces_the_owner(self):
        self.bind("cc12")
        self.bind("cc1")
        self.assertEqual(self.owner(), "cc1")

    def test_a_worktree_outside_the_repo_binds_by_its_path_relative_to_the_repo_never_to_the_process_folder(self):
        """walk-006: a sibling root's worktree is keyed by git's absolute path, so ../<project>-wt/<name> never matched it."""
        relative = "../wt one"
        self.assertNotEqual(self.name, relative)
        self.assertEqual(worktrees.bind(self.repo, relative, "cc12", "dsk", path=self.path)["chair"], "cc12")
        self.assertEqual(worktrees.bound(self.repo, path=self.path), {self.name: "cc12"})        # stored and shown under the listed key
        self.assertEqual((self.owner(), worktrees.owner(self.repo, relative, path=self.path)), ("cc12", "cc12"))
        with contextlib.chdir(self.repo.parent), self.assertRaisesRegex(worktrees.WorktreeError, "is not a worktree of this repo"):
            worktrees.owner(self.repo, "wt one", path=self.path)                                  # it would resolve from this folder, not the repo
        self.assertTrue(worktrees.unbind(self.repo, relative, path=self.path))
        self.assertIsNone(self.owner())

    def test_a_path_git_does_not_list_is_refused(self):
        for bad in ("nowhere", "../repo", "", None):
            with self.assertRaises(worktrees.WorktreeError, msg=repr(bad)):
                worktrees.bind(self.repo, bad, "cc12", "dsk", path=self.path)
        self.assertFalse(self.path.exists())

    def test_the_main_checkout_is_refused(self):
        with self.assertRaises(worktrees.WorktreeError) as caught:
            worktrees.bind(self.repo, ".", "cc12", "dsk", path=self.path)
        self.assertIn("main checkout", str(caught.exception))

    def test_a_worktree_cut_again_at_the_same_path_is_unbound(self):
        self.bind()
        git(self.repo, "worktree", "remove", "--force", str(self.wt))
        git(self.repo, "worktree", "add", "-q", "--detach", str(self.wt))
        self.assertIsNone(self.owner())
        self.assertEqual(worktrees.bound(self.repo, path=self.path), {})
        self.bind("cc1")                                                    # the Desk binds the new one
        self.assertEqual(self.owner(), "cc1")

    def test_a_removed_worktree_is_no_longer_askable(self):
        self.bind()
        git(self.repo, "worktree", "remove", "--force", str(self.wt))
        with self.assertRaises(worktrees.WorktreeError):
            self.owner()

    def test_a_new_bind_off_the_root_is_refused_naming_the_root_and_writes_nothing(self):
        """walk-005 S12s: the Desk cut under _scratch/wt in a room whose root is the sibling, so every server rule keyed to the root missed it."""
        elsewhere = self.wt.parent / "the-root"
        elsewhere.mkdir()
        self.on_root(elsewhere)
        with self.assertRaisesRegex(worktrees.WorktreeError, "is not directly under this room's worktrees root .*the-root"):
            self.bind()
        self.assertFalse(self.path.exists())
        self.on_root(self.wt.parent)
        self.assertEqual(self.bind()["chair"], "cc12")                          # the same worktree binds once the root is where it sits

    def test_a_root_that_cannot_be_proven_refuses_a_new_bind_before_any_write(self):
        with mock.patch.object(worktrees, "root", side_effect=worktrees.WorktreeRootError("unprovable")):
            with self.assertRaisesRegex(worktrees.WorktreeRootError, "unprovable"):
                self.bind()
        self.assertFalse(self.path.exists())

    def test_a_binding_made_off_the_root_can_still_be_read_and_cleaned_up(self):
        """C1: only a NEW bind asks the root. The live wt-one binding (made before this check) must stay readable and removable."""
        self.bind("cc12")
        self.on_root(self.wt.parent / "the-root")
        self.assertEqual(self.owner(), "cc12")
        self.assertEqual(worktrees.bound(self.repo, path=self.path), {self.name: "cc12"})
        self.assertEqual(worktrees.roots_of("cc12", self.repo, path=self.path), [worktrees.resolve.real(str(self.wt))])
        self.assertTrue(worktrees.unbind(self.repo, self.name, path=self.path))
        self.assertEqual(worktrees.bound(self.repo, path=self.path), {})

    def test_unbind_says_whether_there_was_one(self):
        self.bind()
        self.assertTrue(worktrees.unbind(self.repo, self.name, path=self.path))
        self.assertFalse(worktrees.unbind(self.repo, self.name, path=self.path))
        self.assertIsNone(self.owner())

    def held_by_another_thread(self):
        """FENCE held by a Steward-op stand-in on a different thread until the test releases it."""
        held, release = threading.Event(), threading.Event()

        def op():
            with worktrees.FENCE:
                held.set()
                release.wait(10)
        t = threading.Thread(target=op, daemon=True)
        t.start()
        self.assertTrue(held.wait(5))
        self.addCleanup(lambda: (release.set(), t.join(5)))
        return release

    def test_a_bind_and_an_unbind_refuse_by_name_when_the_fence_stays_held_and_never_land_later(self):
        self.bind("cc12")
        before = self.path.read_text(encoding="utf-8")
        release = self.held_by_another_thread()
        with mock.patch.object(worktrees, "BIND_WAIT_S", 0.2):
            with self.assertRaisesRegex(worktrees.WorktreeError, "Steward git op has held the worktree fence"):
                worktrees.bind(self.repo, self.name, "cc1", "dsk", path=self.path)
            with self.assertRaisesRegex(worktrees.WorktreeError, "nothing was bound or unbound"):
                worktrees.unbind(self.repo, self.name, path=self.path)
        release.set()
        time.sleep(0.3)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before, "a refused bind or unbind wrote after the fence freed")
        self.assertEqual(self.owner(), "cc12")

    def test_a_wait_shorter_than_the_op_still_succeeds_and_the_fence_is_released_after_each_verb(self):
        release = self.held_by_another_thread()
        threading.Timer(0.2, release.set).start()
        with mock.patch.object(worktrees, "BIND_WAIT_S", 5):
            self.assertEqual(self.bind("cc1")["chair"], "cc1")
        self.assertTrue(worktrees.FENCE.acquire(timeout=1), "bind left the fence held")
        worktrees.FENCE.release()
        self.assertTrue(worktrees.unbind(self.repo, self.name, path=self.path))
        self.assertTrue(worktrees.FENCE.acquire(timeout=1), "unbind left the fence held")
        worktrees.FENCE.release()
        with self.assertRaises(worktrees.WorktreeError):                       # a validation failure releases it too
            worktrees.bind(self.repo, "nowhere", "cc1", "dsk", path=self.path)
        self.assertTrue(worktrees.FENCE.acquire(timeout=1), "a refused bind left the fence held")
        worktrees.FENCE.release()


class Distro(unittest.TestCase):
    """worktrees.DISTRO_REPO: its linked worktrees directly under the worktrees root bind as the project's own, keyed `_scratch/wt/<name>`;
    its main checkout, a worktree elsewhere, an absent repo, an unprovable root and a doubly listed key all stay refused or add nothing."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name).resolve()
        self.repo, self.dist, self.path = base / "repo", base / "dist", base / "owners.json"
        for repo in (self.repo, self.dist):
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            (repo / "a.txt").write_text("a\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "first")
        self.d1, self.out = self.repo / "_scratch" / "wt" / "d1", base / "outside"
        git(self.dist, "worktree", "add", "-q", "--detach", str(self.d1))
        git(self.dist, "worktree", "add", "-q", "--detach", str(self.out))
        for name, value in (("DISTRO_REPO", self.dist.as_posix()), ("root", mock.Mock(return_value=worktrees.resolve.real(str(self.d1.parent))))):
            patch = mock.patch.object(worktrees, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def bind(self, name="_scratch/wt/d1"):
        return worktrees.bind(self.repo, name, "cc12", "dsk", path=self.path)

    def test_a_distro_worktree_under_the_root_binds_keyed_under_the_project(self):
        self.assertEqual(self.bind()["chair"], "cc12")
        self.assertEqual(worktrees.bound(self.repo, path=self.path), {"_scratch/wt/d1": "cc12"})
        self.assertEqual(worktrees.roots_of("cc12", self.repo, path=self.path), [worktrees.resolve.real(str(self.d1))])

    def test_the_distro_main_checkout_and_a_distro_worktree_elsewhere_are_refused(self):
        for bad in (self.dist.as_posix(), self.out.as_posix(), "../dist", "../outside"):
            with self.assertRaisesRegex(worktrees.WorktreeError, "is not a worktree of this repo"):
                self.bind(bad)
        self.assertFalse(self.path.exists())

    def test_no_distro_repo_or_an_unprovable_root_adds_nothing(self):
        with mock.patch.object(worktrees, "DISTRO_REPO", (self.dist.parent / "none").as_posix()):
            with self.assertRaisesRegex(worktrees.WorktreeError, "is not a worktree of this repo"):
                self.bind()
        with mock.patch.object(worktrees, "root", side_effect=worktrees.WorktreeRootError("unprovable")):
            with self.assertRaisesRegex(worktrees.WorktreeError, "is not a worktree of this repo"):
                self.bind()

    def test_a_key_both_repos_list_is_refused(self):
        real = worktrees.projectmap.dirs
        both = lambda repo, git=None: {**real(repo), "_scratch/wt/d1": pathlib.Path("x")} if pathlib.Path(repo) == self.repo else real(repo)
        with mock.patch.object(worktrees.projectmap, "dirs", side_effect=both):
            with self.assertRaisesRegex(worktrees.WorktreeError, "listed by both"):
                self.bind()


if __name__ == "__main__":
    unittest.main()
