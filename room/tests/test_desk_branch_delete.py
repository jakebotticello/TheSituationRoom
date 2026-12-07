"""orch#30/P11-32: the Desk's `git -C <repo> branch -d <names>` no longer asks @OC, and nothing else about `git branch` changed.
Commands are only evaluated, never sent to a shell.

    python -m unittest room.tests.test_desk_branch_delete
"""
import unittest

from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = "C:/projects/sample/tsar"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)

ALLOW = "desk branch delete"


class DeskBranchDelete(Frozen):
    def setUp(self):
        super().setUp()
        self.held = ("DESK",)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())

    def ev(self, command, held=None, tool="Bash"):
        if held is not None:
            self.held = held
        return self.policy.evaluate(tool, {"command": command}, REPO, REPO, chair="desk")

    def test_the_safe_delete_is_allowed_for_the_desk(self):
        for tool in ("Bash", "PowerShell"):
            for command in (f"git -C {REPO} branch -d engi2-x", f"git -C {REPO} branch -d a b/c d.e",
                            f"git -C {REPO} branch -d  two-spaces", f"git.exe -C {REPO} branch -d x",
                            f"git -C {REPO.replace('/', chr(92))} branch -d x"):
                with self.subTest(tool=tool, command=command):
                    got = self.ev(command, tool=tool)
                    self.assertEqual((got["disposition"], got["class"]), ("allow", ALLOW), (command, got))

    def test_every_forced_or_uppercase_delete_still_asks_oc(self):
        for flags in ("-D", "-df", "-fd", "-Df", "-dD", "-d -f", "-f -d", "-d --force", "--force -d", "-D -f", "--force",
                      "--delete --force", "-d -D", "-d -- -D", "-f", "-F", "-vf", "-f -f"):
            for tail in ("engi2-x", "engi2-x HEAD"):
                command = f"git -C {REPO} branch {flags} {tail}"
                with self.subTest(command=command):
                    got = self.ev(command)
                    self.assertEqual((got["disposition"], got["class"]), ("escalate", "destructive"), got)

    def test_a_branch_name_ending_in_f_is_not_a_force_flag(self):
        for tail in ("topic-of", "topic-of HEAD", "-d topic-of", "-d x-f", "-d a-of b-f", "--list topic-of", "-m topic-of x"):
            command = f"git -C {REPO} branch {tail}"
            with self.subTest(command=command):
                got = self.ev(command)
                self.assertNotEqual(got["class"], "destructive", got)
                self.assertEqual(got["disposition"], "allow", got)
        self.assertEqual(self.ev(f"git -C {REPO} branch -d topic-of")["class"], ALLOW)

    def test_nothing_else_about_branch_is_lifted(self):
        for tail in ("--delete engi2-x", "-m old new", "-c old new", "-u origin/main", "--set-upstream-to=origin/main", "newbranch",
                     "-d", "-d -x", "-d --foo", "-d -", "-dr origin/x", "-r -d origin/x", "-a -d x", "-d 'x'", '-d "x y"',
                     "-d x ; echo hi", "-d x --force", "-d x -f", "-d x -D", "-d ../x", "-d /x", "-d .hidden"):
            command = f"git -C {REPO} branch {tail}"
            with self.subTest(command=command):
                self.assertNotEqual(self.ev(command)["class"], ALLOW, command)

    def test_only_the_exact_desk_form_lifts(self):
        for command in (f"git branch -d x", f"git -C C:/elsewhere branch -d x", f"git -C {REPO}/_scratch/wt/w branch -d x",
                        f"git -C {REPO}/ branch -d x", f"git -c {REPO} branch -d x", f"git -c core.x=y -C {REPO} branch -d x",
                        f"git --no-pager -C {REPO} branch -d x", f"git -C {REPO} -C {REPO} branch -d x",
                        f"x git -C {REPO} branch -d x", f"./git -C {REPO} branch -d x", f"git -C {REPO} branch -D x",
                        f"git -C {REPO} branch -d x\ngit -C {REPO} branch -D y", f"git -C {REPO} branch -d x && echo",
                        f"git -C {REPO} branch -d x | cat", f"git -C {REPO} branch -d x > out", f"git -C {REPO} branch -d $x",
                        f"git -C {REPO} branch -d `x`", f"git -C {REPO} branch -d $(x)", f"$b = git -C {REPO} branch -d x"):
            with self.subTest(command=command):
                self.assertNotEqual(self.ev(command)["class"], ALLOW, command)

    def test_every_other_chair_still_asks(self):
        for held in (("ENG",), ("OC",), ("QCA",), ("REV",), ("VAL",), ()):
            command = f"git -C {REPO} branch -d engi2-x"
            with self.subTest(held=held):
                got = self.ev(command, held=held)
                self.assertEqual((got["disposition"], got["class"]), ("escalate", "destructive"), got)


if __name__ == "__main__":
    unittest.main()
