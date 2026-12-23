"""room/worktree_reap.py (P54-39): a landed builder worktree removes itself. Real git repos and real linked worktrees, because the
risk is git's own output (base..main --raw, hash-object, ls-tree), not a fake of it. Each refusal case has its twin that is reaped.
The chair check, the fence and the binding drop are injected, so the order they run in is what is asserted."""
import contextlib
import io
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import resolve, worktree_reap as wr, worktrees


def put(path, text):
    """Bytes, so no platform turns a newline into CRLF and the blob git stores is the one the test means."""
    path.write_bytes(text.encode("utf-8"))


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


class Reap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name)
        self.repo, self.wt = base / "repo", base / "wt"
        self.repo.mkdir(), self.wt.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        for name, text in (("a.txt", "a0\n"), ("b.txt", "b0\n"), ("c.txt", "c0\n")):
            put(self.repo / name, text)
        self.commit("first")
        self.root = resolve.real(str(self.wt))
        self.calls, self.dropped = [], []

    def commit(self, message):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)

    def cut(self, name, where=None):
        path = (where or self.wt) / name
        git(self.repo, "worktree", "add", "-q", "-b", name, str(path), "main")
        return path

    def land(self, rel, text):
        """A landing as the Desk makes one: the same bytes written in main and committed. The builder's tree keeps its base HEAD."""
        put(self.repo / rel, text)
        self.commit(f"land {rel}")

    @staticmethod
    def edit(tree, rel, text):
        put(tree / rel, text)

    def logged_git(self, cwd, *args):
        self.calls.append(args[:2])
        return wr.run_git(cwd, *args)

    def reap(self, **kw):
        kw.setdefault("execute", True)
        kw.setdefault("git", self.logged_git)
        kw.setdefault("drop", lambda key: self.dropped.append(key) or True)
        return wr.reap(str(self.repo), root=self.root, **kw)

    def branches(self):
        return git(self.repo, "branch", "--list").split()

    def test_a_tree_landed_by_byte_copy_keeps_its_base_head_and_is_reaped_with_its_branch(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        self.assertNotEqual(git(tree, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "HEAD"))      # "HEAD is in main" would miss it
        key = worktrees.key_of(tree)
        report = self.reap()
        self.assertEqual([r["tree"] for r in report["removed"]], ["t1"], report)
        self.assertFalse(tree.exists())
        self.assertNotIn("t1", self.branches())
        self.assertEqual(self.dropped, [key])
        self.assertEqual((report["removed"][0]["paths"], report["removed"][0]["branch_deleted"]), (1, True))
        self.assertTrue(self.repo.exists())

    def test_one_byte_different_keeps_the_whole_tree(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.edit(tree, "b.txt", "b1\n")
        self.land("a.txt", "a1\n")
        self.land("b.txt", "b1!\n")
        report = self.reap()
        self.assertEqual((report["removed"], report["kept"]), ([], {"bytes not in main": 1}), report)
        self.assertTrue(tree.exists())
        self.assertEqual(self.dropped, [])

    def test_a_landing_later_superseded_still_counts_as_landed(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        self.land("a.txt", "a2\n")
        self.assertEqual([r["tree"] for r in self.reap()["removed"]], ["t1"])

    def test_a_dirty_revert_to_an_older_blob_of_the_path_is_kept(self):
        self.land("a.txt", "a-cur\n")                       # the tree is cut after this: its base holds a-cur, older history holds a0
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a0\n")
        self.land("b.txt", "b1\n")
        report = self.reap()
        self.assertEqual((report["removed"], report["kept"]), ([], {"bytes not in main": 1}), report)

    def test_a_blob_that_exists_in_main_at_another_path_does_not_count(self):
        tree = self.cut("t1")
        self.edit(tree, "x.txt", "a0\n")                    # a.txt already holds exactly these bytes in main
        self.land("y.txt", "other\n")
        report = self.reap()
        self.assertEqual((report["removed"], report["kept"]), ([], {"bytes not in main": 1}), report)

    def test_red_control_the_path_aware_match_is_what_keeps_those_trees(self):
        """With the lookup widened to every blob in main, the revert tree above would be reaped: the pin bites."""
        self.land("a.txt", "a-cur\n")
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a0\n")
        self.land("b.txt", "b1\n")
        everything = lambda repo, base, paths, git_: {p: {"a0"} for p in paths} | {}
        with mock.patch.object(wr, "main_history", everything), mock.patch.object(wr, "hash_files", lambda t, f, g: ["a0"] * len(f)):
            self.assertEqual([r["tree"] for r in self.reap()["removed"]], ["t1"])

    def test_an_unlanded_deletion_is_kept_and_a_landed_one_is_reaped(self):
        tree = self.cut("t1")
        (tree / "b.txt").unlink()
        first = self.reap()
        self.assertEqual((first["removed"], first["kept"]), ([], {"deleted here, still in main": 1}), first)
        (self.repo / "b.txt").unlink()
        self.commit("land the deletion")
        self.assertEqual([r["tree"] for r in self.reap()["removed"]], ["t1"])

    def test_a_rename_needs_both_halves_to_have_landed(self):
        tree = self.cut("t1")
        os.replace(tree / "c.txt", tree / "d.txt")
        self.land("d.txt", "c0\n")                          # the add landed, the delete did not
        self.assertEqual(self.reap()["kept"], {"deleted here, still in main": 1})
        (self.repo / "c.txt").unlink()
        self.commit("land the rest of the rename")
        self.assertEqual([r["tree"] for r in self.reap()["removed"]], ["t1"])

    def test_a_tree_with_no_changed_path_stays_until_the_desk_names_it(self):
        tree = self.cut("t1")
        report = self.reap()
        self.assertEqual((report["removed"], report["kept"]), ([], {"no work recorded": 1}))
        self.assertEqual([r["tree"] for r in self.reap(only="t1")["removed"]], ["t1"])
        self.assertFalse(tree.exists())

    def test_the_desks_release_still_keeps_a_tree_with_work_that_has_not_landed(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "mine\n")
        report = self.reap(only="t1")
        self.assertEqual(report["removed"], [])
        self.assertTrue(tree.exists())

    def test_a_busy_chair_a_keep_marker_a_lock_and_a_foreign_folder_are_never_touched(self):
        landed = {}
        for name in ("busy", "marked", "locked", "free"):
            landed[name] = self.cut(name)
            self.edit(landed[name], "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        put(landed["marked"] / wr.KEEP_MARKER, "")
        git(self.repo, "worktree", "lock", str(landed["locked"]))
        outside = self.cut("outside", where=self.repo.parent)
        self.edit(outside, "a.txt", "a1\n")
        owners = {worktrees.key_of(landed["busy"]): "eng1"}
        report = self.reap(owners=lambda: owners, busy=lambda chair: "not idle")
        self.assertEqual([r["tree"] for r in report["removed"]], ["free"], report)
        for name in ("busy", "marked", "locked"):
            self.assertTrue(landed[name].exists(), name)
        self.assertTrue(outside.exists() and self.repo.exists())
        self.assertEqual(report["kept"]["chair busy"], 1)
        self.assertEqual(report["kept"]["has a .keep marker"], 1)
        self.assertEqual(report["kept"]["locked or prunable"], 1)
        self.assertEqual(report["kept"]["not a link-free direct child of the worktrees root"], 1)

    def test_a_chair_that_turns_busy_between_the_listing_and_the_final_check_keeps_its_tree(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        asked = []
        owners = {worktrees.key_of(tree): "eng1"}
        report = self.reap(owners=lambda: owners, busy=lambda chair: asked.append(chair) or ("" if len(asked) == 1 else "not idle"))
        self.assertEqual(report["removed"], [])
        self.assertEqual((asked, report["kept"]), (["eng1", "eng1"], {"chair busy": 1}))
        self.assertTrue(tree.exists())

    def test_the_locks_are_held_from_the_final_check_through_the_remove_and_the_drop_and_the_branch_goes_last(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        order = []

        @contextlib.contextmanager
        def fence():
            order.append("lock")
            yield
            order.append("unlock")

        def logged(cwd, *args):
            order.append(" ".join(args[:2]))
            return wr.run_git(cwd, *args)
        self.reap(fence=fence, git=logged, drop=lambda key: order.append("drop") or True)
        tail = order[order.index("lock"):]
        self.assertEqual([x for x in tail if x in ("lock", "unlock", "worktree remove", "drop", "branch -D", "merge-base main")],
                         ["lock", "merge-base main", "worktree remove", "drop", "branch -D", "unlock"])

    def test_a_failed_git_read_removes_nothing_and_says_so(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")

        def failing(cwd, *args):
            if args[0] == "log":
                raise wr.ReapError("git log exited 128: boom")
            return wr.run_git(cwd, *args)
        report = self.reap(git=failing)
        self.assertEqual(report["removed"], [])
        self.assertIn("boom", report["failed"])
        self.assertTrue(tree.exists())

    def test_a_branch_that_will_not_go_stops_the_run_after_its_tree_is_receipted(self):
        trees = [self.cut(name) for name in ("t1", "t2")]
        for tree in trees:
            self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")

        def failing(cwd, *args):
            if args[:2] == ("branch", "-D"):
                raise wr.ReapError("git branch exited 1: boom")
            return wr.run_git(cwd, *args)
        receipts = []
        report = self.reap(git=failing, record=lambda event, meta: receipts.append(meta["tree"]))
        self.assertEqual(([r["tree"] for r in report["removed"]], receipts), (["t1"], ["t1"]))
        self.assertFalse(report["removed"][0]["branch_deleted"])
        self.assertIn("boom", report["failed"])
        self.assertFalse(trees[0].exists())
        self.assertTrue(trees[1].exists())                  # nothing further is removed this run

    def test_a_dry_run_removes_nothing_and_lists_what_it_would(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        report = self.reap(execute=False)
        self.assertEqual((report["would_remove"], report["removed"], report["dry_run"]), (["t1"], [], True))
        self.assertTrue(tree.exists())
        self.assertIn("t1", self.branches())

    def test_a_folder_under_the_root_that_git_does_not_list_is_counted_not_judged(self):
        (self.wt / "distro-old").mkdir()
        report = self.reap()
        self.assertEqual(report["unregistered"], 1)

    def test_the_limit_caps_removals_per_run(self):
        for name in ("t1", "t2", "t3"):
            self.edit(self.cut(name), "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        self.assertEqual(len(self.reap(limit=2)["removed"]), 2)

    # --- the correction round (qc_a 1682127/1682129 on Fable's 14): every state of a path, a bound tree, a tree that moves ----------

    def kept_only(self, tree, category):
        report = self.reap()
        self.assertEqual((report["removed"], report["kept"]), ([], {category: 1}), report)
        self.assertTrue(tree.exists())
        return report

    def test_f1_a_committed_edit_hidden_by_a_landed_working_file_keeps_the_tree(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "mine\n")
        git(tree, "commit", "-qam", "unlanded")
        self.land("a.txt", "theirs\n")
        self.edit(tree, "a.txt", "theirs\n")                # the working file is main's: only HEAD still holds "mine"
        self.kept_only(tree, "HEAD holds bytes not in main")
        self.assertIn("t1", self.branches())

    def test_f1_a_staged_edit_hidden_by_a_landed_working_file_keeps_the_tree(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "mine\n")
        git(tree, "add", "a.txt")
        self.land("a.txt", "theirs\n")
        self.edit(tree, "a.txt", "theirs\n")
        self.kept_only(tree, "index holds bytes not in main")

    def test_f1_a_committed_new_file_deleted_unstaged_keeps_the_tree(self):
        tree = self.cut("t1")
        self.edit(tree, "new.txt", "mine\n")
        git(tree, "add", "new.txt")
        git(tree, "commit", "-qm", "new")
        (tree / "new.txt").unlink()                         # absent in the tree, absent from main: the old proof passed it
        self.kept_only(tree, "HEAD holds bytes not in main")

    def test_f1_a_committed_and_a_staged_edit_are_reaped_once_their_bytes_landed(self):
        committed, staged = self.cut("t1"), self.cut("t2")
        self.edit(committed, "a.txt", "theirs\n")
        git(committed, "commit", "-qam", "landed bytes")
        self.edit(staged, "a.txt", "theirs\n")
        git(staged, "add", "a.txt")
        self.land("a.txt", "theirs\n")
        self.assertEqual(sorted(r["tree"] for r in self.reap()["removed"]), ["t1", "t2"])

    def test_f5_a_path_that_cannot_be_read_is_not_a_deletion(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.edit(tree, "u.txt", "mine, not landed\n")
        self.land("a.txt", "a1\n")
        real = os.lstat

        def unreadable(path, *args, **kw):
            if str(path).endswith("u.txt"):
                raise PermissionError(13, "denied")
            return real(path, *args, **kw)
        with mock.patch.object(wr.os, "lstat", unreadable):
            self.kept_only(tree, "a link or folder")
        self.assertEqual(wr.tree_state(str(tree), "gone.txt"), None)         # a real absence still proves one

    def test_f7_a_keep_marker_made_after_the_listing_keeps_the_tree_even_when_git_ignores_it(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        with open(self.repo / ".git" / "info" / "exclude", "a", encoding="utf-8") as f:
            f.write(f"{wr.KEEP_MARKER}\n")

        @contextlib.contextmanager
        def late_marker():
            put(tree / wr.KEEP_MARKER, "")
            yield
        report = self.reap(fence=late_marker)
        self.assertEqual((report["removed"], report["kept"]), ([], {"no longer eligible": 1}), report)
        self.assertTrue(tree.exists())

    def test_f8_a_tree_that_gains_a_commit_after_the_judgment_keeps_its_branch_and_tree(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        hashed = []

        def moving(cwd, *args):
            out = wr.run_git(cwd, *args)
            if args[0] == "hash-object":
                hashed.append(1)
                if len(hashed) == 2:                          # the second judgment is the one under the fence
                    put(tree / "late.txt", "written meanwhile\n")
                    git(tree, "add", "late.txt")
                    git(tree, "commit", "-qm", "late")
            return out
        report = self.reap(git=moving)
        self.assertEqual((report["removed"], report["kept"]), ([], {"changed under the check": 1}), report)
        self.assertTrue((tree / "late.txt").exists())
        self.assertIn("t1", self.branches())

    def test_f8_the_receipt_names_the_tip_branch_and_main_the_judgment_saw(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        tip, main = git(tree, "rev-parse", "HEAD").strip(), git(self.repo, "rev-parse", "main").strip()
        receipt = self.reap()["removed"][0]
        self.assertEqual((receipt["tip"], receipt["branch"], receipt["main"]), (tip, "t1", main))

    def merged_side(self, strategy):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "side\n")
        git(self.repo, "checkout", "-q", "-b", "side")
        self.land("a.txt", "side\n")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "-q", "--no-ff", *strategy, "side", "-m", "merge side")
        return tree

    def test_f12_a_blob_only_a_discarded_side_branch_held_is_not_in_main(self):
        tree = self.merged_side(["-s", "ours"])             # main's tree keeps a0: "side" was never main's
        self.assertEqual(git(self.repo, "show", "main:a.txt"), "a0\n")
        self.kept_only(tree, "bytes not in main")

    def test_f12_a_side_branch_that_main_really_took_is_reaped(self):
        tree = self.merged_side([])
        self.assertEqual(git(self.repo, "show", "main:a.txt"), "side\n")
        self.assertEqual([r["tree"] for r in self.reap()["removed"]], ["t1"])
        self.assertFalse(tree.exists())

    def test_f13_an_edit_git_is_told_not_to_watch_keeps_the_tree(self):
        trees = {flag: self.cut(flag.strip("-")) for flag in ("--assume-unchanged", "--skip-worktree")}
        self.land("a.txt", "a1\n")
        for flag, tree in trees.items():
            self.edit(tree, "a.txt", "a1\n")
            self.edit(tree, "b.txt", "hidden, not landed\n")
            git(tree, "update-index", flag, "b.txt")
            self.assertEqual(git(tree, "status", "--porcelain").split(), ["M", "a.txt"])      # status really does not show it
        report = self.reap()
        self.assertEqual((report["removed"], report["kept"]), ([], {"a path git is told not to watch": 2}), report)
        self.assertTrue(all(tree.exists() for tree in trees.values()))

    def test_f3_a_binding_that_will_not_drop_still_leaves_the_receipt_the_event_and_the_branch_delete(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        events = []

        def refusing(key):
            raise worktrees.WorktreeError("the bindings file cannot be read: PermissionError")
        report = self.reap(drop=refusing, record=lambda event, meta: events.append((event, meta["tree"])))
        self.assertEqual(([r["tree"] for r in report["removed"]], events), (["t1"], [(wr.EVENT, "t1")]))
        self.assertEqual((report["removed"][0]["binding_dropped"], report["removed"][0]["branch_deleted"]), (False, True))
        self.assertIn("t1: the tree is gone, its binding stays", report["failed"])
        self.assertNotIn("t1", self.branches())

    def test_f4_a_bound_tree_stays_whatever_the_chair_does_and_the_desks_release_does_not_skip_it(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        owners = {worktrees.key_of(tree): "eng1"}
        for only in (None, "t1"):
            report = self.reap(owners=lambda: owners, only=only)
            self.assertEqual((report["removed"], list(report["kept"])), ([], ["chair busy"]), report)
            self.assertIn("bound to eng1", report["kept_detail"][0][1])
        owners.clear()                                      # the Desk unbinds it: now it goes
        self.assertEqual([r["tree"] for r in self.reap(owners=lambda: owners)["removed"]], ["t1"])

    def test_f14_a_binding_whose_stamp_cannot_be_verified_keeps_the_tree(self):
        tree = self.cut("t1")
        self.edit(tree, "a.txt", "a1\n")
        self.land("a.txt", "a1\n")
        owners = {worktrees.key_of(tree): worktrees.UNVERIFIED}
        report = self.reap(owners=lambda: owners)
        self.assertEqual((report["removed"], report["kept_detail"][0][1]), ([], "chair busy: its binding cannot be verified"), report)
        self.assertTrue(tree.exists())


class Bindings(unittest.TestCase):
    def test_a_binding_is_dropped_by_its_key_after_the_tree_is_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, path = pathlib.Path(tmp) / "repo", pathlib.Path(tmp) / "owners.json"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            put(repo / "a.txt", "a\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "first")
            tree = pathlib.Path(tmp) / "wt one"
            git(repo, "worktree", "add", "-q", "--detach", str(tree))
            name = next(p for p in worktrees.projectmap.dirs(repo) if p.endswith("wt one"))
            worktrees.bind(repo, name, "cc12", "dsk", path=path)
            key = worktrees.key_of(tree)
            self.assertEqual(worktrees.bound_by_key(repo, path=path), {key: "cc12"})
            git(repo, "worktree", "remove", "--force", str(tree))
            with self.assertRaises(worktrees.WorktreeError):
                worktrees.unbind(repo, name, path=path)         # what drop replaces: the path no longer resolves
            self.assertTrue(worktrees.drop(key, path=path))
            self.assertFalse(worktrees.drop(key, path=path))

    def test_f14_a_binding_whose_stamp_cannot_be_read_is_unverified_for_the_reaper_and_unbound_for_everyone_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, path = pathlib.Path(tmp) / "repo", pathlib.Path(tmp) / "owners.json"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            put(repo / "a.txt", "a\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "first")
            tree = pathlib.Path(tmp) / "wt one"
            git(repo, "worktree", "add", "-q", "--detach", str(tree))
            name = next(p for p in worktrees.projectmap.dirs(repo) if p.endswith("wt one"))
            worktrees.bind(repo, name, "cc12", "dsk", path=path)
            key = worktrees.key_of(tree)
            unreadable = worktrees.WorktreeError("the gitdir stamp cannot be read")     # the seam fence forbids writing a .git file here
            with mock.patch.object(worktrees, "_stamp", side_effect=unreadable):
                self.assertEqual(worktrees.bound_by_key(repo, path=path), {})
                self.assertEqual(worktrees.bound_by_key(repo, path=path, unverified=True), {key: worktrees.UNVERIFIED})
            self.assertEqual(worktrees.bound_by_key(repo, path=path, unverified=True), {key: "cc12"})
            self.assertEqual(worktrees.bound_by_key(repo, path=tmp + "/none.json", unverified=True), {})      # never bound: not unverified


class Pass(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = pathlib.Path(tmp.name)
        (self.repo / ".git" / "logs").mkdir(parents=True)
        self.head = self.repo / ".git" / "logs" / "HEAD"
        self.head.write_text("x", encoding="utf-8")
        self.clock, self.seen, self.reports = [0.0], [], []

    def reaper(self, **kw):
        return wr.Reaper(self.repo, owners=dict, record=lambda event, meta: self.seen.append(event), now=lambda: self.clock[0], **kw)

    def run_with(self, reaper, **report):
        base = {"removed": [], "failed": None, "main": "m", "trees": 0, "kept": {}, "kept_detail": [], "unregistered": 0}
        with mock.patch.object(wr, "reap", return_value={**base, **report}) as reap:
            result = reaper.pass_()
        return result, reap.call_count

    def test_it_runs_when_main_moves_and_on_the_clock_and_otherwise_stays_quiet(self):
        reaper = self.reaper()
        self.assertEqual(self.run_with(reaper)[1], 1)                      # the first pass
        self.assertEqual(self.run_with(reaper)[1], 0)                      # nothing moved
        os.utime(self.head, ns=(1, self.head.stat().st_mtime_ns + 5_000_000_000))
        self.assertEqual(self.run_with(reaper)[1], 1)                      # main moved
        self.clock[0] += wr.PERIOD_S + 1
        self.assertEqual(self.run_with(reaper)[1], 1)                      # the clock

    def test_it_waits_for_a_settled_boot(self):
        self.assertEqual(self.run_with(self.reaper(ready=lambda: False))[1], 0)

    def test_a_failed_run_is_raised_again_each_cycle_until_a_run_succeeds_and_a_removal_is_summarised(self):
        reaper = self.reaper()
        with self.assertRaises(wr.ReapError):
            self.run_with(reaper, failed="boom")
        with self.assertRaises(wr.ReapError):
            self.run_with(reaper)                                           # not due, still failed: the error stays on the cockpit
        self.clock[0] += wr.PERIOD_S + 1
        self.run_with(reaper, removed=[{"tree": "t1"}])
        self.assertEqual(self.run_with(reaper)[1], 0)                      # healed: quiet again
        self.assertEqual(self.seen, [wr.SUMMARY, wr.SUMMARY])


class Cli(unittest.TestCase):
    def test_the_command_is_a_dry_run_unless_told_and_names_one_tree_on_request(self):
        report = {"failed": None}
        with mock.patch.object(wr, "reap", return_value=report) as reap, mock.patch("builtins.print"):
            self.assertEqual(wr.main([]), 0)
            self.assertEqual((reap.call_args.kwargs["execute"], reap.call_args.kwargs["only"]), (False, None))
            self.assertEqual(wr.main(["--execute", "--tree", "t1", "--max", "3"]), 0)
            self.assertEqual((reap.call_args.kwargs["execute"], reap.call_args.kwargs["only"], reap.call_args.kwargs["limit"]), (True, "t1", 3))
            reap.return_value = {"failed": "x"}
            self.assertEqual(wr.main([]), 1)

    def test_f9_a_negative_cap_is_refused_before_anything_is_judged(self):
        with mock.patch.object(wr, "reap") as reap, contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                wr.main(["--execute", "--max", "-1"])
        self.assertIn("negative", err.getvalue())
        reap.assert_not_called()

    def test_the_command_never_writes_the_bindings_file_and_reads_unverified_bindings(self):
        with mock.patch.object(wr, "reap", return_value={"failed": None}) as reap, mock.patch("builtins.print"), \
                mock.patch.object(worktrees, "bound_by_key", return_value={}) as bound:
            wr.main(["--execute"])
            kw = reap.call_args.kwargs
            self.assertEqual(kw["drop"]("k"), False)
            kw["owners"]()
        self.assertTrue(bound.call_args.kwargs["unverified"] and bound.call_args.kwargs["strict"])


if __name__ == "__main__":
    unittest.main()
