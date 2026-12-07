"""orch#314/#328 (the owner 935869): the Steward's own chair in the Steward room, holding Browser, stops chrome.exe processes by the pids it names
(Get-CimInstance ... | Invoke-CimMethod -MethodName Terminate, no `$`), with no ask. Every other way to terminate a process by that route asks,
for every chair. The shipped rules.toml is what is tested. A pid-and-parent census needs no row: an unmatched call is allowed by default (oc#267).
The fence names its spellings only; a script, P/Invoke or python os.kill is outside a regex's reach.

    python -m unittest room.tests.test_steward_chrome_rule
"""
import dataclasses
import pathlib
import tempfile
from unittest import mock

from room import codex, config, roomconfig, rules
from room.tests.test_roles import Frozen

QUERY = 'Get-CimInstance Win32_Process -Filter "Name = \'chrome.exe\' AND (ProcessId = 1234)"'
STOP = QUERY + " | Invoke-CimMethod -MethodName Terminate"
OLD = QUERY + " | ForEach-Object { Stop-Process -Id $_.ProcessId }"
PWSH = r'"C:\\Users\\someone\\AppData\\Local\\Microsoft\\WindowsApps\\pwsh.exe"'


class StewardChrome(Frozen):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(pathlib.Path(self._tmp.name))
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def grant(self, *chairs):
        cfg = roomconfig.current()
        # `oc` stands for the Steward's own chair: the row says holds = "STEW", so it holds that role; any other chair holds Browser only.
        held = {c: dataclasses.replace(cfg.chairs[c], permissions=("browser",), **({"roles": ("STEW",)} if c == "oc" else {})) for c in chairs}
        roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, **held}))

    def verdict(self, command, chair="oc", room="steward", tool="PowerShell"):
        with mock.patch.object(config, "PROJECT", room):
            return self.r.evaluate(tool, {"command": command}, self.ws, self.ws, chair=chair)

    def cls(self, command, **kw):
        return self.verdict(command, **kw)["class"]

    def test_the_stop_is_allowed_for_the_steward_with_browser(self):
        self.grant("oc")
        for command in (STOP, STOP.replace("(ProcessId = 1234)", "(ProcessId = 1 OR ProcessId = 22 OR ProcessId = 333)"),
                        STOP.replace("(ProcessId = 1234)", "(ProcessId = 1" + "".join(f" OR ProcessId = {n}" for n in range(2, 11)) + ")")):
            with self.subTest(command=command):
                v = self.verdict(command)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "browser stop"), v)

    def test_a_codex_exec_of_the_stop_line_reaches_the_judge_as_the_same_powershell(self):
        """The live path (exec-f2c8a852): Codex wraps the line in `pwsh -Command "..."` with the filter quotes escaped. unwrap gives the line back."""
        self.grant("oc")
        escaped = STOP.replace('"', '\\"')
        for label, wrapped in (("doubled-backslash exe", f'{PWSH} -Command "{escaped}"'),
                               ("single-backslash exe", f'{PWSH.replace(chr(92) * 2, chr(92))} -Command "{escaped}"'),
                               ("with -NoProfile", f'{PWSH} -NoProfile -Command "{escaped}"')):
            with self.subTest(label):
                tool, inner = codex.unwrap(wrapped)
                self.assertEqual((tool, inner), ("PowerShell", STOP))
                v = self.verdict(inner, tool=tool)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "browser stop"), v)

    def test_only_the_steward_chair_in_the_steward_room_holding_browser_gets_it(self):
        self.grant("oc", "cc1")
        for chair, room, tool in (("oc", "tsar", "PowerShell"), ("cc1", "steward", "PowerShell"), ("cc1", "tsar", "PowerShell"),
                                  ("oc", "steward", "Bash")):
            with self.subTest(chair=chair, room=room, tool=tool):
                v = self.verdict(STOP, chair=chair, room=room, tool=tool)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)

    def test_the_steward_without_browser_gets_no_stop(self):
        v = self.verdict(STOP)
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)

    def test_a_stop_that_is_not_chrome_by_pid_is_not_allowed(self):
        self.grant("oc")
        eleven = " OR ".join(f"ProcessId = {n}" for n in range(1, 12))
        for label, command in (("another image", STOP.replace("chrome.exe", "python.exe")),
                               ("the image dropped", STOP.replace("Name = 'chrome.exe' AND ", "")),
                               ("a wildcard image", STOP.replace("'chrome.exe'", "'chrome%'")),
                               ("a like filter", STOP.replace("Name = 'chrome.exe' AND (ProcessId = 1234)", "Name LIKE '%'")),
                               ("Name OR a pid", STOP.replace("AND", "OR")),
                               ("eleven pids", STOP.replace("ProcessId = 1234", eleven)),
                               ("a non-digit pid", STOP.replace("1234", "$x")),
                               ("no filter at all", "Get-CimInstance Win32_Process | Invoke-CimMethod -MethodName Terminate"),
                               ("another method", STOP.replace("Terminate", "SetPriority")),
                               ("the method elsewhere", QUERY + " | Invoke-CimMethod -Arguments @{} -MethodName Terminate"),
                               ("a chained command", STOP + "; calc"),
                               ("a newline command", STOP + "\ncalc"),
                               ("a leading command", "calc; " + STOP),
                               ("a piped tail", STOP + " | iex"),
                               ("the call operator", "& " + STOP)):
            with self.subTest(label):
                v = self.verdict(command)
                self.assertNotEqual(v["class"], "browser stop", v)
                self.assertNotEqual(v["disposition"], "allow", v)

    def test_the_old_dollar_forms_and_the_other_kill_spellings_ask_every_chair(self):
        """The fence: before orch#328 these were default-allowed (Terminate spellings) or only the Steward's `$_` row (Stop-Process)."""
        self.grant("oc", "cc1")
        for label, command in (("the old $_ Stop-Process form", OLD),
                               ("a bare Stop-Process", "Stop-Process -Id 4"),
                               ("taskkill", "taskkill /PID 4 /F"),
                               ("Invoke-CimMethod on any process", 'Get-CimInstance Win32_Process -Filter "Name = \'python.exe\'" | Invoke-CimMethod -MethodName Terminate'),
                               ("Invoke-WmiMethod", 'Get-WmiObject Win32_Process -Filter "ProcessId = 4" | Invoke-WmiMethod -Name Terminate'),
                               (".Terminate()", "(Get-CimInstance Win32_Process -Filter 'ProcessId = 4').Terminate()"),
                               (".Kill()", "[Diagnostics.Process]::GetProcessById(4).Kill()"),
                               ("wmic", "wmic process where processid=4 call terminate")):
            for chair, room in (("cc1", "tsar"), ("oc", "steward")):
                with self.subTest(label, chair=chair):
                    v = self.verdict(command, chair=chair, room=room)
                    self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)

    def test_reads_that_only_look_at_processes_are_still_allowed(self):
        for command in ("Get-CimInstance Win32_Process | Select-Object ProcessId, Name", "Get-Process chrome", "git log --oneline -3"):
            with self.subTest(command=command):
                self.assertEqual(self.verdict(command, chair="cc1", room="tsar")["disposition"], "allow")

    def test_the_engineers_http_server_stop_is_unchanged(self):
        self.grant("oc")
        v = self.verdict('Get-CimInstance Win32_Process -Filter "Name = \'python.exe\' AND (ProcessId = 1234)" | ForEach-Object { Stop-Process -Id $_.ProcessId }')
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)


if __name__ == "__main__":
    import unittest
    unittest.main()
