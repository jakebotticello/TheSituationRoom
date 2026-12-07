"""The "credential cli" deny: no chair runs the switchboard credential CLI in any spelling that writes its name. Defense in depth on
top of the CLI's own tty refusal; a spelling that never writes the name is not caught and is not pinned here.

    python -m unittest room.tests.test_credential_cli_rule
"""
from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)


DENIED = [
    "python -m room.switchboard_creds issue-machine",
    "python room/switchboard_creds.py issue-room alpha",
    "python -m room.switchboard_creds issue-room alpha --despite-blockers",       # P25-1: the override spelling is denied to chairs too
    "python -m room.switchboard_creds_cli issue-room alpha",                      # P25-1: the command moved to its own module
    "python -m room.switchboard_creds_cli issue-deliver alpha --despite-blockers",
    "python room/switchboard_creds_cli.py issue-room alpha",
    "py -m room.switchboard_creds_cli issue-room alpha",
    r'python -c "import room.switchboard_creds_cli as m;m.main()"',
    """python -c "import runpy;runpy.run_module('room.switchboard_creds_cli')\"""",
    r"python.exe C:/projects/sample/tsar/room/switchboard_creds.py issue-machine",
    r'python -c "import room.switchboard_creds as m;m.main()"',
    """python -c "import runpy;runpy.run_module('room.switchboard_creds')\"""",
    "PYTHON -M ROOM.SWITCHBOARD_CREDS issue-machine",
    "py -m room.switchboard_creds issue-machine",
    "& python -m room.switchboard_creds issue-room alpha",
    "python3 -m room.switchboard_creds issue-machine",
    "echo hi\npython -m room.switchboard_creds issue-machine",
    r"python _scratch\lf_sha.py room/switchboard_creds.py",  # named cost: a python command that names the file is denied
]
# unchanged by the rule: the focused test run still asks VAL, and a command with no python token is not this rule's
TO_VAL = [
    "SEAM_WT=C:/projects/sample/tsar/_scratch/wt/x python tools/seam_run.py room.tests.test_switchboard_creds",
    "SEAM_WT=C:/projects/sample/tsar/_scratch/wt/x python tools/seam_run.py room.tests.test_switchboard_creds 2>&1 | grep -E '^(Ran|OK|FAILED)'",
]
NOT_THIS_RULE = [
    rf"git -C {REPO} diff -- room/switchboard_creds.py",
    rf"git -C {REPO}\_scratch\wt\x log -- room/switchboard_creds.py",
    r"Get-FileHash room/switchboard_creds.py",
    "python -m room.testrun",
    "python -m unittest room.tests.test_roles",
    r"python _scratch\lf_sha.py room/occupancy.py",
]


class CredentialCli(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=chair)

    def test_every_spelling_that_writes_the_name_is_denied_to_every_chair(self):
        for chair in ("cc2", "occ", "cxc", "oc", "c1", None):
            for tool in ("Bash", "PowerShell"):
                for cmd in DENIED:
                    with self.subTest(chair=chair, tool=tool, cmd=cmd):
                        v = self.ev(chair, cmd, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("deny", "credential cli"), v)

    def test_the_focused_test_run_still_asks_VAL(self):
        for cmd in TO_VAL:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(cmd=cmd, tool=tool):
                    v = self.ev("cc2", cmd, tool)
                    self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "test run", "@VAL"), v)

    def test_a_command_without_both_tokens_is_not_this_rule(self):
        for cmd in NOT_THIS_RULE:
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.ev("cc2", cmd, "PowerShell")["class"], "credential cli")
