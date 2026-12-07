"""room/projectmap.py: the Project map's file tree and git views (oc#58, oc#62), over a real git repo in a temp dir, with
a second worktree, a rename, a modified, an untracked (with a space) and an ignored file. Plus the failures: a dir that
is not a repo, a spent budget and an overflowing output are each named in errors and never raise.
"""
import pathlib
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from room import projectmap


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True,
                   capture_output=True)


class Views(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.repo = self.root / "repo"
        (self.repo / "room").mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        self.write(".gitignore", "*.log\n")
        self.write("room/a.py", "a\n")
        self.write("room/old name.py", "o\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "first commit")
        self.write("room/b.py", "b\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "second commit")
        git(self.repo, "worktree", "add", "-q", "-b", "side", str(self.root / "side wt"))
        git(self.repo, "mv", "room/old name.py", "room/new name.py")
        self.write("room/a.py", "changed\n")
        self.write("new file.txt", "u\n")
        self.write("debug.log", "ignored\n")

    def write(self, rel, text):
        (self.repo / rel).write_text(text, encoding="utf-8")

    def test_tree_marks_changes_and_skips_ignored(self):
        out = projectmap.view("tree", self.repo)
        self.assertEqual(out["errors"], [])
        marks = {f["path"]: f["mark"] for f in out["files"]}
        self.assertEqual(marks["room/a.py"], "M")
        self.assertEqual(marks["room/b.py"], "")
        self.assertEqual(marks["new file.txt"], "??")
        self.assertEqual(marks["room/new name.py"], "R")        # -z: the rename's source field doesn't become a row
        self.assertNotIn("room/old name.py", marks)
        self.assertNotIn("debug.log", marks)
        self.assertEqual(out["count"], len(out["files"]))
        self.assertEqual(out["changed"], 3)

    def test_git_lists_worktrees_and_the_graph(self):
        out = projectmap.view("git", self.repo)
        self.assertEqual(out["errors"], [])
        rows = {r["path"]: r for r in out["worktrees"]}
        self.assertEqual(out["worktrees"][0]["path"], ".")      # this checkout first
        self.assertEqual(rows["."]["branch"], "main")
        side = next(r for p, r in rows.items() if p.endswith("side wt"))
        self.assertEqual(side["branch"], "side")
        self.assertFalse(side["detached"])
        self.assertEqual(side["subject"], "second commit")
        self.assertIsInstance(side["time"], int)
        self.assertEqual(len(side["head"]), 40)
        self.assertIn("first commit", out["graph"])
        self.assertIn("second commit", out["graph"])

    def test_a_non_repo_is_named_not_raised(self):
        out = projectmap.view("tree", self.root)
        self.assertEqual(out["files"], [])
        self.assertEqual(len(out["errors"]), 2)
        self.assertIn("exited", out["errors"][0])

    def test_the_budget_is_one_per_request(self):
        with mock.patch.object(projectmap, "BUDGET", 0.0):
            out = projectmap.view("git", self.repo)
        self.assertEqual(out["worktrees"], [])
        self.assertTrue(out["errors"])
        self.assertTrue(all("budget" in e for e in out["errors"]))

    def test_overflow_is_named(self):
        with mock.patch.object(projectmap, "CAP", 10):
            out = projectmap.view("tree", self.repo)
        self.assertTrue(any("over 10 bytes" in e for e in out["errors"]))

    def test_an_unknown_view_is_refused(self):
        with self.assertRaises(ValueError):
            projectmap.view("../etc", self.repo)


class Diff(unittest.TestCase):
    """view=diff (oc#148): a worktree's working tree against its HEAD, added tracked lines numbered by the new file."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.repo = root / "repo"
        (self.repo / "room").mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "room" / "b.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
        (self.repo / "room" / "gone.py").write_text("bye\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "first")
        self.wt = root / "side wt"
        git(self.repo, "worktree", "add", "-q", "--detach", str(self.wt))
        self.worktree = projectmap.view("git", self.repo)["worktrees"][-1]["path"]

    def edit(self, rel, text):
        (self.wt / rel).write_text(text, encoding="utf-8")

    def view(self):
        return projectmap.view("diff", self.repo, self.worktree)

    def test_added_lines_carry_the_new_file_number(self):
        self.edit("room/b.py", "one\ntwo\nnew A\nnew B\nthree\n")
        out = self.view()
        self.assertEqual(out["errors"], [])
        (f,) = out["files"]
        self.assertEqual(f["path"], "room/b.py")
        lines = [l for h in f["hunks"] for l in h["lines"]]
        self.assertEqual([(l["k"], l["n"], l["t"]) for l in lines if l["k"] == "+"], [("+", 3, "new A"), ("+", 4, "new B")])
        self.assertIn((" ", 2, "two"), [(l["k"], l["n"], l["t"]) for l in lines])   # context keeps its new-file number
        self.assertEqual(projectmap.added(out)[("room/b.py", 4)], "new B")
        self.assertNotIn(("room/b.py", 2), projectmap.added(out))                    # a context line is not an anchor

    def test_a_deleted_line_has_no_new_number_and_is_no_anchor(self):
        self.edit("room/b.py", "one\nthree\n")
        out = self.view()
        removed = [l for f in out["files"] for h in f["hunks"] for l in h["lines"] if l["k"] == "-"]
        self.assertEqual([(l["n"], l["t"]) for l in removed], [(None, "two")])
        self.assertEqual(projectmap.added(out), {})

    def test_untracked_files_are_counted_not_rendered(self):
        self.edit("fresh.txt", "u\n")
        self.edit("fresh2.txt", "u\n")
        out = self.view()
        self.assertEqual(out["files"], [])
        self.assertEqual(out["untracked_omitted"], 2)

    def test_a_staged_new_file_is_all_added_lines(self):
        self.edit("room/new.py", "x\ny\n")
        git(self.wt, "add", "room/new.py")
        out = self.view()
        self.assertEqual({k: v for k, v in projectmap.added(out).items()}, {("room/new.py", 1): "x", ("room/new.py", 2): "y"})

    def test_a_deleted_file_is_listed_with_its_own_path(self):
        (self.wt / "room" / "gone.py").unlink()
        self.assertEqual([f["path"] for f in self.view()["files"]], ["room/gone.py"])

    def test_a_quoted_or_spaced_path_anchors_under_its_real_name(self):
        for name in ("café ü.txt", "a b.txt"):                       # git C-quotes the first, tab-suffixes the second
            (self.wt / name).write_text("x\n", encoding="utf-8")
            git(self.wt, "add", name)
        out = self.view()
        self.assertEqual(sorted(f["path"] for f in out["files"]), ["a b.txt", "café ü.txt"])
        self.assertEqual(projectmap.added(out)[("café ü.txt", 1)], "x")
        (self.wt / "zé.bin").write_bytes(b"\x00\x01")
        git(self.wt, "add", "zé.bin")
        self.assertIn("zé.bin", [f["path"] for f in self.view()["files"] if f["binary"]])

    def test_gitpath_decodes_every_escape_git_writes(self):
        self.assertEqual(projectmap._gitpath('"b/caf\\303\\251"'), "café")
        self.assertEqual(projectmap._gitpath('"a/q\\"t\\\\b\\tn"'), 'q"t\\b\tn')
        self.assertEqual(projectmap._gitpath("b/a b.txt\t"), "a b.txt")

    def test_the_snapshot_moves_with_the_diff_and_only_then(self):
        self.edit("room/b.py", "one\ntwo\nthree\nfour\n")
        first = self.view()["snapshot"]
        self.assertEqual(self.view()["snapshot"], first)
        self.edit("room/b.py", "one\ntwo\nthree\nfive\n")
        self.assertNotEqual(self.view()["snapshot"], first)

    def test_a_binary_file_is_listed_without_lines(self):
        (self.wt / "x.bin").write_bytes(b"\x00\x01\x02")
        git(self.wt, "add", "x.bin")
        (f,) = self.view()["files"]
        self.assertEqual((f["path"], f["binary"], f["hunks"]), ("x.bin", True, []))

    def test_a_long_diff_is_cut_and_says_so(self):
        self.edit("room/b.py", "".join(f"l{i}\n" for i in range(50)))
        with mock.patch.object(projectmap, "MAX_LINES", 10):
            out = self.view()
        self.assertTrue(out["truncated"])
        self.assertLessEqual(sum(len(h["lines"]) for f in out["files"] for h in f["hunks"]), 10)
        self.assertNotIn(("room/b.py", 50), projectmap.added(out))

    def test_a_path_that_is_not_a_worktree_is_refused(self):
        for bad in ("nowhere", "../repo", "", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                projectmap.view("diff", self.repo, bad)

    def test_the_main_checkout_can_be_read_too(self):
        (self.repo / "room" / "b.py").write_text("changed\n", encoding="utf-8")
        self.assertEqual([f["path"] for f in projectmap.view("diff", self.repo, ".")["files"]], ["room/b.py"])


class SingleFlight(unittest.TestCase):
    """oc#91/oc#156: a read of the same (view, repo, worktree) asked while one runs shares it."""

    def run_callers(self, n, reads, **kw):
        started, release = threading.Event(), threading.Event()

        def slow(name, repo, worktree):
            started.set()
            release.wait(5)
            return reads(name, repo, worktree)
        results = [None] * n

        def call(i):
            try:
                results[i] = projectmap.view(kw.get("name", "tree"), kw.get("repo", "r"), kw.get("worktree"))
            except Exception as e:
                results[i] = e
        with mock.patch.object(projectmap, "_read", side_effect=slow) as read:
            threads = [threading.Thread(target=call, args=(0,))]
            threads[0].start()
            self.assertTrue(started.wait(5))
            threads += [threading.Thread(target=call, args=(i,)) for i in range(1, n)]
            for t in threads[1:]:
                t.start()
            time.sleep(0.2)                                         # the waiters are in by now; the leader is held
            release.set()
            for t in threads:
                t.join(5)
        return read, results

    def test_concurrent_reads_make_one_git_read_and_each_gets_its_own_dict(self):
        read, results = self.run_callers(3, lambda *a: {"files": [], "count": 0})
        self.assertEqual(read.call_count, 1)
        self.assertEqual(results, [{"files": [], "count": 0}] * 3)
        results[0]["chair"] = "x"                                  # the server adds a key to the diff view's answer
        self.assertNotIn("chair", results[1])
        self.assertEqual(projectmap._flights, {})

    def test_a_failed_read_fails_every_waiter_and_the_next_read_runs_again(self):
        def boom(*a):
            raise ValueError("not a worktree")
        read, results = self.run_callers(3, boom)
        self.assertEqual(read.call_count, 1)
        self.assertTrue(all(isinstance(r, ValueError) for r in results))
        with mock.patch.object(projectmap, "_read", return_value={"files": []}) as again:
            self.assertEqual(projectmap.view("tree", "r"), {"files": []})
        again.assert_called_once()

    def test_other_views_repos_and_worktrees_do_not_share(self):
        with mock.patch.object(projectmap, "_read", return_value={}) as read:
            projectmap.view("tree", "r")
            projectmap.view("git", "r")
            projectmap.view("tree", "s")
            projectmap.view("diff", "r", ".")
        self.assertEqual(read.call_count, 4)


if __name__ == "__main__":
    unittest.main()
