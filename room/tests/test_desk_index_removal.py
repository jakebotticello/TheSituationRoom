"""P23-258: the Desk's `git -C <_scratch worktree> rm --cached --pathspec-from-file=<file under _scratch>` is allowed, and nothing
else about `git rm` or a shell delete changed. Commands are only evaluated, never sent to a shell.

    python -m unittest room.tests.test_desk_index_removal
"""
import unittest

from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = "C:/projects/sample/tsar"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)


WT = f"{REPO}/_scratch/wt/engi3-p23-258"
LIST = f"{REPO}/_scratch/engi3/rm_list.txt"
ALLOW = "desk index removal"
FORM = f"git -C {WT} rm --cached --pathspec-from-file={LIST}"


class DeskIndexRemoval(Frozen):
    def setUp(self):
        super().setUp()
        self.held = ("DESK",)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())

    def ev(self, command, held=None, tool="Bash"):
        if held is not None:
            self.held = held
        return self.policy.evaluate(tool, {"command": command}, REPO, REPO, chair="desk")

    def test_the_exact_form_is_allowed_for_the_desk(self):
        for tool in ("Bash", "PowerShell"):
            for command in (FORM, FORM.replace("git ", "git.exe ", 1), FORM.replace("/", chr(92), 6),
                            f"git -C {WT} rm --cached --pathspec-from-file={REPO}/_scratch/a.txt"):
                with self.subTest(tool=tool, command=command):
                    got = self.ev(command, tool=tool)
                    self.assertEqual((got["disposition"], got["class"]), ("allow", ALLOW), (command, got))

    def test_the_non_config_red_controls_are_denied(self):
        for tool in ("Bash", "PowerShell"):
            for command in (
                    f"git -C {WT} rm --pathspec-from-file={LIST}",                       # no --cached: it would delete the files
                    f"git -C {WT} rm -f --cached --pathspec-from-file={LIST}", f"git -C {WT} rm --force --cached --pathspec-from-file={LIST}",
                    f"git -C {REPO} rm --cached --pathspec-from-file={LIST}",           # the main checkout
                    f"git -C C:/elsewhere rm --cached --pathspec-from-file={LIST}",
                    f"git -C {REPO}/_scratch/wt rm --cached --pathspec-from-file={LIST}",
                    f"git -C {REPO}/_scratch/wt/../.. rm --cached --pathspec-from-file={LIST}",
                    f"git -C {REPO}/_scratch/wt/a/b rm --cached --pathspec-from-file={LIST}",
                    f"git -C {WT} rm --cached --pathspec-from-file=C:/elsewhere/l.txt",
                    f"git -C {WT} rm --cached --pathspec-from-file={REPO}/_scratch/../room/l.txt",
                ):
                with self.subTest(tool=tool, command=command):
                    got = self.ev(command, tool=tool)
                    self.assertEqual((got["disposition"], got["class"]), ("deny", "delete"), got)

    def test_any_other_shape_is_not_the_allow(self):
        for command in (
                f"git -C {WT} rm -r --cached --pathspec-from-file={LIST}", f"git -C {WT} rm --cached -r --pathspec-from-file={LIST}",
                f"git -C {WT} rm --cached --pathspec-from-file={LIST} -- room/x.py", f"git -C {WT} rm --cached -- room/x.py",
                f"git -C {WT} rm --cached room/x.py", f"git -C {WT} rm --cached --pathspec-from-file={LIST} room/x.py",
                f"git -C {WT} rm --cached --pathspec-from-file={LIST} --pathspec-from-file={LIST}",
                f"git -C {WT} rm --cached --pathspec-from-file={LIST}; calc", f"git -C {WT} rm --cached --pathspec-from-file={LIST} && calc",
                f"git -C {WT} rm --cached --pathspec-from-file={LIST} | cat", f"git -C {WT} rm --cached --pathspec-from-file={LIST} > o",
                f"git -C {WT} rm --cached --pathspec-from-file=$x", f"git -C {WT} rm --cached --pathspec-from-file={LIST}\ncalc",
                f"git -C {WT} rm --cached --pathspec-from-file={REPO}/room/rules.toml",   # a list outside _scratch
                f"git -C {WT} rm --cached --pathspec-from-file={REPO}/_scratch/",
                f"git -c core.x=y -C {WT} rm --cached --pathspec-from-file={LIST}", f"git --no-pager -C {WT} rm --cached --pathspec-from-file={LIST}",
                f"git -C {WT} -C {WT} rm --cached --pathspec-from-file={LIST}", f"x git -C {WT} rm --cached --pathspec-from-file={LIST}",
                f"git -C {WT} rm --cached --pathspec-from-file={LIST} --pathspec-file-nul"):
            with self.subTest(command=command):
                self.assertNotEqual(self.ev(command)["class"], ALLOW, command)

    def test_every_other_chair_is_still_denied(self):
        for held in (("ENG",), ("OC",), ("QCA",), ("REV",), ("VAL",), ()):
            with self.subTest(held=held):
                got = self.ev(FORM, held=held)
                self.assertEqual((got["disposition"], got["class"]), ("deny", "delete"), got)

    def test_an_ordinary_delete_is_still_denied_for_the_desk(self):
        for command in ("rm room/x.py", "git rm room/x.py", f"git -C {WT} rm room/x.py", f"git -C {WT} rm --cached -- room/x.py",
                        f"git -C {WT} rm -r --cached --pathspec-from-file={LIST}"):
            with self.subTest(command=command):
                got = self.ev(command)
                self.assertEqual((got["disposition"], got["class"]), ("deny", "delete"), got)


if __name__ == "__main__":
    unittest.main()
