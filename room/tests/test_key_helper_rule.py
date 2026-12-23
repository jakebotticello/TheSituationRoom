"""The "key helper" deny: no chair runs room/key_helper.py (the chair's apiKeyHelper, which prints the stored Anthropic key) in any
spelling that writes its name. A fence on top of the helper's own fixed argv, not a seal; a spelling that never writes the name is
not caught and is not pinned here.

    python -m unittest room.tests.test_key_helper_rule
"""
from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)


DENIED = [
    "python room/key_helper.py claude --chair c1 --gen 1 --session 11111111-2222-3333-4444-555555555555",
    r'"C:\Python313\python.exe" "C:\projects\sample\tsar\room\key_helper.py" claude --chair c1 --gen none --session x --red',
    "python -I room/key_helper.py claude",
    "python -m room.key_helper claude",
    "py -m room.key_helper claude",
    "python3 room/key_helper.py",
    "pythonw room/key_helper.py",
    r'python -c "import room.key_helper as m;m.main()"',
    """python -c "import runpy;runpy.run_module('room.key_helper', run_name='__main__')\"""",
    "PYTHON -M ROOM.KEY_HELPER claude",
    "& python room/key_helper.py claude",
    "echo hi\npython room/key_helper.py claude",
    r"python tools\lf_sha.py room/key_helper.py",     # named cost: a python command that names the file is denied
]
# unchanged by the rule: the focused test run still asks VAL
TO_VAL = [
    "SEAM_WT=C:/projects/sample/tsar/_scratch/wt/x python tools/seam_run.py room.tests.test_key_helper",
    "SEAM_WT=C:/projects/sample/tsar/_scratch/wt/x python tools/seam_run.py room.tests.test_key_helper 2>&1 | grep -E '^(Ran|OK|FAILED)'",
]
# the allow controls: no python token, a longer or prefixed name, or an ordinary python call
NOT_THIS_RULE = [
    rf"git -C {REPO} diff -- room/key_helper.py",
    rf"git -C {REPO}\_scratch\wt\x log -- room/key_helper.py",
    r"Get-FileHash room/key_helper.py",
    r"Get-Content room/key_helper_receipts.jsonl",
    "python -c \"print(open('room/key_helper_receipts.jsonl').read())\"",
    "python -m unittest room.tests.test_key_helper",
    "python -m unittest room.tests.test_roles",
    "python -m room.testrun",
    r"python tools\lf_sha.py room/occupancy.py",
    'python -c "print(1)"',
]


class KeyHelperRule(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=chair)

    def test_every_spelling_that_writes_the_name_is_denied_to_every_chair_in_both_shells(self):
        for chair in ("cc2", "occ", "cxc", "oc", "c1", None):
            for tool in ("Bash", "PowerShell"):
                for cmd in DENIED:
                    with self.subTest(chair=chair, tool=tool, cmd=cmd):
                        v = self.ev(chair, cmd, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("deny", "key helper"), v)

    def test_the_focused_test_run_still_asks_VAL(self):
        for cmd in TO_VAL:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(cmd=cmd, tool=tool):
                    v = self.ev("cc2", cmd, tool)
                    self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "test run", "@VAL"), v)

    def test_a_command_without_both_tokens_or_with_another_name_is_not_this_rule(self):
        for cmd in NOT_THIS_RULE:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(cmd=cmd, tool=tool):
                    self.assertNotEqual(self.ev("cc2", cmd, tool)["class"], "key helper")
