"""orch#62: an engineer may stop a throwaway `python -m http.server` under a _scratch\\wt leaf with one fixed PowerShell command. Two
layers, kept apart: the rule (Rules.evaluate on the command text, which pins the runtime filter literally) and the filter it pins
(sample process command lines against the regex taken out of that same command).

    python -m unittest room.tests.test_server_stop_rule
"""
import re

from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"
WT = r"C:\projects\sample\tsar\_scratch\wt\demo"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)

FILTER = (r'^(?:"[A-Za-z]:[^"]*\\python\.exe"|[A-Za-z]:[^\s"]*\\python\.exe|python(?:\.exe)?) '
          r'(?:-m http\.server|(?:C:[\\/]projects[\\/]sample[\\/]tsar|C:[\\/]projects[\\/]sample[\\/]tsar[\\/]_scratch[\\/]wt[\\/][\w-][\w.-]*)[\\/]web[\\/]tests[\\/]serve\.py) '
          r'(?!8787 )\d{4,5} --bind 127\.0\.0\.1 --directory (?:"C:[\\/]projects[\\/]sample[\\/]tsar[\\/]_scratch[\\/]wt[\\/][\w-][\w.-]*"'
          r'|C:[\\/]projects[\\/]sample[\\/]tsar[\\/]_scratch[\\/]wt[\\/][\w-][\w.-]*)$')
STOP = ("Get-CimInstance Win32_Process -Filter \"%s\" | Where-Object { $_.CommandLine -match '%s' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId%s }")
BY_PID = "Name = 'python.exe' AND (ProcessId = 1234)"
CANON = STOP % (BY_PID, FILTER, "")
SWEEP = STOP % ("Name = 'python.exe'", FILTER, "")                      # the orch#62 form: every chair's server (orch#127)

SERVER = rf"-m http.server 8806 --bind 127.0.0.1 --directory {WT}"
RUNS = (rf"python {SERVER}", rf"python.exe {SERVER}", rf"C:\Python313\python.exe {SERVER}",
        rf'"C:\Program Files\Python313\python.exe" {SERVER}',
        rf"C:\projects\sample\tsar\frame\.venv\Scripts\python.exe {SERVER}",
        rf'python -m http.server 8806 --bind 127.0.0.1 --directory "{WT}"',
        r"python -m http.server 8806 --bind 127.0.0.1 --directory C:/projects/sample/tsar/_scratch/wt/demo",
        rf"python {WT}\web\tests\serve.py 8806 --bind 127.0.0.1 --directory {WT}",                            # orch#562
        rf"C:\Python313\python.exe C:/projects/sample/tsar/web/tests/serve.py 8806 --bind 127.0.0.1 --directory {WT}")
TAIL = rf"8806 --bind 127.0.0.1 --directory {WT}"
NOT_RUNS = (
    rf"python {WT}\serve.py {TAIL}",                                                                          # serve.py outside web/tests
    rf"python {WT}\web\tests\other.py {TAIL}",                                                                # another script
    rf"python {WT}\sub\web\tests\serve.py {TAIL}",
    rf"python C:\Users\x\web\tests\serve.py {TAIL}",
    rf"python web\tests\serve.py {TAIL}",                                                                     # relative: no tree named
    rf"python {WT}\web\tests\serve.py 8787 --bind 127.0.0.1 --directory {WT}",
    rf"python {WT}\web\tests\serve.py 8806 --bind 0.0.0.0 --directory {WT}",
    rf"python {WT}\web\tests\serve.py 8806 --bind 127.0.0.1 --directory {REPO}",
    r"python -m http.server 8787 --bind 127.0.0.1 --directory C:\projects\sample\tsar",                     # the daemon's port and root
    rf"python -m http.server 8787 --bind 127.0.0.1 --directory {WT}",
    r"python -u -m room",
    r"python -m room.testrun",
    rf'python -c "import http.server; -m http.server 8806 --bind 127.0.0.1 --directory {WT}"',
    rf"python -m other --tag=C:\python.exe {SERVER}",                                                         # a second python.exe inside argv
    rf"python -m other {SERVER}",
    rf"python {SERVER} --extra",                                                                              # trailing argv
    rf"python {SERVER} && whoami",
    rf"python -m http.server 8806 --bind 127.0.0.1 --directory {WT}\sub",                                     # deeper than one leaf
    rf"python -m http.server 8806 --bind 127.0.0.1 --directory {WT}\..\..",
    r"python -m http.server 8806 --bind 127.0.0.1 --directory C:\projects\sample\tsar\_scratch\wt\..",
    r"python -m http.server 8806 --bind 127.0.0.1 --directory C:\projects\sample\tsar\_scratch\wt\.",
    r"python -m http.server 8806 --bind 127.0.0.1 --directory C:\projects\sample\tsar\_scratch",
    r"python -m http.server 8806 --bind 127.0.0.1 --directory C:\projects\sample\tsar",
    r"python -m http.server 8806 --bind 0.0.0.0 --directory C:\projects\sample\tsar\_scratch\wt\demo",
    r"python -m http.server 8806 --directory C:\projects\sample\tsar\_scratch\wt\demo",
    rf'python -m http.server 8806 --bind 127.0.0.1 --directory "{WT}',                                        # unbalanced quote
    r"python -m http.server 880600 --bind 127.0.0.1 --directory C:\projects\sample\tsar\_scratch\wt\demo",
    r"notepython -m http.server 8806 --bind 127.0.0.1 --directory C:\projects\sample\tsar\_scratch\wt\demo",
    r"pythonw.exe -m http.server 8806 --bind 127.0.0.1 --directory C:\projects\sample\tsar\_scratch\wt\demo",
)


class ServerStopRule(Frozen):
    def setUp(self):
        super().setUp()
        self.held = ("ENG",)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())

    def ev(self, command, tool="PowerShell"):
        return self.policy.evaluate(tool, {"command": command}, REPO, REPO, chair="eng")

    def test_the_fixed_command_is_allowed_for_an_engineer(self):
        for command in (CANON, STOP % (BY_PID, FILTER, " -Force"),
                        STOP % ("Name = 'python.exe' AND (ProcessId = 33728 OR ProcessId = 16316 OR ProcessId = 7)", FILTER, "")):
            with self.subTest(command=command):
                got = self.ev(command)
                self.assertEqual((got["disposition"], got["class"]), ("allow", "run local"), got)

    def test_the_sweep_that_killed_other_chairs_servers_now_asks(self):
        """Red control (orch#127): the old broad form was allowed; it must now meet the process rule, not pass."""
        got = self.ev(SWEEP)
        self.assertEqual((got["disposition"], got["class"]), ("escalate", "process"), got)

    def test_the_pid_filter_admits_only_digits_in_the_fixed_shape(self):
        for where in ("Name = 'python.exe' AND (ProcessId > 0)", "Name = 'python.exe' AND (ProcessId = 1 OR 1=1)",
                      "Name = 'python.exe' AND (ProcessId = 1 OR Name = 'python.exe')", "Name = 'python.exe' AND (ProcessId = 12345678)",
                      "Name = 'python.exe' AND (ProcessId = abc)", "Name = 'python.exe' AND (ProcessId = $x)",
                      "Name = 'python.exe' AND (ProcessId = )", "Name = 'python.exe' AND ProcessId = 1234",
                      "Name = 'python.exe' OR (ProcessId = 1234)", "Name = 'python.exe' AND (ProcessId = 1) OR (ProcessId = 2)",
                      "Name = 'python.exe' AND (ProcessId = 1 AND Name = 'x')"):
            with self.subTest(where=where):
                self.assertNotEqual(self.ev(STOP % (where, FILTER, ""))["disposition"], "allow")

    def test_only_an_engineer_gets_it(self):
        for self.held in (("VAL",), ("OC",), ("REV",), ("DESK",), ()):
            with self.subTest(held=self.held):
                self.assertNotEqual(self.ev(CANON)["disposition"], "allow")
        self.held = ("ENG",)
        self.assertNotEqual(self.ev(CANON, "Bash")["disposition"], "allow")           # PowerShell only, like the Chrome stop

    def test_an_edited_filter_or_a_chained_command_falls_through(self):
        loosened = (FILTER.replace("^", "", 1), FILTER.replace("$", ""), FILTER.replace(" (?!8787 )", ""),
                    FILTER.replace("--bind 127", "--bind \\d+"), ".*" + FILTER[1:], r"^.*http\.server.*$", FILTER + "|.*",
                    FILTER.replace(r"[\w-][\w.-]*", r".*"), FILTER.replace(r"python(?:\.exe)?", r"\S*"),
                    FILTER.replace(r"serve\.py", r"\S*\.py"))
        edited = [STOP % (BY_PID, f, "") for f in loosened]
        edited += [CANON.replace("-match", "-like"), CANON.replace("python.exe'", "pythonw.exe'"),
                   CANON.replace("python.exe'", "*'"), CANON.replace("Win32_Process", "Win32_Process -ComputerName remote", 1),
                   CANON.replace("Where-Object {", "Where-Object {$_;"), CANON.replace("$_.CommandLine", "$(whoami)", 1),
                   CANON + "; whoami", CANON + " | Out-File x.txt", CANON + " > x.txt", "& " + CANON, "'" + CANON + "'",
                   CANON.replace("Stop-Process -Id $_.ProcessId", "Stop-Process -Id 1"), CANON + "\nwhoami",
                   CANON.replace(" }", "", 1), STOP % (BY_PID, FILTER, "; Stop-Process -Id 4")]
        for command in edited:
            with self.subTest(command=command):
                self.assertNotEqual(self.ev(command)["disposition"], "allow")

    def test_a_bare_stop_by_pid_still_asks(self):
        for command in ("Stop-Process -Id 1234", "taskkill /PID 1234 /F", "Stop-Process -Name python"):
            with self.subTest(command=command):
                got = self.ev(command)
                self.assertEqual((got["disposition"], got["class"]), ("escalate", "process"), got)


class ServerStopFilter(Frozen):
    """The regex the rule pins, taken out of the fixed command the rule accepts."""

    def setUp(self):
        super().setUp()
        self.filter = re.search(r"-match '(.*)' \}", CANON).group(1)

    def test_it_is_the_literal_the_rule_accepts(self):
        self.assertEqual(self.filter, FILTER)

    def test_a_genuine_server_matches(self):
        for line in RUNS:
            with self.subTest(line=line):
                self.assertTrue(re.search(self.filter, line, re.I), line)

    def test_anything_else_does_not(self):
        for line in NOT_RUNS:
            with self.subTest(line=line):
                self.assertFalse(re.search(self.filter, line, re.I), line)
