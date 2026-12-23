"""P23-252 (and orch note 1337186): two read-only PowerShell reads the resolver cannot locate are matched whole, a hash of files in
the caller's bound worktree and a local Win32_Process read of named columns. P23-254 adds one whole command for the Desk
alone, its restart-quiescence read, P23-257 a second, its install-preflight listing, and P23-281 a third, its test-run listing. A match lifts ONLY the blanket "cannot
be located" ask: builtin refusals and rules.toml still judge, and every neighbouring shape keeps its ask or deny.

    python -m unittest room.tests.test_fixed_read_rule
"""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, rules, worktrees

SHIPPED = pathlib.Path(__file__).resolve().parents[1] / "rules.toml"
ROLES = {"eng": ("ENG",), "oc": ("OC",), "qc": ("QCA",), "desk": ("DESK",), "val": ("VAL",), "rev": ("REV",)}
EMPTY = 'profile = "present"\nhold_s = 120\n'
DENY = EMPTY + ('\n[[rule]]\nclass = "read deny"\ntool = ["PowerShell"]\ncommand = \'Get-(FileHash|CimInstance)\'\n'
                'disposition = "deny"\nwhy = "test deny"\n')
# The shapes, spelled here on their own (never built from rules.py): the pin is the text itself.
WQL = "\"Name like 'python%' and ExecutablePath like '%frame%'\""
PROCESS = f"Get-CimInstance Win32_Process -Filter {WQL} | Select-Object ProcessId,ParentProcessId,Name,CreationDate"
DESK_QUIET = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' AND (CommandLine LIKE '%-m room%' OR "
              "CommandLine LIKE '%unittest%' OR CommandLine LIKE '%pytest%')\" | "
              "Select-Object ProcessId,CreationDate,CommandLine | Format-List")
DESK_PREFLIGHT = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' AND (CommandLine LIKE '%-m room --room%' OR "
                  "CommandLine LIKE '%-m room.host%' OR CommandLine LIKE '%seam_run%' OR CommandLine LIKE '%unittest%' OR "
                  "CommandLine LIKE '%pytest%' OR CommandLine LIKE '%http.server%' OR CommandLine LIKE '%room.testrun%')\" | "
                  "Select-Object ProcessId, CommandLine | Format-List")
# P23-281: the Desk's test-run listing, the command of room:1447713/1449476/1452234 (one backslash before each dot, as sent).
DESK_TESTRUN = (r"""Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'seam_run|room\.testrun|unittest|pytest|room\.tests|"""
                r"""measure_codemap' } | Select-Object ProcessId,ParentProcessId,CreationDate,@{n='Cmd';e={"$($_.CommandLine)".Substring(0,"""
                r"""[Math]::Min(160,"$($_.CommandLine)".Length))}} | Format-List""")
# The Desk's earlier, shorter listing (room:1357100): not part of the lift.
DESK_PREFLIGHT_OLD = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' AND (CommandLine LIKE '%seam_run%' OR "
                      "CommandLine LIKE '%unittest%' OR CommandLine LIKE '%pytest%' OR CommandLine LIKE '%http.server%' OR "
                      "CommandLine LIKE '%room.testrun%')\" | Select-Object ProcessId, CommandLine | Format-List")


def hashed(files, prefix, algorithm=" -Algorithm SHA256"):
    return (f"Get-FileHash{algorithm} -LiteralPath {', '.join(files)} | ForEach-Object "
            f'{{ $_.Hash.ToLower() + " " + $_.Path.Replace("{prefix}", "") }}')


def junction(target, link):
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
        return True
    except (ImportError, OSError):
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except OSError:
            return False


class FixedReads(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))
        self.repo = self.tmp / "repo"
        self.wt, other = self.repo / "_scratch" / "wt" / "x", self.repo / "_scratch" / "wt" / "other"
        for d in (self.wt / "src", other, self.repo / "room"):
            d.mkdir(parents=True)
        self.a, self.b = self.wt / "src" / "a.ts", self.wt / "package.json"
        self.other, self.main, self.out = other / "a.ts", self.repo / "room" / "a.py", self.tmp / "outside.txt"
        self.token, self.gitfile = self.wt / "room.token", self.wt / ".git"
        for f in (self.a, self.b, self.other, self.main, self.out, self.token, self.gitfile):
            f.write_text("x\n", encoding="utf-8")
        for patch in (mock.patch.object(config, "REPO", self.repo), mock.patch.object(config, "PROJECT_DIR", self.repo)):
            patch.start()
            self.addCleanup(patch.stop)
        self.r = self.rules(EMPTY)
        self.prefix = str(self.wt) + "\\"
        self.good = hashed([self.a.as_posix(), self.b.as_posix()], self.prefix)

    def rules(self, text=None, bound=None):
        p = SHIPPED
        if text is not None:
            p = self.tmp / f"rules{abs(hash(text))}.toml"
            p.write_text(text, encoding="utf-8")
        return rules.Rules(p, roles_of=lambda c: ROLES.get(c, ()), permissions_of=lambda c: (),
                           bound_of=bound or (lambda c: [str(self.wt)] if c == "eng" else []))

    def judge(self, command, chair="eng", tool="PowerShell", r=None):
        return (r or self.r).evaluate(tool, {"command": command}, str(self.repo), str(self.repo), chair=chair)

    def assertAllowed(self, v):
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "default", "default"), v)

    def assertHeld(self, command, **kw):
        v = self.judge(command, **kw)
        self.assertIn(v["disposition"], ("escalate", "deny"), (command, v))

    # ---- the two allowed shapes -----------------------------------------------------------------------------------------
    def test_a_chair_hashes_files_in_its_own_bound_worktree(self):
        for command in (self.good, hashed([str(self.a)], self.prefix, algorithm=""), hashed([self.a.as_posix()], "")):
            for r in (self.r, self.rules()):
                with self.subTest(command=command, shipped=r.path == str(SHIPPED)):
                    self.assertAllowed(self.judge(command, r=r))

    def test_every_role_reads_the_named_process_columns(self):
        one = "Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe' AND (ProcessId = 12)\" | Select-Object Name, ProcessId"
        path = PROCESS.replace("%frame%", "%frame\\\\.venv%")
        for chair in ROLES:
            for command in (PROCESS, one, path):
                for r in (self.r, self.rules()):
                    with self.subTest(chair=chair, command=command, shipped=r.path == str(SHIPPED)):
                        self.assertAllowed(self.judge(command, chair=chair, r=r))

    def test_the_desk_alone_runs_its_one_quiescence_read(self):
        for r in (self.r, self.rules()):
            with self.subTest(shipped=r.path == str(SHIPPED)):
                self.assertAllowed(self.judge(DESK_QUIET, chair="desk", r=r))
        for chair in (*(c for c in ROLES if c != "desk"), None):
            with self.subTest(chair=chair):
                self.assertHeld(DESK_QUIET, chair=chair)
        self.assertHeld(DESK_QUIET, chair="desk", tool="Bash")
        v = self.judge(DESK_QUIET, chair="desk", r=self.rules(DENY))
        self.assertEqual((v["disposition"], v["class"]), ("deny", "read deny"), v)

    def test_any_neighbour_of_the_quiescence_read_is_held_for_the_desk(self):
        changed = [DESK_QUIET.replace(old, new, 1) for old, new in (
            ("python.exe", "pythonw.exe"), ("%-m room%", "%-m roo%"), ("%pytest%", "%%"), (" OR ", "  OR "),
            ("CommandLine LIKE", "commandline LIKE"), (" AND (", " OR ("), ("CreationDate,", "CreationDate, "),
            (",CommandLine |", ",CommandLine,Name |"), ("Format-List", "Format-Table"), ("-Filter", "-ComputerName x -Filter"))]
        changed += [DESK_QUIET + " ", " " + DESK_QUIET, DESK_QUIET[:-1], DESK_QUIET + "; Get-Date", DESK_QUIET + "\n",
                    DESK_QUIET + " | Out-File x.txt", f"pwsh -Command {DESK_QUIET}"]
        for command in changed:
            with self.subTest(command=command):
                self.assertNotEqual(command, DESK_QUIET)
                self.assertHeld(command, chair="desk")

    def test_the_desk_alone_runs_its_one_preflight_listing(self):
        for r in (self.r, self.rules()):
            with self.subTest(shipped=r.path == str(SHIPPED)):
                self.assertAllowed(self.judge(DESK_PREFLIGHT, chair="desk", r=r))
                self.assertAllowed(self.judge(DESK_QUIET, chair="desk", r=r))        # the neighbour keeps its allow
        for chair in (*(c for c in ROLES if c != "desk"), None):
            with self.subTest(chair=chair):
                self.assertHeld(DESK_PREFLIGHT, chair=chair)
        self.assertHeld(DESK_PREFLIGHT, chair="desk", tool="Bash")
        v = self.judge(DESK_PREFLIGHT, chair="desk", r=self.rules(DENY))
        self.assertEqual((v["disposition"], v["class"]), ("deny", "read deny"), v)

    def test_any_neighbour_of_the_preflight_listing_is_held_for_the_desk(self):
        changed = [DESK_PREFLIGHT.replace(old, new, 1) for old, new in (
            ("python.exe", "pythonw.exe"), ("%-m room --room%", "%-m room --roo%"), ("%room.testrun%", "%%"),
            (" OR CommandLine LIKE '%pytest%'", ""), (" OR ", "  OR "), ("CommandLine LIKE", "commandline LIKE"),
            (" AND (", " OR ("), ("ProcessId, CommandLine", "ProcessId,CommandLine"), (", CommandLine |", ", CommandLine, Name |"),
            ("Format-List", "Format-Table"), ("-Filter", "-ComputerName x -Filter"),
            ("%room.testrun%')", "%room.testrun%' OR CommandLine LIKE '%extra%')"))]
        changed += [DESK_PREFLIGHT_OLD, DESK_PREFLIGHT + " ", " " + DESK_PREFLIGHT, DESK_PREFLIGHT[:-1], DESK_PREFLIGHT + "\n",
                    DESK_PREFLIGHT + "; Stop-Process -Id 1", DESK_PREFLIGHT + " | Stop-Process", DESK_PREFLIGHT + "; Get-Date",
                    DESK_PREFLIGHT + " | Out-File x.txt", f"pwsh -Command {DESK_PREFLIGHT}"]
        for command in changed:
            with self.subTest(command=command):
                self.assertNotEqual(command, DESK_PREFLIGHT)
                self.assertHeld(command, chair="desk")

    def test_the_desk_alone_runs_its_test_run_listing(self):
        for r in (self.r, self.rules()):
            with self.subTest(shipped=r.path == str(SHIPPED)):
                self.assertAllowed(self.judge(DESK_TESTRUN, chair="desk", r=r))
                for neighbour in (DESK_QUIET, DESK_PREFLIGHT):                      # the siblings keep their allow
                    self.assertAllowed(self.judge(neighbour, chair="desk", r=r))
        for chair in (*(c for c in ROLES if c != "desk"), None):
            with self.subTest(chair=chair):
                self.assertHeld(DESK_TESTRUN, chair=chair)
        self.assertHeld(DESK_TESTRUN, chair="desk", tool="Bash")
        v = self.judge(DESK_TESTRUN, chair="desk", r=self.rules(DENY))
        self.assertEqual((v["disposition"], v["class"]), ("deny", "read deny"), v)

    def test_the_test_run_listing_without_the_match_asks(self):
        """Before-red for the claim: unmatched, the Desk's own call is unlocated and asks @OC."""
        with mock.patch.object(rules, "_fixed_read", return_value=False):
            v = self.judge(DESK_TESTRUN, chair="desk")
        self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "unjudged", "@OC"), v)

    def test_any_neighbour_of_the_test_run_listing_is_held_for_the_desk(self):
        changed = [DESK_TESTRUN.replace(old, new, 1) for old, new in (
            ("seam_run|", ""), ("|measure_codemap", ""), ("|measure_codemap", "|measure_codemap|extra"), ("room\\.tests", "room.tests"),
            ("-match", "-like"), ("Format-List", "Format-Table"), ("Min(160,", "Min(1600,"), ("ProcessId,Parent", "Parent"),
            ("CreationDate,", "CreationDate,Name,"), ("Substring(0,", "Substring(1,"), ("Win32_Process", "Win32_Service"),
            ("Win32_Process", "Win32_Process -ComputerName x"), ("Win32_Process", "Win32_Process -CimSession $s"),
            ("Where-Object {", "Where-Object  {"), ("e={\"$(", "e={Stop-Process -Id 1; \"$("),
            ("Select-Object", "Select-Object -Property"))]
        tail = ("; Stop-Process -Id 1", "; Get-Date", " | Stop-Process", " | Out-File x.txt", " | Set-Content x.txt", " | Tee-Object x.txt",
                " > x.txt", " | Invoke-CimMethod -MethodName Terminate", " | Remove-CimInstance", "\nGet-Date", " ", "\n")
        changed += [DESK_TESTRUN + t for t in tail]
        changed += [" " + DESK_TESTRUN, DESK_TESTRUN[:-1], f"pwsh -Command {DESK_TESTRUN}",
                    DESK_TESTRUN.replace("| Select-Object", "| Invoke-CimMethod -MethodName Terminate | Select-Object", 1),
                    DESK_TESTRUN.replace("| Select-Object", "| Remove-CimInstance | Select-Object", 1)]
        for command in changed:
            with self.subTest(command=command):
                self.assertNotEqual(command, DESK_TESTRUN)
                self.assertHeld(command, chair="desk")

    def test_without_the_match_both_ask(self):
        """Red control for the claim: unmatched, each is unlocated and asks @OC."""
        with mock.patch.object(rules, "_fixed_read", return_value=False):
            for command in (self.good, PROCESS):
                v = self.judge(command)
                self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "unjudged", "@OC"), v)

    # ---- the hash read's files ------------------------------------------------------------------------------------------
    def test_a_file_outside_the_callers_bound_worktree_is_held(self):
        for path in (self.other, self.main, self.out, self.wt / "missing.ts", self.wt / "src",
                     f"{self.wt}/src/../../other/a.ts"):
            with self.subTest(path=str(path)):
                self.assertHeld(hashed([self.a.as_posix(), str(path)], self.prefix))
        self.assertHeld(self.good, chair="oc")                                   # not bound to that tree

    def test_a_failed_binding_lookup_is_no_match(self):
        def broken(chair):
            raise worktrees.WorktreeError("no list")
        self.assertHeld(self.good, r=self.rules(EMPTY, bound=broken))

    def test_a_link_out_of_the_worktree_is_held(self):
        if not junction(self.repo / "room", self.wt / "link"):
            self.skipTest("no junction or symlink")
        self.assertHeld(hashed([(self.wt / "link" / "a.py").as_posix()], self.prefix))

    def test_the_secret_and_config_fences_stay_ahead(self):
        v = self.judge(hashed([self.token.as_posix()], self.prefix))
        self.assertEqual(v["disposition"], "deny", v)
        self.assertHeld(hashed([self.gitfile.as_posix()], self.prefix))   # a git entry is config even in a worktree

    def test_a_rules_toml_deny_still_judges_both(self):
        r = self.rules(DENY)
        for command in (self.good, PROCESS):
            v = self.judge(command, r=r)
            self.assertEqual((v["disposition"], v["class"]), ("deny", "read deny"), v)

    # ---- neighbouring shapes --------------------------------------------------------------------------------------------
    def test_a_changed_or_extended_hash_read_is_held(self):
        good, a = self.good, self.a.as_posix()
        changed = [
            good + " | Set-Content x.txt", good + " > x.txt", good + "; Get-Date", good + "\nGet-Date",
            good.replace("| ForEach-Object", "| Tee-Object x.txt | ForEach-Object"),
            good.replace('$_.Hash.ToLower() + " " + ', 'Copy-Item $_.Path x; '),
            good.replace('.Replace("', '.Replace("$(Get-Date)'),
            good.replace("-LiteralPath", "-Path"), good.replace("-Algorithm SHA256", "-Algorithm MD5"),
            hashed([f"{self.wt.as_posix()}/src/*.ts"], self.prefix), hashed([f'"{a}"'], self.prefix),
            hashed([a, "$env:USERPROFILE/x"], self.prefix), hashed(["//host/share/a.ts"], self.prefix),
        ]
        for command in changed:
            with self.subTest(command=command):
                self.assertNotEqual(command, good)
                self.assertHeld(command)
        self.assertHeld(good, tool="Bash")

    def test_a_filter_may_test_only_the_named_fields(self):
        """A LIKE on CommandLine reads another process's arguments through which rows come back, so no filter may name it,
        nor any field outside the list, nor close a literal anywhere but where WQL closes it."""
        for wql in ("CommandLine LIKE '%x%'", "Name like 'python%' and CommandLine like '%frame%'",
                    "Name like '%x%' or NOT(commandline like '%x%')", "Handle like '%x%'", "ANDCommandLine like '%x%'",
                    "Name = 'a\\' or CommandLine like '%x%'", "Name = 'a\\\\\\' or CommandLine like '%x%'",
                    "Name like '%x%' or CommandLine like \\'%x%'"):
            with self.subTest(wql=wql):
                self.assertHeld(PROCESS.replace(WQL, f'"{wql}"'))

    def test_a_changed_or_extended_process_read_is_held(self):
        columns = "ProcessId,ParentProcessId,Name,CreationDate"
        changed = [PROCESS.replace(columns, other) for other in (
            "ProcessId,CommandLine", "*", "Name,Process*", "-ExpandProperty CommandLine", "-ExpandProperty Name",
            "@{n='c';e={$_.CommandLine}}", "Name -First 1 -Property CommandLine")]
        changed += [
            PROCESS.replace("Win32_Process", "Win32_Service"),
            PROCESS.replace("-Filter", "-ComputerName otherbox -Filter"), PROCESS.replace("-Filter", "-CimSession $s -Filter"),
            PROCESS.replace("%frame%", "%$env:USERNAME%"), PROCESS.replace("%frame%", "%`n%"),
            PROCESS.replace("%frame%", "%”; Get-Date; “%"),
            PROCESS + " | Out-File x.txt", PROCESS + " > x.txt", PROCESS + "; Get-Date", PROCESS + "\nGet-Date",
            PROCESS.replace("| Select-Object", "| Invoke-CimMethod -MethodName Terminate | Select-Object"),
            PROCESS.split(" | ")[0],
        ]
        for command in changed:
            with self.subTest(command=command):
                self.assertNotEqual(command, PROCESS)
                self.assertHeld(command)
        self.assertHeld(PROCESS, tool="Bash")


if __name__ == "__main__":
    unittest.main()
