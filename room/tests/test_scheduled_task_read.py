"""P23-266: a read-only Get-ScheduledTask listing passes without an OC ask.

Three hand approvals (rooms 1418008, 1418041, 1418087) were the same read: Get-ScheduledTask, an optional Where-Object on one or two
tests, then Select-Object with plain columns and the three calculated User, Run and Exec columns. The calculated columns carry a
`$_` the resolver cannot locate, so the whole call asked. Only that whole read is lifted (rules.SCHEDULED_TASK_READ, through
_fixed_read); every other shape, a verb that changes a task and anything riding in the same command keep their old verdict.

    python -m unittest room.tests.test_scheduled_task_read
"""
from unittest import mock

from room import config, rules
from room.tests.test_roles import Frozen

WS = r"C:\projects\sample\tsar\_scratch\wt\ws"
USER = "@{n='User';e={$_.Principal.UserId}}"
RUN = "@{n='Run';e={$_.Principal.RunLevel}}"
EXEC = "@{n='Exec';e={($_.Actions | Select-Object -First 1).Execute}}"
# The three asked forms, as the chair typed them (the asks' command text, de-escaped), then plain-column and shorter forms.
ASKED = [
    f"Get-ScheduledTask | Where-Object {{ $_.State -eq 'Running' }} | Select-Object TaskName,TaskPath,{USER},{RUN}",
    "Get-ScheduledTask | Where-Object { $_.Principal.RunLevel -eq 'Highest' -or $_.Principal.UserId -match 'SYSTEM' } | "
    "Where-Object { $_.TaskPath -notmatch '^\\\\Microsoft' } | " + f"Select-Object TaskName,TaskPath,State,{USER},{RUN},{EXEC}",
    f"Get-ScheduledTask | Where-Object {{ $_.TaskName -match 'preview|TSaR' }} | Select-Object TaskName,State,{USER},{RUN},{EXEC}",
]
READS = ASKED + [
    "Get-ScheduledTask | Where-Object { $_.State -eq 'Running' } | Select-Object TaskName,TaskPath,State",
    "Get-ScheduledTask -TaskName TSaRRoom | Select-Object TaskName,State",
    f"Get-ScheduledTask -TaskName TSaR* | Select-Object TaskName,State,{EXEC} | Format-List",
    "Get-ScheduledTask | Where-Object { $_.TaskName -match 'TSaR' } | Select-Object TaskName,State | Format-Table",
]
# Anything that changes a task, runs code, or reaches past the one shape. Each must NOT be allowed.
HELD = [
    "Get-ScheduledTask -TaskName TSaRRoom | Stop-ScheduledTask",
    "Get-ScheduledTask | Where-Object { $_.TaskName -match 'x' } | Unregister-ScheduledTask -Confirm:$false",
    "Get-ScheduledTask -TaskName TSaRRoom | Disable-ScheduledTask",
    f"Get-ScheduledTask | Select-Object TaskName,{USER}; Stop-ScheduledTask -TaskName TSaRRoom",
    f"Get-ScheduledTask | Select-Object TaskName,{USER} | ForEach-Object {{ Unregister-ScheduledTask -TaskName $_.TaskName }}",
    "Get-ScheduledTask | Where-Object { $_.TaskName -match 'x'; Remove-Item C:/x } | Select-Object TaskName",
    "Get-ScheduledTask | Where-Object { $_.TaskName -match $(calc) } | Select-Object TaskName",
    "Get-ScheduledTask | Where-Object { $_.TaskName -match 'a' -or (calc) } | Select-Object TaskName",
    "Get-ScheduledTask | Where-Object { $_.Actions.Execute -match 'a' } | Select-Object TaskName",
    "Get-ScheduledTask | Select-Object TaskName,@{n='X';e={ Remove-Item C:/x }}",
    "Get-ScheduledTask | Select-Object TaskName,@{n='User';e={$_.Principal.UserId}} > C:/Users/someone/out.txt",
    f"Get-ScheduledTask | Select-Object TaskName,{USER} | Out-File C:/Users/someone/out.txt",
    f"Get-ScheduledTask | Select-Object TaskName,{USER} | Set-Content C:/projects/sample/tsar/x.txt",
    f"Get-ScheduledTask | Select-Object TaskName,{USER}\nStop-ScheduledTask x",
    f"Get-ScheduledTask | Select-Object TaskName,{USER} && calc",
    f"Get-ScheduledTask | Select-Object TaskName,{USER} | Invoke-Expression",
    f"Get-ScheduledTask | Select-Object TaskName,{USER.replace('UserId', 'UserId + (calc)')}",
    "Get-ScheduledTask | Select-Object TaskName,@{n='User';e={$_.Principal.UserId}}x",
    "Get-ScheduledTask -TaskName 'x';calc | Select-Object TaskName",
    "Get-ScheduledTask | Where-Object { $_.TaskName -match 'it''s' } | Select-Object TaskName",
]


class ScheduledTaskReads(Frozen):
    def setUp(self):
        super().setUp()
        self.rule = rules.Rules(config.RULES)
        self.assertIsNotNone(self.rule.current(), self.rule.error)

    def verdict(self, command, chair="cc2"):
        return self.rule.evaluate("PowerShell", {"command": command}, WS, WS, chair=chair)

    def test_the_whole_read_passes_for_every_chair(self):
        for command in READS:
            for chair in ("cc2", "occ", "cxc", None):
                with self.subTest(command=command, chair=chair):
                    v = self.verdict(command, chair)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def baseline(self, command, chair="cc2"):
        """The verdict with every fixed read switched off: what the call got before P23-266."""
        with mock.patch.object(rules, "_fixed_read", return_value=False):
            return self.verdict(command, chair)

    def test_each_shape_beside_a_change_or_a_second_command_keeps_its_old_verdict(self):
        for command in HELD:
            for chair in ("cc2", "occ", None):
                with self.subTest(command=command, chair=chair):
                    self.assertEqual(self.verdict(command, chair), self.baseline(command, chair))

    def test_the_lift_only_removes_the_blanket_ask(self):
        """A read that already allowed stays allowed; one the resolver could not locate becomes allow/default, never a deny or another class."""
        for command in READS:
            with self.subTest(command=command):
                before = self.baseline(command)
                self.assertIn((before["disposition"], before["class"]), (("allow", "default"), ("escalate", "unjudged")), before)

    def test_a_task_stop_unregister_or_disable_in_the_chain_asks_as_a_process_change(self):
        for command in HELD[:5]:
            with self.subTest(command=command):
                v = self.verdict(command)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)

    def test_the_fixed_read_matches_the_whole_command_and_only_a_powershell_one(self):
        for command in READS:
            with self.subTest(command=command):
                self.assertTrue(rules._fixed_read("PowerShell", command, (), lambda: []))
                self.assertFalse(rules._fixed_read("Bash", command, (), lambda: []))
        for command in HELD:
            with self.subTest(command=command):
                self.assertFalse(rules._fixed_read("PowerShell", command, (), lambda: []))
