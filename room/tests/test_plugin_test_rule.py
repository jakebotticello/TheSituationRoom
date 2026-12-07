"""`claude plugin test <path>` asks @VAL like every other test run (oc, room:166090: five of them reached @OC in ten
minutes). The row is the exact command and one path under _scratch\\wt\\<worktree>. Every red control below is something it
must NOT route as a test run: another plugin verb, a path outside a worktree, a traversal, a flag, a second path, chaining.

    python -m unittest room.tests.test_plugin_test_rule
"""
import unittest

from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = "C:/projects/sample/tsar"
WT = f"{REPO}/_scratch/wt/l2-plugintest-rule"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)

MOD = f"{REPO}/_scratch/wt/l2-mods/room/mods/room-receipts"      # the form eng_cc2 runs

YES = [
    f"claude plugin test {MOD}",
    f"claude plugin test {MOD.replace('/', chr(92))}",
    f"claude plugin test '{MOD}'",
    f'claude plugin test "{MOD}"',
    f"claude plugin test {REPO}/_scratch/wt/l2-mods",
    f"claude.exe plugin test {MOD}",
    f"  claude plugin   test   {MOD}  ",
]
RED = [
    f"claude plugin install {MOD}",
    f"claude plugin uninstall room-receipts",
    f"claude plugin enable room-receipts",
    f"claude plugin list",
    f"claude plugin validate {MOD}",
    "claude plugin test",
    f"claude plugin test --all {MOD}",
    f"claude plugin test {MOD} --verbose",
    f"claude plugin test {MOD} {MOD}",
    f"claude plugin test {REPO}/_scratch/x",
    f"claude plugin test {REPO}/_scratch/wt",
    f"claude plugin test {REPO}/_scratch/wt/",
    f"claude plugin test {REPO}",
    f"claude plugin test {REPO}/room",
    f"claude plugin test {REPO}/_scratch/wt/../../room",
    f"claude plugin test {REPO}/_scratch/wt/x/../../../room",
    f"claude plugin test {REPO}/_scratch/wt/x/..",
    f"claude plugin test {REPO}/_scratch/wt/./x",
    "claude plugin test D:/projects/sample/tsar/_scratch/wt/x",
    "claude plugin test C:/Users/someone/.claude/plugins/x",
    "claude plugin test //server/share/_scratch/wt/x",
    "claude plugin test _scratch/wt/x",
    f"claude plugin test {MOD}; Remove-Item x",
    f"claude plugin test {MOD} && calc",
    f"claude plugin test {MOD} | Out-Null",
    f"claude plugin test {MOD} > out.txt",
    f"claude plugin test $(calc)",
    f"claude plugin test {MOD}`n calc",
    f"claude -p hi",
    f"claude --plugin-dir {MOD}",
    f"claudex plugin test {MOD}",
    f"npx claude plugin test {MOD}",
]


class PluginTestRow(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool="PowerShell"):
        return self.r.evaluate(tool, {"command": command}, WT, REPO, chair=chair)

    def test_the_exact_command_asks_val_for_any_chair_on_either_shell(self):
        for chair in ("cc2", "occ", "cxc", "c1", "x1"):
            for tool in ("Bash", "PowerShell"):
                for cmd in YES:
                    with self.subTest(chair=chair, tool=tool, cmd=cmd):
                        v = self.ev(chair, cmd, tool)
                        self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "test run", "@VAL"), v)

    def test_every_red_control_stays_off_the_val_route(self):
        """oc#267: off the grammar a call is the default allow; it is never the @VAL test-run route."""
        for cmd in RED:
            with self.subTest(cmd=cmd):
                v = self.ev("cc2", cmd)
                self.assertTrue(v["disposition"] != "allow" or v["class"] == "default", v)
                self.assertFalse(v["class"] == "test run" and v.get("to") == "@VAL", v)

    def test_a_chained_delete_still_denies_and_another_verb_is_the_default(self):
        self.assertEqual(self.ev("cc2", f"claude plugin test {MOD}; Remove-Item x")["disposition"], "deny")
        v = self.ev("cc2", "claude plugin list")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)


if __name__ == "__main__":
    unittest.main()
