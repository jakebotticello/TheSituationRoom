"""Pins for P29-5 / orch#417 (drafted by engi3, frozen by engi9; revw4 PLAN conditional YES 1139907, orch GO 1140033).
An expansion where a command word stands is not judged by the locator, so the raw rules never see the verb. Each spelling in each slot,
for ENG, VAL and DESK, through the real rules.Rules: never an allow, and an ask goes to @OC; the literal twin keeps its deny. The positive
controls are compared with themselves: the same verdict with the guard patched out (create=True, so it also runs on a base that has no
such function: every control is then green on base and on the build).

    python -m unittest room.tests.test_command_slot
"""
import unittest
from unittest import mock

from room import config, resolve, rules

REPO = str(config.REPO)
W = "C:/projects/sample/tsar/_scratch/wt/cc3-dbfix"
GUARD = "_expanded_command_word"
ROLES = ("ENG", "VAL", "DESK")

# The command word, spelled with an expansion; {t} is the rest of the command. The two literal twins both deny.
GIT, RM = f"-C {W} commit -m x", f"-rf {W}/x"
SPELLINGS = (("$G", "git", GIT), ('"$G"', "git", GIT), ("${G:=git}", "git", GIT), ("$(echo git)", "git", GIT),
             ("`echo git`", "git", GIT), ("$R", "rm", RM), ('"r$p"', "rm", RM), ("r$p", "rm", RM), ("$HOME/bin/git", "git", GIT))
SLOTS = (("start", "{w}"), ("semi", "echo a; {w}"), ("and", "true && {w}"), ("or", "false || {w}"), ("pipe", "echo a | {w}"),
         ("newline", "echo a\n{w}"), ("do", "for f in a; do {w}; done"), ("then", "if true; then {w}; fi"),
         ("env", "env -i {w}"), ("env assign", "env -i X=1 {w}"), ("xargs", "echo a | xargs {w}"), ("time", "time {w}"),
         ("sudo", "sudo {w}"), ("prefix assign", "X=1 {w}"), ("subshell", "( {w} )"), ("brace group", "{{ {w}; }}"),
         ("bound name", "W=C:/a; for p in m; do {w}; done"), ("sudo option value", "sudo -u u {w}"), ("nice chain", "nice -n 5 env {w}"),
         ("redirect first", ">out.txt {w}"), ("heredoc elsewhere", "cat <<'EOF'\nx\nEOF\n{w}"))
# revw4's HOLD 1139827: the hidden verb mid-word and after wrapper options, with no literal rm in the text
HOLD = ('W=C:/a; for p in m; do r$p -rf $W/x; done', 'W=C:/a; for p in m; do env -i "r$p" -rf $W/x; done',
        # revw4 1142469: the executable behind a wrapper's option, and an option that itself expands
        'W=C:/a; for p in m; do time -p r$p -rf $W/x; done', 'W=C:/a; for p in m; do env -S"r$p -rf $W/x"; done',
        'W=C:/a; for p in m; do exec -a alias r$p -rf $W/x; done')
POWERSHELL = (f"& $G -C {W} commit -m x", f'& "$G" -C {W} commit -m x', f". $G -C {W} commit -m x",
              f"& (Get-Command git) -C {W} commit -m x", f"$G = 'git'; & $G -C {W} commit -m x")
# Literals the guard must not touch: an operand expansion, a quoted or escaped literal, a literal prefix, a PowerShell assignment or method
CONTROLS = (("Bash", f"git -C {W} status --short"), ("Bash", "echo '$X'"), ("Bash", 'echo "$HOME"'), ("Bash", "grep -r '\\$x' room"),
            ("Bash", "W=C:/a; ls $W/x"), ("Bash", 'for f in a b; do cat "$f"; done'), ("Bash", "\\$X arg"), ("Bash", "'$X' arg"),
            ("Bash", "X=1 git status"), ("Bash", "echo $(git rev-parse HEAD)"), ("Bash", "git log --format=%h"),
            ("PowerShell", "$x = 1"), ("PowerShell", "$x = Get-Date; $x.ToString()"), ("PowerShell", "Write-Output '$X'"),
            ("PowerShell", "$n = git status"))


class CommandSlot(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(resolve, "_homes", return_value=[])      # as test_approval_allows: no live registry
        patcher.start()
        self.addCleanup(patcher.stop)
        self.r = rules.Rules(config.RULES, roles_of=lambda c: (c.upper(),), permissions_of=lambda c: ())
        self.assertIsNotNone(self.r.current(), self.r.error)

    def verdict(self, role, tool, command):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=role.lower())

    def refused(self, role, tool, command):
        """Not an allow; an ask goes to @OC. An explicit deny may keep its own class (revw4 1139907)."""
        v = self.verdict(role, tool, command)
        self.assertNotEqual(v["disposition"], "allow", (role, command, v))
        if v["disposition"] == "escalate":
            self.assertEqual(v["to"], "@OC", (role, command, v))

    def test_the_literal_twins_keep_their_deny(self):
        for role in ROLES:
            for command in (f"git {GIT}", f"rm {RM}"):
                if role == "DESK" and command.startswith("git"):
                    continue                                    # the Desk commits: its literal twin is an allow, so only the spelled forms are pinned
                with self.subTest(role=role, command=command):
                    self.assertEqual(self.verdict(role, "Bash", command)["disposition"], "deny")

    def test_an_expansion_in_every_command_slot_is_refused(self):
        for role in ROLES:
            for spelling, _, tail in SPELLINGS:
                for slot, template in SLOTS:
                    command = template.format(w=f"{spelling} {tail}")
                    with self.subTest(role=role, spelling=spelling, slot=slot):
                        self.refused(role, "Bash", command)

    def test_the_hold_shapes_are_refused(self):
        for role in ROLES:
            for command in HOLD:
                with self.subTest(role=role, command=command):
                    self.refused(role, "Bash", command)

    def test_the_guard_itself_names_the_hold_shapes(self):
        """A matrix row that already asks through an unbound operand cannot mask a guard miss: the guard is called directly."""
        for command in HOLD:
            with self.subTest(command=command):
                self.assertIsNotNone(resolve._expanded_command_word(command, True))

    def test_a_powershell_call_operator_on_an_expansion_is_refused(self):
        for role in ROLES:
            for command in POWERSHELL:
                with self.subTest(role=role, command=command):
                    self.refused(role, "PowerShell", command)

    def test_the_positive_controls_are_unchanged_by_the_guard(self):
        for role in ROLES:
            for tool, command in CONTROLS:
                with self.subTest(role=role, command=command):
                    built = self.verdict(role, tool, command)
                    with mock.patch.object(resolve, GUARD, return_value=None, create=True):
                        unguarded = self.verdict(role, tool, command)
                    self.assertEqual((built["disposition"], built["class"], built["to"]),
                                     (unguarded["disposition"], unguarded["class"], unguarded["to"]), command)


if __name__ == "__main__":
    unittest.main()
