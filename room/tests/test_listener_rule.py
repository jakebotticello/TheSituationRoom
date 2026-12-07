"""The listener-query allow (REV room:203780, oc room:203829) had one exact row for the chair holding VAL or ENG. Under oc#267
(the owner 10-7) a Get-NetTCPConnection query is allowed by default for every chair, whatever its ports and flags; a Stop-Process
in the pipe still meets the `process` escalation.

    python -m unittest room.tests.test_listener_rule
"""
from room import config, rules
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"
TEXT = '''
[chairs.oc]
vendor = "claude"
roles = ["OC"]

[chairs.eng]
vendor = "claude"
roles = ["ENG"]

[chairs.val]
vendor = "claude"
roles = ["VAL"]

[chairs.qca]
vendor = "codex"
roles = ["QCA"]

[chairs.rev]
vendor = "codex"
roles = ["REV"]
'''
QUERIES = [
    "Get-NetTCPConnection -LocalPort 8787 -State Listen",
    "Get-NetTCPConnection -LocalPort 8787,8799 -State Listen",
    "Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue",
    "Get-NetTCPConnection -LocalPort 8787 -State Listen | Select-Object LocalPort,OwningProcess",
    "Get-NetTCPConnection -LocalPort 8788 -State Listen",                       # a port the old row refused
    "Get-NetTCPConnection -State Listen -LocalPort 8787",                       # reordered flags
    "Get-NetTCPConnection -LocalPort 8787",
    "Get-NetTCPConnection -LocalPort 8787 -State Listen | Format-List",
    "Get-Process -Id 1",
    "Get-NetUDPEndpoint -LocalPort 8787",
]
STOPS = [
    "Get-NetTCPConnection -LocalPort 8787 -State Listen | Stop-Process",
    "Get-NetTCPConnection -LocalPort 8787 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess }",
    "Get-NetTCPConnection -LocalPort 8787 -State Listen; Stop-Process -Id 4",
]


class ListenerQuery(Frozen):
    TEXT = TEXT

    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool="PowerShell"):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=chair)

    def test_every_role_runs_each_query_by_default(self):
        for chair in ("val", "eng", "oc", "qca", "rev", "nobody", None):
            for cmd in QUERIES:
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(chair=chair, cmd=cmd, tool=tool):
                        v = self.ev(chair, cmd, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_stop_process_in_the_pipe_still_meets_the_process_escalation(self):
        for chair in ("val", "eng", "oc", None):
            for cmd in STOPS:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)
