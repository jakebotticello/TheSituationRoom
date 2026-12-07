"""P41-8: a Git Push holder's path-scoped commit also runs with `-C <registered worktree of its own project>` (rules._git_push_grant).

The tree is a real temp repo with real `git worktree add`s, patched in as the project and as the chair's workspace, so the
registered-worktree check reads real `.git` files. Every red control must deny; the one real worktree must allow.

    python -m unittest room.tests.test_wt_commit_grant
"""
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import config, rules
from room.tests.test_gitdiff_wt import git, junction
from room.tests.test_roles import Frozen

COMMIT = "git -C {where} commit -m 'fixture' -- room/ordinary.py"
ALLOW, DENY = ("allow", "git commit"), ("deny", "git push")      # the target denials keep their class: "git commit" is Steward-overrulable, "git push" is not


class WorktreeCommit(Frozen):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(os.path.realpath(tmp.name))
        self.proj = self.base / "proj"
        (self.proj / "room").mkdir(parents=True)
        (self.proj / "room" / "rules.py").write_text("main rules\n")
        (self.proj / "room" / "ordinary.py").write_text("x\n")
        git(self.proj, "init", "-q")
        git(self.proj, "add", "-A")
        git(self.proj, "commit", "-q", "-m", "init")
        self.wtroot = self.proj / "_scratch" / "wt"
        self.wt = self.wtroot / "w1"
        git(self.proj, "worktree", "add", "-q", str(self.wt), "-b", "w1")
        for name in ("PROJECT_DIR", "REPO"):
            patch = mock.patch.object(config, name, self.proj)
            patch.start()
            self.addCleanup(patch.stop)
        self.held = ("DESK",)
        self.rule = rules.Rules(config.RULES, roles_of=lambda c: self.held, permissions_of=lambda c: ("git_push",))
        self.assertIsNotNone(self.rule.current(), self.rule.error)

    def verdict(self, where, workspace=None, command=COMMIT):
        text = command.format(where=str(where).replace("\\", "/"))
        got = self.rule.evaluate("Bash", {"command": text}, str(self.proj), str(workspace or self.proj), chair="desk")
        return got["disposition"], got["class"]

    def test_a_real_registered_worktree_of_the_project_is_allowed(self):
        self.assertEqual(self.verdict(self.wt), ALLOW)

    def test_the_workspace_itself_and_the_cwd_form_still_work(self):
        self.assertEqual(self.verdict(self.proj), ALLOW)
        got = self.rule.evaluate("Bash", {"command": "git commit -m 'fixture' -- room/ordinary.py"}, str(self.proj), str(self.proj), chair="desk")
        self.assertEqual((got["disposition"], got["class"]), ALLOW)
        got = self.rule.evaluate("Bash", {"command": "git commit -m 'fixture' -- room/ordinary.py"}, str(self.wt), str(self.proj), chair="desk")
        self.assertEqual((got["disposition"], got["class"]), ALLOW)          # P20-7: a registered worktree cwd commits too
        got = self.rule.evaluate("Bash", {"command": "git commit -m 'fixture' -- room/ordinary.py"}, str(self.proj / "room"), str(self.proj), chair="desk")
        self.assertEqual((got["disposition"], got["class"]), DENY)          # any other cwd stays refused

    def test_a_plain_folder_with_a_forged_git_file_is_denied(self):
        forged = self.wtroot / "forged"
        forged.mkdir()
        (forged / ".git").write_text(f"gitdir: {self.proj / '.git' / 'worktrees' / 'w1'}\n")      # w1's admin dir, which names w1's .git back
        self.assertEqual(self.verdict(forged), DENY)

    def test_a_symlinked_git_file_is_denied(self):
        linked = self.wtroot / "linked"
        linked.mkdir()
        try:
            os.symlink(self.wt / ".git", linked / ".git")
        except OSError as e:
            self.skipTest(f"no symlink privilege here: {e}")
        self.assertEqual(self.verdict(linked), DENY)

    def test_a_linked_git_file_is_refused_by_the_helper_whatever_the_box_allows(self):
        # This box has no symlink privilege (WinError 1314), so the test above skips; here same_forms reports a link on the .git path only.
        real = rules.resolve.same_forms
        with mock.patch.object(rules.resolve, "same_forms", lambda p: None if str(p).replace("\\", "/").endswith("/.git") else real(p)):
            self.assertFalse(rules._registered_worktree(str(self.wt)))
        self.assertTrue(rules._registered_worktree(str(self.wt)))

    def test_a_junction_a_nested_path_a_dotdot_and_a_target_outside_wt_are_denied(self):
        alias = self.wtroot / "alias"
        junction(alias, self.wt)
        for label, where in (("junction", alias), ("nested", self.wt / "room"), ("dotdot", f"{self.wtroot}/../wt/w1"),
                             ("outside _scratch/wt", self.proj / "room"), ("the wt root", self.wtroot)):
            with self.subTest(label):
                self.assertEqual(self.verdict(where), DENY)

    def test_a_worktree_of_another_repo_under_wt_is_denied(self):
        other = self.base / "other"
        other.mkdir()
        git(other, "init", "-q")
        (other / "f").write_text("x\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "init")
        foreign = self.wtroot / "foreign"
        git(other, "worktree", "add", "-q", str(foreign), "-b", "foreign")
        self.assertEqual(self.verdict(foreign), DENY)

    def test_a_name_outside_the_pattern_is_denied(self):
        hidden = self.wtroot / "-dash"
        git(self.proj, "worktree", "add", "-q", str(hidden), "-b", "dash")
        self.assertEqual(self.verdict(hidden), DENY)

    def test_a_workspace_that_is_not_the_project_root_is_denied(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        self.assertEqual(self.verdict(self.wt, workspace=elsewhere), DENY)

    def test_the_form_checks_still_bind_in_a_worktree(self):
        for command in ("git -C {where} commit -a -m 'fixture' -- room/ordinary.py",
                        "git -C {where} commit -m 'fixture' room/ordinary.py",
                        "git -C {where} commit -m 'fixture' -- ../outside.py",
                        "git -C {where} push origin HEAD"):
            with self.subTest(command):
                self.assertEqual(self.verdict(self.wt, command=command)[0], "deny")

    def test_f_is_refused_under_a_worktree_but_still_works_in_the_workspace(self):
        # git -C <wt> reads -F under the worktree; the file judged lives under the workspace (Fable F1), so only -m is allowed there.
        (self.proj / "_scratch" / "msg.txt").write_text("subject\n")
        command = "git -C {where} commit -F _scratch/msg.txt -- room/ordinary.py"
        self.assertEqual(self.verdict(self.wt, command=command), ("deny", "git commit"))
        self.assertEqual(self.verdict(self.proj, command=command), ALLOW)

    def test_the_desk_stash_and_checkout_caller_is_unchanged(self):
        wt = str(self.wt).replace("\\", "/")
        for text, want in ((f"git -C {wt} stash push -u -m tag", True), (f"git -C {wt} checkout -- room/ordinary.py", True),
                           (f"git -C {str(self.proj).replace(chr(92), '/')} stash push -u -m tag", False)):
            with self.subTest(text):
                got = rules._desk_worktree_git("Bash", {"command": text}, self.held)
                self.assertEqual(got is not None, want, got)


if __name__ == "__main__":
    unittest.main()
