"""orch#144 S7a: steward_git.view reads a real repo's worktrees, dirty inventory and branches for the Steward."""
import hashlib
import pathlib
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from room import projectmap, steward_git


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = pathlib.Path(tmp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("one\n")
        (self.repo / ".gitignore").write_text("_scratch/\n")      # as the real repo: its worktrees live under an ignored _scratch
        git(self.repo, "add", "a.txt", ".gitignore")
        git(self.repo, "commit", "-q", "-m", "first")
        self.wt = self.repo / "_scratch" / "wt" / "w1"
        git(self.repo, "worktree", "add", "-q", str(self.wt), "-b", "w1")

    def rows(self, **kw):
        out = steward_git.view(self.repo, **kw)
        return out, {w["path"]: w for w in out["worktrees"]}


class Shape(Repo):
    def test_full_oids_branches_and_clean_trees(self):
        out, rows = self.rows(bound={})
        tip = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(out["main_tip"], tip)
        self.assertEqual(rows["."]["head"], tip)
        self.assertEqual(len(rows["."]["head"]), 40)
        self.assertEqual(rows["_scratch/wt/w1"]["branch"], "w1")
        self.assertEqual((rows["."]["dirty_count"], rows["."]["inventory"], rows["."]["inventory_truncated"]), (0, [], False))
        self.assertEqual({b["name"]: (b["tip"], b["merged_into_main"]) for b in out["branches"]}, {"main": (tip, True), "w1": (tip, True)})
        self.assertEqual(out["errors"], [])

    def test_bound_chair_comes_from_the_bindings_only(self):
        _, rows = self.rows(bound={"_scratch/wt/w1": "engi5"})
        self.assertEqual((rows["_scratch/wt/w1"]["bound_chair"], rows["."]["bound_chair"]), ("engi5", None))

    def test_a_dirty_tree_names_paths_and_codes_and_never_content(self):
        (self.wt / "a.txt").write_text("two secret-looking words\n")
        (self.wt / "new.txt").write_text("untracked body\n")
        out, rows = self.rows(bound={})
        w = rows["_scratch/wt/w1"]
        self.assertEqual((w["dirty_count"], w["inventory"]), (2, [{"path": "a.txt", "xy": "M"}, {"path": "new.txt", "xy": "??"}]))
        self.assertNotIn("secret-looking", repr(out))
        self.assertNotIn("untracked body", repr(out))
        want = hashlib.sha256("M a.txt\0?? new.txt".encode()).hexdigest()
        self.assertEqual(w["inventory_sha"], want)
        self.assertEqual(rows["."]["dirty_count"], 0)


class Limits(Repo):
    def test_a_long_inventory_is_cut_but_its_digest_covers_all_of_it(self):
        for n in range(5):
            (self.wt / f"f{n}.txt").write_text("x")
        with mock.patch.object(steward_git, "INVENTORY_CAP", 3):
            _, rows = self.rows(bound={})
        w = rows["_scratch/wt/w1"]
        self.assertEqual((len(w["inventory"]), w["inventory_truncated"], w["dirty_count"]), (3, True, 5))
        self.assertEqual(w["inventory_sha"], hashlib.sha256("\0".join(f"?? f{n}.txt" for n in range(5)).encode()).hexdigest())

    def test_one_path_with_a_newline_never_shares_a_digest_with_two_paths(self):
        one, two = steward_git._inventory({"a\n?? b": "??"}), steward_git._inventory({"a": "??", "b": "??"})
        self.assertNotEqual(one[2], two[2])

    def test_the_prunable_digest_changes_when_a_worktree_directory_is_gone(self):
        before, _ = self.rows(bound={})
        import shutil
        shutil.rmtree(self.wt)
        after, rows = self.rows(bound={})
        self.assertNotEqual(before["prunable_sha"], after["prunable_sha"])
        self.assertIn("prunable", rows["_scratch/wt/w1"]["flags"])

    def test_a_git_failure_is_named_and_the_part_is_left_out(self):
        with mock.patch.object(projectmap._Git, "__call__", side_effect=projectmap.GitError("git worktree: boom")):
            out = steward_git.view(self.repo, bound={})
        self.assertEqual((out["worktrees"], out["errors"]), ([], ["git worktree: boom"]))

    def test_a_failed_worktree_list_keeps_the_bindings_error_beside_its_own(self):
        with mock.patch.object(steward_git.worktrees, "bound", side_effect=steward_git.worktrees.WorktreeError("no file")), \
                mock.patch.object(projectmap._Git, "__call__", side_effect=projectmap.GitError("git worktree: boom")):
            out = steward_git.view(self.repo)
        self.assertEqual(out["errors"], ["bindings: no file", "git worktree: boom"])


class Caps(Repo):
    """The display read is capped and says so; the judging read (`only`) is complete and runs status only where asked."""

    def setUp(self):
        super().setUp()
        for n in (2, 3):
            git(self.repo, "worktree", "add", "-q", str(self.repo / "_scratch" / "wt" / f"w{n}"), "-b", f"w{n}")
        self.bound = {"_scratch/wt/w3": "engi2"}
        self.status_in = []
        deadline = time.monotonic() + 60

        def git_for(directory):
            run = projectmap._Git(directory, deadline)

            def call(*args):
                if args[0] == "status":
                    self.status_in.append(pathlib.Path(directory).name)
                return run(*args)
            return call
        self.git_for = git_for

    def test_the_display_read_cuts_worktrees_and_branches_and_names_both(self):
        with mock.patch.object(steward_git, "WORKTREE_CAP", 2), mock.patch.object(steward_git, "BRANCH_CAP", 2):
            out = steward_git.view(self.repo, bound=self.bound, git=self.git_for)
        self.assertEqual((len(out["worktrees"]), len(out["branches"]), out["branches_truncated"]), (2, 2, True))
        self.assertIn("2 more worktrees than the 2 served", out["errors"])

    def test_the_judging_read_sees_every_worktree_binding_and_branch_and_runs_status_only_where_asked(self):
        with mock.patch.object(steward_git, "WORKTREE_CAP", 2), mock.patch.object(steward_git, "BRANCH_CAP", 2):
            out = steward_git.view(self.repo, bound=self.bound, git=self.git_for, only=["_scratch/wt/w2"])
        rows = {w["path"]: w for w in out["worktrees"]}
        self.assertEqual((len(rows), len(out["branches"]), out["branches_truncated"], out["errors"]), (4, 4, False, []))
        self.assertEqual(rows["_scratch/wt/w3"]["bound_chair"], "engi2")
        self.assertEqual(self.status_in, ["w2"])
        self.assertIn("dirty_count", rows["_scratch/wt/w2"])
        self.assertNotIn("dirty_count", rows["_scratch/wt/w3"])
        self.assertNotIn("inventory", rows["_scratch/wt/w3"])


if __name__ == "__main__":
    unittest.main()
