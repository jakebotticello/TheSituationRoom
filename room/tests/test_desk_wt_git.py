"""orch#14/P21-38: the Desk's own worktree git (stash push -u -m, stash apply <sha>, checkout -- <path>) no longer asks @OC,
and nothing else about git changed. The fixture is a temporary project with one registered worktree and one planted folder;
commands are only evaluated, never sent to a shell.

P37-40: since G105/P20-7 the Desk's stash push and stash apply <sha> in a registered worktree are decided first by
rules._desk_repo_git (class "desk repo git"); only `checkout --` still reaches _desk_worktree_git ("desk worktree git").
Both classes allow, so the verdict is unchanged; the tests below pin the class that decides each form.

    python -m unittest room.tests.test_desk_wt_git
"""
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import config, rules
from room.tests.test_roles import Frozen

HEX = "47a6c3029ad3ed822d99520b28f92edd0217724d"


class DeskWorktreeGit(Frozen):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proj = pathlib.Path(os.path.realpath(tmp.name)) / "proj"
        admin = self.proj / ".git" / "worktrees" / "wt1"
        self.wt = self.proj / "_scratch" / "wt" / "wt1"
        self.plain = self.proj / "_scratch" / "wt" / "plain"
        for d in (admin, self.wt / "room", self.plain):
            d.mkdir(parents=True)
        (self.wt / ".git").write_text(f"gitdir: {admin.as_posix()}\n", encoding="utf-8")
        (admin / "gitdir").write_text(f"{(self.wt / '.git').as_posix()}\n", encoding="utf-8")
        patch = mock.patch.object(config, "PROJECT_DIR", self.proj)
        patch.start()
        self.addCleanup(patch.stop)
        self.held = ("DESK",)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())

    def ev(self, command, held=None, tool="Bash"):
        if held is not None:
            self.held = held
        return self.policy.evaluate(tool, {"command": command}, self.proj.as_posix(), self.proj.as_posix(), chair="desk")

    def allowed(self, command, cls=None, **kw):
        """`cls`: the class that decides the call: stash forms are "desk repo git", checkout is "desk worktree git"."""
        got = self.ev(command, **kw)
        want = cls or ("desk worktree git" if " checkout " in command else "desk repo git")
        self.assertEqual((got["disposition"], got["class"]), ("allow", want), (command, got))

    def asks(self, command, **kw):
        got = self.ev(command, **kw)
        self.assertNotEqual(got["class"], "desk worktree git", (command, got))
        self.assertNotEqual(got["disposition"], "allow", (command, got))
        return got

    def test_the_three_exact_forms_are_allowed_for_the_desk(self):
        wt = self.wt.as_posix()
        for tool in ("Bash", "PowerShell"):
            for command in (f"git -C {wt} stash push -u -m desk-rebase-engi2-440315",
                            f"git -C {wt} stash apply {HEX}",
                            f"git -C {wt} checkout -- room/x.py",
                            f"git -C {wt} checkout -- .gitignore"):
                with self.subTest(command=command, tool=tool):
                    self.allowed(command, tool=tool)

    def test_every_other_chair_still_asks(self):
        wt = self.wt.as_posix()
        for held in (("ENG",), ("OC",), ("QCA",), ()):
            for command in (f"git -C {wt} stash push -u -m tag", f"git -C {wt} stash apply {HEX}",
                            f"git -C {wt} checkout -- room/x.py"):
                with self.subTest(held=held, command=command):
                    self.assertEqual(self.asks(command, held=held)["disposition"], "escalate")

    def test_the_wrong_directory_still_asks(self):
        for where in (self.proj.as_posix(), (self.proj / "_scratch" / "wt").as_posix(), self.plain.as_posix(),
                      (self.wt / "room").as_posix(), self.wt.as_posix() + "/../plain",
                      self.wt.as_posix() + "/..", "C:/elsewhere/not/a/worktree", "_scratch/wt/wt1", "."):
            for tail in ("stash push -u -m tag", f"stash apply {HEX}", "checkout -- room/x.py"):
                with self.subTest(where=where, tail=tail):
                    self.assertEqual(self.asks(f"git -C {where} {tail}", held=("DESK",))["disposition"], "escalate")

    def test_a_link_out_of_the_worktree_still_asks(self):
        outside = self.proj / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("x", encoding="utf-8")
        if not self.link(self.wt / "room" / "link", outside):
            self.skipTest("neither a symlink nor a junction could be made on this box")
        self.asks(f"git -C {self.wt.as_posix()} checkout -- room/link/secret.txt", held=("DESK",))
        linked = self.proj / "_scratch" / "wt" / "linked"
        self.assertTrue(self.link(linked, self.wt))
        self.asks(f"git -C {linked.as_posix()} stash push -u -m tag", held=("DESK",))

    @staticmethod
    def link(path, target):
        """A symlink where the box allows one, else a junction (no privilege needed). True when the link exists."""
        try:
            os.symlink(target, path, target_is_directory=True)
        except (OSError, NotImplementedError):
            subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(target)], capture_output=True, check=False)
        return os.path.lexists(path)

    def test_a_pathspec_that_is_not_one_plain_inner_path_still_asks(self):
        wt = self.wt.as_posix()
        for spec in (".", "..", "../x", "room/../../x", "*", "room/*.py", "room/x.py room/y.py", "-f", "--force",
                     ":(top)x", ":!x", ".git/config", ".GIT/config", "room//x.py", "/room/x.py", "C:/x.py",
                     "room\\x.py", "'room/x.py'", "room/x.py;", "~/x.py"):
            with self.subTest(spec=spec):
                self.assertEqual(self.asks(f"git -C {wt} checkout -- {spec}", held=("DESK",))["disposition"], "escalate")
        # Not forms of the allow. Some already pass by default today (the `destructive` row doesn't name them): unchanged.
        for command in (f"git -C {wt} checkout room/x.py", f"git -C {wt} checkout -- ",
                        f"git -C {wt} checkout -f -- room/x.py", f"git -C {wt} checkout --detach {HEX}"):
            with self.subTest(command=command):
                self.assertNotEqual(self.ev(command, held=("DESK",))["class"], "desk worktree git")

    def test_other_stash_forms_still_ask(self):
        wt = self.wt.as_posix()
        for tail in ("stash", "stash push -u -m 'quoted'", 'stash push -u -m "quoted"',
                     "stash push -u -m -x", "stash pop", "stash drop", "stash clear", "stash apply", "stash apply stash@{0}",
                     "stash apply HEAD", "stash apply " + HEX[:39], "stash apply " + HEX.upper(), f"stash apply {HEX} extra",
                     f"stash pop {HEX}", "stash branch x"):
            with self.subTest(tail=tail):
                self.assertEqual(self.asks(f"git -C {wt} {tail}", held=("DESK",))["disposition"], "escalate")

    def test_the_wider_stash_push_forms_are_the_repo_git_rules(self):
        """P37-40: _desk_repo_git (P20-7, the owner 947892) allows any plain `stash push` in a registered worktree, not only the tagged
        form; these were asks before G105. Pop, drop, clear, a bare stash and apply of a non-sha stay asks (the test above)."""
        wt = self.wt.as_posix()
        for tail in ("stash push", "stash push -m tag", "stash push -u", "stash push -u -m", "stash push -u -m two words",
                     "stash push -u -m x -- room/x.py"):
            with self.subTest(tail=tail):
                self.allowed(f"git -C {wt} {tail}", cls="desk repo git")

    def test_the_stash_allow_stays_inside_a_registered_worktree(self):
        """The same wider push is not lifted at the project root (the stash list is repo-wide), for another chair or for the
        wrong directory."""
        root, wt = self.proj.as_posix(), self.wt.as_posix()
        self.assertEqual(self.asks(f"git -C {root} stash push -u -m tag", held=("DESK",))["disposition"], "escalate")
        self.assertEqual(self.asks(f"git -C {self.plain.as_posix()} stash push", held=("DESK",))["disposition"], "escalate")
        for held in (("ENG",), ("OC",), ()):
            with self.subTest(held=held):
                self.assertEqual(self.asks(f"git -C {wt} stash push", held=held)["disposition"], "escalate")

    def test_a_chain_pipe_redirect_or_expansion_still_asks(self):
        wt = self.wt.as_posix()
        good = f"git -C {wt} stash push -u -m tag"
        for command in (good + " 2>&1", good + " | head -1", good + "; git -C " + wt + " stash list", good + " && echo x",
                        good + " > out.txt", good + "\ngit status", "echo x; " + good, "$x = " + good, f"git -C {wt} stash apply $env:X",
                        f"git -C {wt} stash push -u -m $(whoami)", f"git -C {wt} stash push -u -m `x`",
                        f'git -C {wt} stash push -u -m tag 2>&1 | grep -v ^warning; git -C {wt} stash list --format="%H %gs" | head -1',
                        f"git -C {wt} -C {wt} stash push -u -m tag", f"git --no-pager -C {wt} stash push -u -m tag",
                        f"git -c core.x=y -C {wt} stash push -u -m tag", f"git stash push -u -m tag"):
            with self.subTest(command=command):
                self.assertNotEqual(self.ev(command, held=("DESK",))["class"], "desk worktree git")

    def test_the_verb_is_exactly_git_or_git_exe(self):
        wt = self.wt.as_posix()
        for verb in ("git", "git.exe", "GIT.EXE"):
            with self.subTest(verb=verb):
                self.allowed(f"{verb} -C {wt} stash push -u -m tag")
        for verb in ("./git", "C:/x/git.exe", f"{wt}/git.exe", "xgit", "../git"):
            for tail in ("stash push -u -m tag", f"stash apply {HEX}", "checkout -- room/x.py"):
                with self.subTest(verb=verb, tail=tail):
                    self.assertEqual(self.asks(f"{verb} -C {wt} {tail}", held=("DESK",))["disposition"], "escalate")
        # A quoted or suffixed name is not lifted either; the `destructive` row doesn't name it, so today's default stands.
        for verb in ('"C:/x/git.exe"', "'./git'", '"./git"', "git.exe.bat"):
            for tail in ("stash push -u -m tag", f"stash apply {HEX}", "checkout -- room/x.py"):
                with self.subTest(verb=verb, tail=tail):
                    self.assertNotEqual(self.ev(f"{verb} -C {wt} {tail}", held=("DESK",))["class"], "desk worktree git")

    def test_the_reason_calls_it_a_registered_worktree_not_its_own(self):
        wt = self.wt.as_posix()
        for command in (f"git -C {wt} stash push -u -m tag", f"git -C {wt} stash apply {HEX}", f"git -C {wt} checkout -- room/x.py"):
            with self.subTest(command=command):
                why = self.ev(command)["why"]
                self.assertIn("registered project worktree", why)
                self.assertNotIn("own worktree", why)

    def test_the_other_destructive_git_stays_put(self):
        wt = self.wt.as_posix()
        for command, want in ((f"git -C {wt} reset --hard HEAD", "deny"), (f"git -C {wt} clean -fd", "deny"),
                              (f"git -C {wt} branch -D other", "escalate"), (f"git -C {wt} push --force origin HEAD", "deny"),      # the plain push deny (rules.toml git push) precedes `destructive`
                              (f"git -C {wt} push origin HEAD", "deny"), ("git branch -D x", "escalate"),
                              ("git stash", "escalate"), ("git checkout -- room/x.py", "escalate")):
            with self.subTest(command=command):
                got = self.ev(command, held=("DESK",))
                self.assertEqual(got["disposition"], want, got)
                self.assertNotEqual(got["class"], "desk worktree git")

    def test_rebase_and_worktree_remove_keep_their_policy(self):
        wt = self.wt.as_posix()
        for command in (f"git -C {wt} rebase main", f"git -C {wt} rebase --continue",
                        f"git -C {self.proj.as_posix()} worktree remove {wt}"):
            with self.subTest(command=command):
                self.assertNotEqual(self.ev(command, held=("DESK",))["class"], "desk worktree git")


if __name__ == "__main__":
    unittest.main()
