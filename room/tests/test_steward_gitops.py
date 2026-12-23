"""orch#144 S7b(i): a linked room runs one git op on the Steward's order (room/steward_gitops.py), against a real git repo under this
tree's gitignored _scratch (inside C:\\projects, so the Steward's real judge sees contained paths) and the real Steward rules.

    python -m unittest room.tests.test_steward_gitops
"""
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import threading
import tracemalloc
import unittest
from unittest import mock

from room import config, db, mcp, roomconfig, steward, steward_git, steward_gitops as sg, steward_judge as sj, steward_link as link, worktrees
from room.store import Store

RID = "0123456789abcdef0123456789abcdef"
SCRATCH = pathlib.Path(config.REPO) / "_scratch"


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def rmtree(path):
    """shutil.rmtree that also takes git's read-only object files (Windows refuses them otherwise, which left the temp repos behind)."""
    def writable(func, target, _error):
        os.chmod(target, stat.S_IWRITE)
        func(target)
    shutil.rmtree(path, onerror=writable)


class Ledger:
    def __init__(self):
        self.rows = {}

    def once(self, rid, action, sha):
        row = self.rows.get(rid)
        if row is None:
            self.rows[rid] = {"sha": sha, "done": None}
            return link.NEW, None
        if row["sha"] != sha:
            return link.CHANGED, None
        return (link.PENDING, None) if row["done"] is None else (link.SAME_DONE, row["done"])

    def record(self, rid, outcome, detail):
        self.rows[rid]["done"] = {"outcome": outcome, "detail": detail}


class Repo(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(exist_ok=True)
        self.repo = pathlib.Path(tempfile.mkdtemp(prefix="gitops_", dir=SCRATCH))
        self.addCleanup(rmtree, self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / ".gitignore").write_text("_scratch/\n")
        (self.repo / "a.txt").write_text("one\n")
        git(self.repo, "add", "a.txt", ".gitignore")
        git(self.repo, "commit", "-q", "-m", "first")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.ledger, self.rows, self.bound = Ledger(), [], {}
        self.repo_s = str(self.repo).replace("\\", "/")

    def emit(self, phase, meta):
        self.rows.append((phase, meta))
        return True

    def view(self, repo, only=None):
        return steward_git.view(repo, bound=self.bound, only=only)

    def run_op(self, op, args=None, expect=None, rid=RID, **kw):
        return sg.run(self.repo, self.ledger.once, self.ledger.record, self.emit, rid,
                      {"op": op, "args": args or {}, "expect": expect or {}}, view=self.view, **kw)

    def refused(self, *a, **kw):
        with self.assertRaises(sg.GitOpError) as caught:
            self.run_op(*a, **kw)
        self.assertEqual(caught.exception.status, 409)
        return caught.exception.detail

    def add_worktree(self, name="w1", branch="feat"):
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(self.repo / "_scratch" / "wt" / name), self.base)
        return f"_scratch/wt/{name}"


class Ops(Repo):
    def test_ff_moves_the_branch_and_the_answer_and_rows_say_so(self):
        rel = self.add_worktree()
        (self.repo / "a.txt").write_text("two\n")
        git(self.repo, "commit", "-q", "-am", "second")
        tip = git(self.repo, "rev-parse", "main")
        out = self.run_op("ff", {"worktree": rel, "source_ref": "main"},
                          {"branch": "feat", "head": self.base, "source_ref": "main", "source_head": tip, "dirty": False})
        self.assertEqual((out["outcome"], out["op"], out["exit"], out["head_before"], out["head_after"]), ("ran", "ff", 0, self.base, tip))
        self.assertEqual(out["rule"], "steward fast-forward")
        self.assertEqual([(p, m["op"], m["receipt_id"]) for p, m in self.rows], [("intent", "ff", RID), ("outcome", "ff", RID)])
        self.assertEqual(self.rows[1][1]["outcome"], "ran")

    def test_a_divergent_branch_is_a_named_ff_refusal_with_the_head_unchanged(self):
        rel = self.add_worktree()
        wt = self.repo / "_scratch" / "wt" / "w1"
        (wt / "b.txt").write_text("b\n")
        git(wt, "add", "b.txt")
        git(wt, "commit", "-q", "-m", "feat work")
        head = git(wt, "rev-parse", "HEAD")
        (self.repo / "a.txt").write_text("two\n")
        git(self.repo, "commit", "-q", "-am", "main moved")
        why = self.refused("ff", {"worktree": rel, "source_ref": "main"},
                           {"branch": "feat", "head": head, "source_ref": "main", "source_head": git(self.repo, "rev-parse", "main"), "dirty": False})
        self.assertIn("ff-refused: not a fast-forward", why)
        self.assertEqual(git(wt, "rev-parse", "HEAD"), head)
        self.assertEqual(self.rows[-1][1]["outcome"], "refused")

    def test_worktree_add_makes_an_unbound_tree_and_remove_takes_a_clean_one(self):
        out = self.run_op("worktree_add", {"name": "n1", "branch": "nb", "base_ref": "main"},
                          {"base_ref": "main", "base_head": self.base, "path_absent": True})
        self.assertTrue(out["unbound"])
        self.assertTrue((self.repo / "_scratch" / "wt" / "n1" / "a.txt").exists())
        out = self.run_op("worktree_remove", {"name": "n1"}, {"head": self.base, "dirty": False}, rid="1" * 32)
        self.assertEqual(out["outcome"], "ran")
        self.assertFalse((self.repo / "_scratch" / "wt" / "n1").exists())

    def test_branch_delete_and_prune_and_the_reads(self):
        git(self.repo, "branch", "old")
        out = self.run_op("branch_delete", {"branch": "old"}, {"branch": "old", "tip": self.base})
        self.assertEqual(out["outcome"], "ran")
        self.assertEqual(self.run_op("worktree_list", rid="2" * 32)["outcome"], "ran")
        self.assertEqual(self.run_op("status", {"worktree": "."}, rid="3" * 32)["outcome"], "ran")
        self.assertEqual(self.run_op("prune", expect={"prunable_sha": self.view(self.repo)["prunable_sha"]}, rid="4" * 32)["outcome"], "ran")


class BindFence(Repo):
    """R16: a Desk bind (or unbind) cannot land between the Steward op's bound-worktree read and the end of its git."""

    def test_a_bind_waits_for_the_running_op_and_then_lands(self):
        owners = self.repo / "owners.json"
        done, during = threading.Event(), []

        def bind():
            with mock.patch.object(worktrees, "_where", return_value=self.repo), mock.patch.object(worktrees, "_stamp", return_value="s"), \
                    mock.patch.object(worktrees, "root", return_value=worktrees.resolve.real(str(self.repo.parent))):
                worktrees.bind(self.repo_s, "w1", "engi2", "dsk", path=owners)
            done.set()

        def execute(argv, repo):
            threading.Thread(target=bind, daemon=True).start()
            during.append(done.wait(0.5))                 # the op holds the fence: the bind must still be waiting
            during.append(owners.exists())
            return 0, ""

        git(self.repo, "branch", "old")
        out = self.run_op("branch_delete", {"branch": "old"}, {"branch": "old", "tip": self.base}, execute=execute)
        self.assertEqual(out["outcome"], "ran")
        self.assertEqual(during, [False, False], "a bind landed while the Steward op was running")
        self.assertTrue(done.wait(5), "the bind never ran after the op ended")
        self.assertTrue(owners.exists())

    def test_an_unbind_waits_too_and_the_fence_is_released_after_a_refusal(self):
        done = threading.Event()
        self.bound = {self.add_worktree(): "engi2"}
        self.assertIn("bound to engi2", self.refused("branch_delete", {"branch": "feat"}, {"branch": "feat", "tip": self.base}))
        def unbind():
            with mock.patch.object(worktrees, "_where", return_value=self.repo):
                worktrees.unbind(self.repo_s, "w1", path=self.repo / "owners.json")
            done.set()
        threading.Thread(target=unbind, daemon=True).start()
        self.assertTrue(done.wait(5), "a refused op left the fence held")


class Refusals(Repo):
    def test_a_stale_expect_a_dirty_tree_and_a_bound_worktree_are_refused_by_name_and_nothing_runs(self):
        rel = self.add_worktree()
        wt = self.repo / "_scratch" / "wt" / "w1"
        args = {"name": "w1"}
        self.assertIn("not at expect.head", self.refused("worktree_remove", args, {"head": "f" * 40, "dirty": False}, rid="1" * 32))
        (wt / "dirty.txt").write_text("x")
        self.assertIn("not clean", self.refused("worktree_remove", args, {"head": self.base, "dirty": False}, rid="2" * 32))
        (wt / "dirty.txt").unlink()
        self.bound = {rel: "engi2"}
        self.assertIn("bound to engi2", self.refused("worktree_remove", args, {"head": self.base, "dirty": False}, rid="3" * 32))
        self.assertTrue(wt.exists())
        self.bound = {}
        self.assertEqual(self.run_op("worktree_remove", args, {"head": self.base, "dirty": False}, rid="4" * 32)["outcome"], "ran")

    def test_a_branch_checked_out_in_a_bound_worktree_is_not_deleted(self):
        rel = self.add_worktree()
        self.bound = {rel: "engi2"}
        self.assertIn("bound to engi2", self.refused("branch_delete", {"branch": "feat"}, {"branch": "feat", "tip": self.base}))

    def test_the_stewards_rules_decide_and_a_deny_runs_nothing(self):
        deny = {"class": "steward floor", "disposition": "deny", "why": "no", "rule": "x", "to": None}
        spy = mock.Mock(return_value=(0, ""))
        with mock.patch.object(sj, "judge", return_value=deny):
            why = self.refused("fetch", execute=spy)
        self.assertIn("refused by the Steward's rules (steward floor)", why)
        spy.assert_not_called()

    def refused_on(self, view, op, args, expect, spy):
        rid = f"{len(self.ledger.rows):032x}"          # a fresh receipt each call: a repeat would answer the recorded refusal
        with self.assertRaises(sg.GitOpError) as caught:
            sg.run(self.repo, self.ledger.once, self.ledger.record, self.emit, rid, {"op": op, "args": args, "expect": expect}, view=view, execute=spy)
        spy.assert_not_called()
        return caught.exception.detail

    def test_a_partial_view_refuses_every_mutating_op_and_runs_nothing(self):
        rel = self.add_worktree()
        self.add_worktree("w2", "feat2")
        remove = ("worktree_remove", {"name": "w1"}, {"head": self.base, "dirty": False})
        spy = mock.Mock(return_value=(0, ""))
        bindings_down = mock.Mock(side_effect=steward_git.worktrees.WorktreeError("no bindings file"))
        with mock.patch.object(steward_git.worktrees, "bound", bindings_down):      # a failed bindings read must not read as "nobody is bound"
            self.assertIn("could not be read completely: bindings", self.refused_on(steward_git.view, *remove, spy))
        real = steward_git.projectmap._Git

        def status_down(directory, deadline):
            run = real(directory, deadline)

            def call(*args):
                if args[0] == "status":
                    raise steward_git.projectmap.GitError("status failed")
                return run(*args)
            return call
        with mock.patch.object(steward_git.projectmap, "_Git", status_down):         # a failed status read must not read as "clean"
            self.assertIn("could not be read completely", self.refused_on(lambda r, only=None: steward_git.view(r, bound={}), *remove, spy))
        with mock.patch.object(steward_git, "WORKTREE_CAP", 1):                       # a truncated list hides bound rows, so prune refuses too
            self.assertIn("more worktrees than", self.refused_on(lambda r, only=None: steward_git.view(r, bound={}), "prune", {}, {"prunable_sha": "x"}, spy))
        self.assertTrue((self.repo / rel).exists())

    def test_an_unreadable_bindings_file_refuses_a_remove_and_runs_nothing(self):
        self.add_worktree()
        bad = self.repo / "_scratch" / "owners.json"
        bad.write_text("{ not json", encoding="utf-8")
        spy = mock.Mock(return_value=(0, ""))
        with mock.patch.object(steward_git.worktrees, "PATH", bad):                  # the real strict reader, not a mock of it
            why = self.refused_on(steward_git.view, "worktree_remove", {"name": "w1"}, {"head": self.base, "dirty": False}, spy)
        self.assertIn("bindings: the bindings file cannot be read", why)
        self.assertTrue((self.repo / "_scratch" / "wt" / "w1").exists())

    def test_an_exception_before_git_runs_is_a_refusal_not_a_may_have_acted(self):
        spy = mock.Mock(return_value=(0, ""))
        with mock.patch.object(sj, "judge", side_effect=RuntimeError("boom")):
            why = self.refused("fetch", execute=spy)
        spy.assert_not_called()
        self.assertIn("RuntimeError before anything ran; nothing was run", why)
        self.assertEqual(self.ledger.rows[RID]["done"]["outcome"], "refused")
        self.assertEqual([p for p, _ in self.rows], ["intent", "outcome"])

    def test_a_failed_worktree_add_or_remove_is_ambiguous_with_its_command_and_exit_and_never_rerun(self):
        spy = mock.Mock(return_value=(128, "fatal: boom"))
        add = self.run_op("worktree_add", {"name": "n1", "branch": "nb", "base_ref": "main"},
                          {"base_ref": "main", "base_head": self.base, "path_absent": True}, execute=spy)
        self.assertEqual((add["outcome"], add["exit"]), ("ambiguous", 128))
        self.assertIn("worktree add", add["command"])
        self.assertIn("never re-run", add["reason"])
        self.add_worktree()
        rem = self.run_op("worktree_remove", {"name": "w1"}, {"head": self.base, "dirty": False}, rid="1" * 32, execute=spy)
        self.assertEqual((rem["outcome"], rem["exit"]), ("ambiguous", 128))
        self.assertEqual(self.ledger.rows["1" * 32]["done"]["outcome"], "partial")
        other = self.refused("ff", {"worktree": ".", "source_ref": "main"},          # any other op's non-zero exit is still a plain refusal
                             {"branch": "main", "head": self.base, "source_ref": "main", "source_head": self.base, "dirty": False},
                             rid="2" * 32, execute=mock.Mock(return_value=(1, "x")))
        self.assertTrue(other.startswith("git exited 1"))

    def test_the_directory_join_keeps_an_absolute_worktree_absolute(self):
        self.assertEqual(sg._where("C:/r", {"path": "."}), "C:/r")
        self.assertEqual(sg._where("C:/r", {"path": "_scratch/wt/a"}), "C:/r/_scratch/wt/a")
        self.assertEqual(sg._where("C:/r", {"path": "D:/other/wt"}), "D:/other/wt")

    def test_an_op_that_is_not_a_string_is_a_400_and_a_git_redirect_variable_never_reaches_the_child(self):
        for op in (["fetch"], {"a": 1}, 5):
            with self.assertRaises(sg.GitOpError) as caught:
                self.run_op(op)
            self.assertEqual(caught.exception.status, 400)
        with mock.patch.dict(os.environ, {"GIT_DIR": "X", "GIT_WORK_TREE": "Y", "GIT_INDEX_FILE": "Z", "GIT_COMMON_DIR": "W"}):
            env = sg._env()
        self.assertFalse(set(sg.REDIRECT) & set(env))
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "core.hooksPath")

    def test_a_bound_tree_past_the_display_cap_is_still_refused_and_an_unbound_one_is_removed(self):
        self.add_worktree("w1", "f1")
        self.add_worktree("w2", "f2")
        self.add_worktree("w3", "f3")
        self.bound = {"_scratch/wt/w3": "engi2"}
        with mock.patch.object(steward_git, "WORKTREE_CAP", 1), mock.patch.object(steward_git, "BRANCH_CAP", 1):
            spy = mock.Mock(return_value=(0, ""))
            self.assertIn("bound to engi2", self.refused("worktree_remove", {"name": "w3"}, {"head": self.base, "dirty": False}, execute=spy))
            self.assertIn("bound to engi2", self.refused("branch_delete", {"branch": "f3"}, {"branch": "f3", "tip": self.base}, rid="1" * 32, execute=spy))
            spy.assert_not_called()
            self.assertEqual(self.run_op("worktree_remove", {"name": "w2"}, {"head": self.base, "dirty": False}, rid="2" * 32)["outcome"], "ran")
            self.assertEqual(self.run_op("branch_delete", {"branch": "f2"}, {"branch": "f2", "tip": self.base}, rid="3" * 32)["outcome"], "ran")

    def test_status_runs_only_in_the_tree_the_op_compares(self):
        self.add_worktree("w1", "f1")
        self.add_worktree("w2", "f2")
        seen = []
        real = steward_git.view
        with mock.patch.object(steward_git, "view", lambda repo, only=None: seen.append(only) or real(repo, bound={}, only=only)):
            sg.run(self.repo, self.ledger.once, self.ledger.record, self.emit, RID,
                   {"op": "worktree_remove", "args": {"name": "w1"}, "expect": {"head": self.base, "dirty": False}})
            sg.run(self.repo, self.ledger.once, self.ledger.record, self.emit, "1" * 32, {"op": "prune", "args": {}, "expect": {"prunable_sha": real(self.repo, bound={})["prunable_sha"]}})
        self.assertEqual(seen, [["_scratch/wt/w1"], []])

    def test_bad_bodies_are_refused_by_name_before_any_row(self):
        for body in ({"op": "fetch"}, {"op": "fetch", "args": {}, "token": 1}, {"op": "log", "args": {}}, {"op": "prune", "args": {}, "expect": {}},
                     {"op": "ff", "args": {}, "expect": {"x": 1}}, [], {"op": "fetch", "args": [], "expect": {}}):
            with self.subTest(body=body), self.assertRaises(sg.GitOpError) as caught:
                sg.run(self.repo, self.ledger.once, self.ledger.record, self.emit, RID, body, view=self.view)
            self.assertEqual(caught.exception.status, 400)
        self.assertEqual((self.rows, self.ledger.rows), ([], {}))

    def test_a_bad_ref_name_and_a_log_that_cannot_take_the_intent_stop_the_op(self):
        self.assertIn("not a plain ref name", self.refused("branch_delete", {"branch": "-D"}, {"branch": "-D", "tip": self.base}))
        spy = mock.Mock(return_value=(0, ""))
        with self.assertRaisesRegex(sg.GitOpError, "intent row could not be logged"):
            sg.run(self.repo, self.ledger.once, self.ledger.record, lambda p, m: False, "5" * 32, {"op": "fetch", "args": {}}, view=self.view, execute=spy)
        spy.assert_not_called()


class StashRemove(Repo):
    """worktree_stash_remove: a dirty worktree is stashed, the stash pinned under tag steward-backup/<receipt>, then removed plainly."""

    OP = "worktree_stash_remove"

    def setUp(self):
        super().setUp()
        git(self.repo, "config", "core.autocrlf", "true")                # this box's global setting: the restore must be byte-faithful under it
        (self.repo / "crlf.txt").write_bytes(b"x\r\ny\r\n")
        git(self.repo, "add", "crlf.txt")
        git(self.repo, "commit", "-q", "-m", "crlf")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.rel = self.add_worktree()
        self.wt = self.repo / "_scratch" / "wt" / "w1"

    def dirty(self):
        (self.wt / "a.txt").write_text("changed\n")
        (self.wt / "crlf.txt").write_bytes(b"y\r\nz\r\n")
        (self.wt / "new.txt").write_bytes(b"\x00\x01binary")
        return {"a.txt": b"changed\n", "crlf.txt": b"y\r\nz\r\n", "new.txt": b"\x00\x01binary"}

    def stash(self, rid=RID, **kw):
        return self.run_op(self.OP, {"name": "w1"}, {"head": self.base}, rid=rid, **kw)

    def spy(self, fail=None, real_too=False):
        """-> (spy, calls): runs the real _execute, except for the argv containing `fail` (a (code, tail) or an exception), recording every argv."""
        calls = []

        def run(argv, repo):
            calls.append(argv)
            hit = fail and next((v for k, v in fail.items() if k in argv), None)
            if isinstance(hit, BaseException):
                raise hit
            if hit and not real_too:
                return hit
            real = sg._execute(argv, repo)
            return hit or real
        return run, calls

    def test_dirt_is_backed_up_pinned_restorable_byte_for_byte_and_the_tree_is_removed(self):
        want = self.dirty()
        out = self.stash()
        oid = out["backup"]
        self.assertEqual((out["outcome"], out["pin"], out["rule"]), ("ran", f"refs/tags/steward-backup/{RID}", "steward worktree remove"))
        self.assertFalse(self.wt.exists())
        self.assertEqual(git(self.repo, "rev-parse", f"refs/tags/steward-backup/{RID}^{{commit}}"), oid)
        git(self.repo, "stash", "drop")                                    # the pin outlives the shared stack
        git(self.repo, "cat-file", "-e", oid)
        self.add_worktree("w2", "feat2")
        back = self.repo / "_scratch" / "wt" / "w2"
        git(back, "stash", "apply", oid)
        for name, data in want.items():          # autocrlf=true checks a text file out as CRLF, so text compares by content and the binary exactly
            norm = (lambda b: b) if name == "new.txt" else (lambda b: b.replace(b"\r\n", b"\n"))
            self.assertEqual(norm((back / name).read_bytes()), norm(data), name)

    def test_the_rows_and_the_receipt_and_a_repeat_all_carry_the_backup(self):
        self.dirty()
        out = self.stash()
        self.assertEqual([p for p, _ in self.rows], ["intent", "backup_ready", "outcome"])
        ready, outcome = self.rows[1][1], self.rows[2][1]
        self.assertEqual((ready["backup"], ready["pin"], outcome["backup"]), (out["backup"], out["pin"], out["backup"]))
        self.assertEqual(out["backup"], json.loads(self.ledger.rows[RID]["done"]["detail"])["backup"])
        again = self.run_op(self.OP, {"name": "w1"}, {"head": self.base}, execute=mock.Mock(side_effect=AssertionError("re-ran")))
        self.assertEqual((again["repeat"], again["backup"], again["pin"]), (True, out["backup"], out["pin"]))

    def test_a_clean_tree_is_removed_with_no_stash(self):
        spy, calls = self.spy()
        out = self.stash(execute=spy)
        self.assertEqual((out["outcome"], "backup" in out), ("ran", False))
        self.assertEqual(len(calls), 1)
        self.assertEqual([p for p, _ in self.rows], ["intent", "outcome"])

    def refused_untouched(self, word, head=None):
        spy, calls = self.spy()
        why = self.refused(self.OP, {"name": "w1"}, {"head": head or self.base}, execute=spy)
        self.assertIn(word, why)
        self.assertEqual(calls, [])                                          # no git write ran: not the stash, not the remove
        self.assertEqual(git(self.repo, "stash", "list"), "")
        self.assertTrue(self.wt.exists())

    def test_an_ignored_file_is_refused_by_name_because_the_remove_would_delete_it(self):
        (self.repo / ".git" / "info" / "exclude").write_text("*.log\n")
        (self.wt / "keep.log").write_text("ignored")
        (self.wt / "a.txt").write_text("changed\n")
        self.refused_untouched("keep.log is ignored")

    def test_an_unmerged_index_is_refused_by_name(self):
        stages = "".join(f"100644 {self.blob(text)} {n}\ta.txt\n" for n, text in ((1, "one\n"), (2, "ours\n"), (3, "theirs\n")))
        done = subprocess.run(["git", "-C", str(self.wt), "update-index", "--index-info"], input=stages.encode(), capture_output=True)    # bytes: no CRLF on the paths
        self.assertEqual(done.returncode, 0, done.stderr)
        self.refused_untouched("a.txt is unmerged")

    def blob(self, text):
        return subprocess.run(["git", "-C", str(self.wt), "hash-object", "-w", "--stdin"], input=text, text=True, capture_output=True, check=True).stdout.strip()

    def test_a_submodule_is_refused_by_name(self):
        git(self.wt, "update-index", "--add", "--cacheinfo", f"160000,{self.base},sub")
        self.refused_untouched("submodule")

    def test_an_untracked_credential_named_file_is_refused_before_a_stash_copies_it_into_the_object_store(self):
        for name in (".env", "deploy.pem"):
            with self.subTest(name):
                (self.wt / name).write_text("s3cret")
                self.refused_untouched(f"untracked {name} is named like a credential")
                (self.wt / name).unlink()
                self.ledger.rows.clear()


    def test_a_credential_named_tracked_file_is_not_refused_only_an_untracked_one(self):
        (self.wt / "tokens.md").write_text("doc")
        git(self.wt, "add", "tokens.md")
        git(self.wt, "commit", "-q", "-m", "doc")
        head = git(self.wt, "rev-parse", "HEAD")
        (self.wt / "tokens.md").write_text("edited")
        out = self.run_op(self.OP, {"name": "w1"}, {"head": head})
        self.assertEqual(out["outcome"], "ran")

    def test_a_nonzero_stash_that_changed_nothing_is_a_refusal_and_one_that_changed_something_is_ambiguous(self):
        self.dirty()
        spy, calls = self.spy({"stash": (1, "fatal: no")})
        why = self.refused(self.OP, {"name": "w1"}, {"head": self.base}, execute=spy)
        self.assertIn("the tree is unchanged", why)
        self.assertEqual(len([c for c in calls if "stash" in c]), 1)
        spy, calls = self.spy({"stash": (1, "fatal: after")}, real_too=True)               # really stashed, then reports failure
        out = self.run_op(self.OP, {"name": "w1"}, {"head": self.base}, rid="1" * 32, execute=spy)
        self.assertEqual(out["outcome"], "ambiguous")
        self.assertIn("never re-run", out["reason"])
        self.assertEqual(out["backup"], git(self.repo, "rev-parse", "stash@{0}"))          # the stash that was made is named, though git said failure
        self.assertNotIn("pin", out)
        self.assertTrue(self.wt.exists())

    def test_a_failed_read_after_a_nonzero_stash_is_ambiguous_never_unchanged(self):
        self.dirty()
        spy, _ = self.spy({"stash": (1, "fatal: no")})
        known = [("a" * 40, "On main: someone else")]
        with mock.patch.object(sg, "_stashes", side_effect=[known, sg.projectmap.GitError("stash list failed")]):
            out = self.stash(execute=spy)
        self.assertEqual(out["outcome"], "ambiguous")
        self.assertNotIn("backup", out)
        self.assertTrue(self.wt.exists())

    def test_a_stash_pushed_by_another_worktree_meanwhile_does_not_hide_ours(self):
        self.dirty()
        (self.repo / "a.txt").write_text("elsewhere\n")
        real = sg._execute

        def spy(argv, repo):
            done = real(argv, repo)
            if "stash" in argv:
                git(self.repo, "stash", "push", "-q", "-m", "foreign")           # now on top of ours
            return done
        out = self.stash(execute=spy)
        self.assertEqual(out["outcome"], "ran")
        self.assertEqual(git(self.repo, "rev-parse", f"refs/tags/steward-backup/{RID}^{{commit}}"), out["backup"])
        self.assertIn(f"steward-backup-{RID}", git(self.repo, "log", "-1", "--format=%s", out["backup"]))

    def test_a_locked_worktree_is_refused_before_the_stash(self):
        self.dirty()
        git(self.repo, "worktree", "lock", str(self.wt))
        spy, calls = self.spy()
        self.assertIn("is locked", self.refused(self.OP, {"name": "w1"}, {"head": self.base}, execute=spy))
        self.assertEqual(calls, [])
        self.assertEqual(git(self.repo, "stash", "list"), "")

    def test_a_stash_timeout_is_ambiguous_and_nothing_is_removed(self):
        self.dirty()
        spy, _ = self.spy({"stash": subprocess.TimeoutExpired("git", 1)})
        out = self.stash(execute=spy)
        self.assertEqual(out["outcome"], "ambiguous")
        self.assertEqual(self.ledger.rows[RID]["done"]["outcome"], "partial")
        self.assertTrue(self.wt.exists())

    def ambiguous_with_backup(self, fail, word, emit=None, pinned=True):
        self.dirty()
        if emit:
            self.emit = emit
        spy, _ = self.spy(fail)
        out = self.stash(execute=spy)
        self.assertEqual(out["outcome"], "ambiguous", out)
        self.assertIn(word, out["reason"])
        self.assertRegex(out["backup"], r"^[0-9a-f]{40}$")
        if pinned:
            self.assertEqual(out["pin"], f"refs/tags/steward-backup/{RID}")
        else:                                                                # the answer names a pin only when the tag verified
            self.assertNotIn("pin", out)
            self.assertNotIn("pin", self.run_op(self.OP, {"name": "w1"}, {"head": self.base}, execute=mock.Mock(side_effect=AssertionError("re-ran"))))
        self.assertTrue(self.wt.exists())                                    # nothing was removed on any of these paths
        self.assertEqual(self.ledger.rows[RID]["done"]["outcome"], "partial")

    def test_a_failed_pin_names_the_backup_and_removes_nothing(self):
        self.ambiguous_with_backup({"tag": (1, "fatal: pin")}, "not pinned", pinned=False)

    def test_a_failed_remove_after_the_backup_is_ambiguous_and_names_the_backup(self):
        self.ambiguous_with_backup({"remove": (1, "fatal: rm")}, "never re-run")

    def test_an_unlogged_backup_row_stops_before_the_remove_and_names_the_backup(self):
        self.ambiguous_with_backup({}, "backup_ready row was not logged", emit=lambda phase, meta: phase != "backup_ready")


    def test_a_bound_tree_and_a_stale_head_are_refused_before_anything_runs(self):
        self.dirty()
        spy, calls = self.spy()
        self.bound = {self.rel: "engi2"}
        self.assertIn("bound to engi2", self.refused(self.OP, {"name": "w1"}, {"head": self.base}, execute=spy))
        self.bound = {}
        self.assertIn("not at expect.head", self.refused(self.OP, {"name": "w1"}, {"head": "f" * 40}, rid="1" * 32, execute=spy))
        self.assertEqual(calls, [])

    def test_the_names_regex_is_a_screen_of_credential_names_only(self):
        for name in (".env", ".env.local", "room.token", "x/id_rsa", "deploy.pem", "k.key", "my_secret.txt", "credentials.json", "auth.json", "a/password.txt"):
            self.assertTrue(sg.SECRET_NAME.search(name), name)
        for name in ("a.txt", "readme.md", "src/envelope.py", "keyboard.py", "monkey.txt"):
            self.assertFalse(sg.SECRET_NAME.search(name), name)


class Receipt(Repo):
    def test_a_repeat_answers_the_first_outcome_and_runs_nothing_and_a_pending_or_changed_one_is_refused(self):
        spy = mock.Mock(return_value=(0, "ok"))
        first = self.run_op("worktree_list", execute=spy)
        again = self.run_op("worktree_list", execute=spy)
        self.assertEqual((spy.call_count, again["repeat"], again["outcome"], again["op"]), (1, True, first["outcome"], "worktree_list"))
        self.assertEqual(len(self.rows), 2)
        self.ledger.rows["6" * 32] = {"sha": link.action_sha(sg.ACTION, self.repo_s, {"op": "fetch", "args": {}, "expect": {}}), "done": None}
        self.assertIn("pending", self.refused("fetch", rid="6" * 32))
        self.assertIn("another action", self.refused("prune", expect={"prunable_sha": "0" * 64}))

    def test_a_timeout_is_ambiguous_and_is_recorded_so_it_is_never_rerun(self):
        out = self.run_op("worktree_list", execute=mock.Mock(side_effect=subprocess.TimeoutExpired("git", 1)))
        self.assertEqual(out["outcome"], "ambiguous")
        self.assertEqual(self.ledger.rows[RID]["done"]["outcome"], "partial")
        again = self.run_op("worktree_list", execute=mock.Mock(side_effect=AssertionError("re-ran")))
        self.assertEqual((again["outcome"], again["repeat"]), ("ambiguous", True))


class Caller(Repo):
    """room_git on the REAL producer's answer (orch#176): sg.run's own dict is the 200 the Steward room's actual _steward_result reads, so a
    shape its echo accepts but its outcome arm cannot read fails here, as it did live (receipt 344fc6fb)."""
    TOML = '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n'

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        was = roomconfig.freeze(roomconfig.parse(self.TOML))
        self.addCleanup(roomconfig.freeze, was)

    def through_caller(self, op, args, expect, rid=RID, **kw):
        """-> (the producer's answer, room_git's result for it, the caller's summary meta)."""
        out = self.run_op(op, args, expect, rid=rid, **kw)
        with mock.patch.object(steward, "is_steward_room", return_value=True), mock.patch.object(link, "call", return_value=(200, out, rid)):
            result = self.room.call("oc", "room_git", {"room": "alpha", "op": op, "args": args, "expect": expect, "receipt_id": rid})
        meta = [e["meta"] for e in self.store.events.values() if e["meta"].get("event") == "steward_call" and e["meta"]["receipt_id"] == rid][-1]
        return out, result, meta

    def test_a_ran_a_repeated_and_an_ambiguous_answer_each_keep_their_outcome_word_through_the_caller(self):
        for label, rid, kw in (("ran", "1" * 32, {}), ("ambiguous", "2" * 32, {"execute": mock.Mock(side_effect=subprocess.TimeoutExpired("git", 1))})):
            out, result, meta = self.through_caller("worktree_list", {}, {}, rid, **kw)
            with self.subTest(label=label):
                self.assertEqual((out["outcome"], result["answer"], result["receipt_id"]), (label, out, rid))
                self.assertEqual((meta["kind"], meta["outcome"]), ("git", label))
            again, result, _ = self.through_caller("worktree_list", {}, {}, rid, execute=mock.Mock(side_effect=AssertionError("re-ran")))
            with self.subTest(label=f"{label}, repeat"):
                self.assertEqual((again["repeat"], result["answer"]["outcome"]), (True, label))

    def test_a_stash_remove_that_ran_keeps_its_outcome_word_with_its_backup_and_pin_through_the_caller(self):
        rel = self.add_worktree()
        (self.repo / rel / "a.txt").write_text("changed\n")
        out, result, meta = self.through_caller("worktree_stash_remove", {"name": "w1"}, {"head": self.base})
        self.assertEqual((out["outcome"], result["answer"]["pin"], meta["outcome"]), ("ran", f"refs/tags/steward-backup/{RID}", "ran"))
        self.assertEqual(result["answer"]["backup"], out["backup"])
        again, result, _ = self.through_caller("worktree_stash_remove", {"name": "w1"}, {"head": self.base})
        self.assertEqual((again["repeat"], result["answer"]["outcome"], result["answer"]["pin"]), (True, "ran", out["pin"]))


class Tail(unittest.TestCase):
    """_execute's returned tail, with git's own output stood in for."""

    def execute(self, stdout, stderr):
        done = subprocess.CompletedProcess(["git"], 0, stdout, stderr)
        with mock.patch.object(sg.subprocess, "run", return_value=done):
            return sg._execute(["git"], ".")[1]

    def test_the_tail_is_what_decoding_the_whole_output_gives_wherever_the_bytes_are_cut(self):
        mixed, four = "é漢\U0001f600".encode("utf-8"), "\U0001f600".encode("utf-8")
        for shift in range(9):
            end = b"z" * shift
            for out, err in ((mixed * 1000 + end, b""), (four * 1000 + end, b""), (mixed * 1000, b"fatal: no" + end),
                             (b"out", mixed * 700 + end)):
                with self.subTest(shift=shift, out=len(out), err=len(err)):
                    whole = (out + err).decode("utf-8", "replace")[-sg.TAIL:]
                    self.assertEqual(self.execute(out, err), sg.steward_export.scrub_text(whole).strip())

    def test_a_large_output_is_not_copied_whole_to_take_its_tail(self):
        out = b"x" * (8 << 20)
        tracemalloc.start()
        try:
            self.execute(out, b"warning\n")
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 1 << 20)


class Hooks(Repo):
    def hook(self):
        marker = self.repo / "hook_ran"
        script = self.repo / ".git" / "hooks" / "post-checkout"
        script.write_text(f"#!/bin/sh\necho x > '{marker.as_posix()}'\n")
        script.chmod(0o755)
        return marker

    def test_a_git_hook_does_not_run_through_the_route_and_does_when_the_environment_is_not_used(self):
        marker = self.hook()
        self.run_op("worktree_add", {"name": "n1", "branch": "nb", "base_ref": "main"}, {"base_ref": "main", "base_head": self.base, "path_absent": True})
        self.assertFalse(marker.exists(), "the route ran a git hook")
        git(self.repo, "worktree", "add", "-q", "-b", "control", str(self.repo / "_scratch" / "wt" / "ctl"), "main")
        self.assertTrue(marker.exists(), "control: the hook can run, so the test can see one")


if __name__ == "__main__":
    unittest.main()
