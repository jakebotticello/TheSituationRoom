"""oc#233 (OC room:218807, REV room:218797): the routine reads and checks that no longer ask @OC. Each form is exact, and
every case below was judged by the real rules.Rules over rules.toml. The refused cases are what the new rows must NOT admit:
git grep's option-bearing and out-of-tree forms, py_compile's other targets, python -c's other programs, Get-FileHash's
wildcards and `..`, and the QC rows' option set. A refusal that builtin() makes (a secret path) is "deny", never "allow".

    python -m unittest room.tests.test_approval_allows
"""
import unittest
from unittest import mock

from room import config, resolve, rules
from room.tests import rootfix

REPO = str(config.REPO)
WT = "C:/projects/sample/tsar/_scratch/wt/cc3-dbfix"


def setUpModule():
    rootfix.pin("C:/projects/sample/tsar", tree=True)        # the fixtures spell the checkout as this literal root (P49-10 @ROOT@)


RUFF = "C:/projects/sample/tsar/_scratch/qc/.venv/Scripts/ruff.exe"
QPY = "C:/projects/sample/tsar/_scratch/qc/.venv/Scripts/python.exe"
FMT = "Format-Table -AutoSize -Property Hash, @{n='File';e={Split-Path $_.Path -Leaf}}"
STATE = "http://127.0.0.1:8787/api/state"                  # the Desk's restart readout (oc#233 follow-up, room:220383)
IDENTITY = "http://127.0.0.1:8787/api/identity"           # the Desk's compact raw read (oc g213, REV room:236446)
READ = f"(Invoke-RestMethod -Method Get -Uri '{STATE}' -TimeoutSec 60)"
LEAF_FMT = '"$($_.Hash.ToLower()) $($_.Path | Split-Path -Leaf)"'      # P54-6: the hash-and-leaf-name formatter chairs write by hand
LEAF_VERB = '"$($_.Hash) $(Split-Path $_.Path -Leaf)"'                  # P54-7: the same formatter spelled verb first, as the Validator writes it
LEAF_VERB8 = '"$($_.Hash.Substring(0,8)) $(Split-Path $_.Path -Leaf)"'

ALLOW = [   # (role, tool, command)
    ("ENG", "Bash", 'git -C C:/projects/sample/tsar grep -n -A12 "def holders\\|def arc_of" -- room/roomconfig.py'),
    ("ENG", "Bash", 'git -C C:/projects/sample/tsar grep -n --no-index "^<<<<<<<\\|^>>>>>>>" -- _scratch/probes/native.py.conflict'),
    ("ENG", "Bash", f'git -C {WT} grep -nE "_catch_up|^class " -- room/tests/test_db.py'),
    ("ENG", "Bash", f'git -C {WT} grep -lE "mail_to|\\bdb\\.Log\\b" -- room/tests'),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep -n 'x' -- room/tests/test_native.py"),
    ("QCA", "Bash", "git -C C:/projects/sample/tsar grep -n 'x' -- room/tests/test_native.py"),
    ("VAL", "PowerShell", "git -C C:/projects/sample/tsar grep -n 'x' -- room/tests/test_native.py"),
    ("ENG", "Bash", 'python -c "import secrets;print(secrets.token_hex(16))"'),
    ("DESK", "PowerShell", f"{READ}.errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", f"{READ}.boot_id | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", f'( Invoke-RestMethod -Method Get -Uri "{STATE}" -TimeoutSec 1 ).boot_id|ConvertTo-Json -Compress'),
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/db.py, {WT}/room/tests/test_db.py | {FMT}"),
    ("ENG", "PowerShell", f"Get-FileHash {WT}/room/db.py, {WT}/room/tests/test_db.py | {FMT}"),     # orch#392
    ("QCA", "PowerShell", f"Get-FileHash {WT}/room/db.py | {FMT.replace('File', 'Name')}"),
    ("ENG", "Bash", "date -u +%Y-%m-%dT%H:%M:%SZ"),                                                  # orch#400 (OC 1114612, 1114758)
    ("ENG", "Bash", 'date -u "+%Y-%m-%d %H:%M:%S"'),
    ("VAL", "PowerShell", "date -u +%s"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar log --format=%h%x20%ad%x20%s"),                  # orch#400
    ("ENG", "Bash", "git -C C:/projects/sample/tsar log --pretty=format:%h%x20%s -5"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar show --format=%H%x09%an --no-patch HEAD"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar --no-pager show --stat --format=%s%n%b 87624ab"),    # orch#400 (engi14 23:48Z)
    ("ENG", "Bash", "git -C C:/projects/sample/tsar log -3 --format=%H%x20%P%x20%T%x20%ae%x20%ar%x20%ct%x20%f"),
    ("ENG", "Bash", "git --no-pager -C C:/projects/sample/tsar log -1 --format=%H%x20%ad%x20%s 385a88ae4"),             # orch#415 (room:1131642)
    ("ENG", "Bash", "git -C C:/projects/sample/tsar log --oneline -3 --format=%h%x20%s -- room/runtime.py"),            # room:1131797
    ("ENG", "Bash", f"git -C {WT} log -1 --format=%h%x20%s"),                                                            # room:1131959
    ("ENG", "Bash", "git -C C:/projects/sample/tsar log --reverse --format=--%h%x20%<(90,trunc)%s edf63c38~1..6b53c692 --stat=150 "
                    "-- codeboard/src/map room/codeboard_index.py"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar --no-pager log --no-show-signature --format=%h%x20%cd%x20%<(80,trunc)%s -3"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar log --format=%h%x09%ad%x09%<(110,trunc)%s --date=short ad67f1d1..HEAD "
                    "-- room/resolve.py room/files.py"),
    ("ENG", "PowerShell", f"Get-FileHash {WT}/room/db.py | ForEach-Object {{ $_.Hash.Substring(0,16) + ' ' + (Split-Path $_.Path -Leaf) }}"),
    ("ENG", "PowerShell", f'Get-FileHash {WT}/room/db.py, {WT}/room/tests/test_db.py | ForEach-Object {{ "$($_.Hash) $($_.Path)" }}'),   # orch#392 (engi2 1128840)
    ("VAL", "PowerShell", f'Get-FileHash {WT}/room/db.py, {WT}/room/tests/test_db.py | ForEach-Object {{ "$($_.Hash.Substring(0,16)) $($_.Path)" }}'),   # orch 1144670: VAL's readout
    ("VAL", "PowerShell", f'Get-FileHash {WT}/room/db.py, {WT}/room/tests/test_db.py | % {{ "$($_.Hash.Substring(0,16)) $($_.Path)" }}'),
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/db.py | Select-Object Hash,Path"),
    ("ENG", "PowerShell", f"Get-FileHash -Algorithm SHA256 {WT}/room/db.py, {WT}/room/tests/test_db.py | ForEach-Object {{ {LEAF_FMT} }}"),   # P54-6 (room:1483900)
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/db.py | % {{ {LEAF_FMT} }}"),
    ("ENG", "PowerShell", f"Get-FileHash -Algorithm SHA256 {WT}/room/db.py, {WT}/room/tests/test_db.py | ForEach-Object {{ {LEAF_VERB} }}"),   # P54-7 (room:1499981..1500216)
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/db.py | % {{ {LEAF_VERB} }}"),
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/db.py, {WT}/room/tests/test_db.py | ForEach-Object {{ {LEAF_VERB8} }}"),
    ("ENG", "PowerShell", f"$w = '{WT}'; python -c \"import ast,sys;[ast.parse(open(p,encoding='utf-8').read(),p) for p in sys.argv[1:]];print('ok')\" "
                          f"$w/room/db.py $w/room/tests/test_db.py; Get-FileHash -Algorithm SHA256 $w/room/db.py, $w/room/tests/test_db.py | "
                          f"ForEach-Object {{ {LEAF_FMT} }}"),         # P54-7 (room:1483913, 1485101, 1485820); a plain `git status` still asks (oc#284)
    ("VAL", "PowerShell", f"$w='{WT}'\nGet-FileHash $w/room/db.py | Select-Object Hash,Path"),
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/*.py"),         # a wildcard over a tree under C:\projects is plain tree now
    ("QCA", "Bash", f'{RUFF} check --no-fix --no-cache --isolated --select F401,ARG --config "lint.pylint.max-args=5" '
                    "C:/projects/sample/tsar/room/batches.py --statistics"),
    ("QCA", "Bash", f"{QPY} C:/projects/sample/tsar/_scratch/compaction/occ_tools/qlist.py"),
]
TO_VAL = [  # py_compile is a syntax check: VAL decides, like node --check (oc 79748)
    ("ENG", "PowerShell", f"python -m py_compile {WT}/room/db.py {WT}/room/tests/test_db.py"),
]
ASK = [     # neither allowed nor routed to VAL
    ("ENG", "Bash", 'git -C C:/projects/sample/tsar grep -n "hidden_seats\\.\\|holders(\\"OC\\"" -- room/seatreg.py'),   # \" in a pattern
    ("ENG", "Bash", f'git -C {WT} grep -nE "^import|IS NULL" room/db.py'),                # paths with no --
    ("ENG", "Bash", f"git -C {WT} grep -n 'unresolved(' -- room/tests room/*.py"),        # a glob
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep -O'calc' x -- room/a.py"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep --open-files-in-pager=calc x -- room/a.py"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep -nO x -- room/a.py"),
    ("ENG", "Bash", 'git -C C:/projects/sample/tsar grep "-Ocalc" -- room/a.py'),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep -Ocalc x"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar -c core.pager=calc grep x -- room/a.py"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep -f C:/x/patterns.txt -- room/a.py"),   # -f is not -F (case)
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep x -- room/a.py; calc"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep x -- room/a.py | calc"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep $(calc) -- room/a.py"),
    ("ENG", "Bash", 'git -C C:/projects/sample/tsar grep "$(calc)" -- room/a.py'),
    ("ENG", "PowerShell", 'git -C C:/projects/sample/tsar grep "a\\" ; calc ; echo \\"" -- room/a.py'),
    ("ENG", "Bash", "git -C C:/projects/sample grep x -- room/a.py"),                    # the parent of the repo
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep x -- ../../claude-reference/universal/OWNER-RULES.md"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep x -- room/../../claude-reference/universal/OWNER-RULES.md"),
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep --no-index x -- ../../claude-reference"),
    ("QCA", "Bash", "git -C C:/projects/sample/tsar grep -O'calc' x -- room/a.py"),
    ("ENG", "PowerShell", "python -m py_compile C:/projects/sample/tsar/room/db.py"),    # the main tree
    ("ENG", "PowerShell", f"python -m py_compile {WT}/../x.py"),
    ("ENG", "PowerShell", f"python -m py_compile {WT}/room/db.py; calc"),
    ("ENG", "PowerShell", f"python -m py_compile {WT}/room/db.pyc"),
    ("ENG", "PowerShell", f"python -m compileall {WT}/room"),
    ("ENG", "Bash", 'python -c "import os;print(os.getcwd())"'),
    ("ENG", "Bash", 'python -c "import secrets;print(secrets.token_hex(16));import os"'),
    ("ENG", "Bash", 'python -c "import secrets;print(secrets.token_hex(16))" > C:/x'),
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/db.py | Format-Table -AutoSize -Property Hash, @{{n='File';e={{calc}}}}"),
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/db.py | {FMT}; calc"),
    ("VAL", "PowerShell", f"Get-FileHash {WT}/../x.py"),
    ("VAL", "PowerShell", "Get-FileHash C:/Windows/System32/cmd.exe"),
    ("QCA", "Bash", f"{RUFF} check --fix C:/projects/sample/tsar/room/batches.py"),
    ("QCA", "Bash", f"{RUFF} check --output-file C:/x C:/projects/sample/tsar/room/batches.py"),
    ("QCA", "Bash", f"{RUFF} check --add-noqa C:/projects/sample/tsar/room/batches.py"),
    ("QCA", "Bash", f"{RUFF} check x; calc"),
]
# The readout row's red controls. The whole safety is the exact path: GET / and /web/*.html carry the owner's browser token.
READOUT_ASK = [
    ("DESK", "PowerShell", READ.replace("127.0.0.1", "localhost") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("127.0.0.1", "127.0.0.2") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("8787", "8788") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("8787/api/state", "8787/") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("8787/api/state", "8787") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("/api/state", "/web/index.html") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("/api/state", "/api/stream") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("/api/state", "/api/state?x=1") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("/api/state", "/api/state/../stream") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("-Method Get", "-Method Post") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", f"(Invoke-RestMethod -Uri '{STATE}' -TimeoutSec 60).errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("-TimeoutSec 60", "-TimeoutSec 60 -OutFile C:/x") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", READ.replace("-TimeoutSec 60", "-TimeoutSec 6000") + ".errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", f"{READ}.errors | ConvertTo-Json -Compress; calc"),
    ("DESK", "PowerShell", f"$s = {READ}; $s.errors | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", f"{READ}.roster | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", f"{READ}['errors'] | ConvertTo-Json -Compress"),
    ("DESK", "PowerShell", f"{READ}.errors | ConvertTo-Json -Compress | Out-File C:/x"),
    ("DESK", "Bash", f"{READ}.errors | ConvertTo-Json -Compress"),
    ("ENG", "PowerShell", f"{READ}.errors | ConvertTo-Json -Compress"),
    ("VAL", "PowerShell", f"{READ}.errors | ConvertTo-Json -Compress"),
]
ASK += READOUT_ASK
# The compact identity read (oc g213, REV room:236446): one standalone Invoke-WebRequest GET, DESK only.
RAW = f"Invoke-WebRequest {IDENTITY}"
RAW_ALLOW = [("DESK", "PowerShell", c) for c in (
    RAW, f"{RAW} -TimeoutSec 60", f"{RAW} -UseBasicParsing", f"{RAW} -TimeoutSec 60 -UseBasicParsing",
    f"Invoke-WebRequest '{IDENTITY}' -TimeoutSec 5", f'invoke-webrequest "{IDENTITY}"  -TimeoutSec 60  -UseBasicParsing ')]
RAW_ASK = [("DESK", "PowerShell", c) for c in (
    RAW.replace("127.0.0.1", "localhost"), RAW.replace("127.0.0.1", "127.0.0.2"), RAW.replace("8787", "8788"),
    RAW.replace("/api/identity", "/api/state"), RAW.replace("/api/identity", "/"),
    RAW.replace("/api/identity", "/web/index.html"), RAW.replace("/api/identity", "/api/stream"),
    RAW.replace("/api/identity", "/api/identity?x=1"), RAW.replace("/api/identity", "/api/identity/../stream"),
    f"{RAW} -Method Post", f"{RAW} -Method Get", f"{RAW} -OutFile C:/x", f"{RAW} -TimeoutSec 6000", f"{RAW} -TimeoutSec 60 -Proxy http://x",
    f"{RAW} -UseBasicParsing -TimeoutSec 60", f"{RAW}; calc", f"{RAW} | ConvertFrom-Json", f"{RAW}\ncalc",
    f"$j = ({RAW} -TimeoutSec 60 -UseBasicParsing).Content | ConvertFrom-Json",
    f'$j = ({RAW} -TimeoutSec 60 -UseBasicParsing).Content | ConvertFrom-Json; "room_id=$($j.room_id) boot_id=$($j.boot_id)"',
    f"({RAW}).Content", f"{RAW} > C:/x", f"iwr {IDENTITY}")] + [
    (role, "PowerShell", RAW) for role in ("ENG", "VAL", "QCA", "REV", "OC")] + [("DESK", "Bash", RAW)]
ASK += RAW_ASK
ALLOW += RAW_ALLOW
# Rows of ASK that later rules ask about on purpose (P37-30's outside write, an unbound variable the locator cannot place). They are
# red on main 74dccb6e against the "default allow" oracle below; each now pins the class it asks under.
NOW_ASK = {
    ("ENG", "Bash", 'python -c "import secrets;print(secrets.token_hex(16))" > C:/x'): "shell write outside the tree",
    ("DESK", "PowerShell", f"{READ}.errors | ConvertTo-Json -Compress | Out-File C:/x"): "shell write outside the tree",
    ("DESK", "PowerShell", f"{RAW} > C:/x"): "shell write outside the tree",
    ("DESK", "PowerShell", f"$s = {READ}; $s.errors | ConvertTo-Json -Compress"): "unjudged",
    ("DESK", "PowerShell", f'$j = ({RAW} -TimeoutSec 60 -UseBasicParsing).Content | ConvertFrom-Json; "room_id=$($j.room_id) boot_id=$($j.boot_id)"'):
        "unjudged",
    ("VAL", "PowerShell", f"Get-FileHash {WT}/room/db.py | {FMT}; calc"): "unjudged",
}
DENY = [    # builtin() refuses a secret before any rule is read; the rows never turn that into an allow
    ("ENG", "Bash", "git -C C:/projects/sample/tsar grep x -- ../tsar-room/state/room.token"),
    ("VAL", "PowerShell", "Get-FileHash C:/projects/sample/tsar-room/state/room.token"),
]


class ApprovalAllows(unittest.TestCase):
    def setUp(self):
        # No pin reads the live registry: a registered room home under the repo makes the repo hold a secret, and the `{`
        # of the Format-Table tail then reads as a hidden wildcard (P11-27).
        patcher = mock.patch.object(resolve, "_homes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.r = rules.Rules(config.RULES, roles_of=lambda c: (c.upper(),), permissions_of=lambda c: ())
        self.assertIsNotNone(self.r.current(), self.r.error)

    def verdict(self, role, tool, command):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=role.lower())

    def test_the_routine_reads_do_not_ask(self):
        for role, tool, cmd in ALLOW:
            with self.subTest(role=role, cmd=cmd):
                self.assertEqual(self.verdict(role, tool, cmd)["disposition"], "allow")

    def test_py_compile_asks_VAL_not_OC(self):
        for role, tool, cmd in TO_VAL:
            with self.subTest(cmd=cmd):
                v = self.verdict(role, tool, cmd)
                self.assertEqual((v["disposition"], v["to"]), ("escalate", "@VAL"), v)

    def test_what_the_rows_must_not_admit_is_not_routed_to_val(self):
        """oc#267: the read rows are gone and a call no rule names is allowed, so these are no longer refused. What is
        left to pin is that the one @VAL row (the py_compile form above) admits none of them."""
        for role, tool, cmd in ASK:
            with self.subTest(role=role, cmd=cmd):
                v = self.verdict(role, tool, cmd)
                self.assertNotEqual(v["to"], "@VAL", v)

    def test_the_old_ask_set_is_the_default_allow(self):
        for role, tool, cmd in ASK:
            if "-Method Post" in cmd or (role, tool, cmd) in NOW_ASK:
                continue
            with self.subTest(role=role, cmd=cmd):
                v = self.verdict(role, tool, cmd)
                # builtin() refuses a secret or a hidden wildcard over one before any rule is read, and which rows that reaches
                # depends on whether REPO is the live repo; nothing else may refuse or ask.
                self.assertTrue((v["disposition"], v["class"]) == ("allow", "default")
                                or (v["rule"], v["disposition"]) == ("builtin", "deny"), v)

    def test_what_the_calculated_property_and_git_format_fixes_do_not_admit_still_asks(self):
        """orch#392 and orch#400: `$_` is the pipeline item only inside the exact Split-Path $_.Path -Leaf property, and a git
        format is data only when every placeholder is listed. Each of these still cannot be located."""
        calc = "Format-Table -AutoSize -Property Hash, @{{n='File';e={{{body}}}}}"
        cases = [("ENG", "PowerShell", f"Get-FileHash {WT}/room/db.py | " + calc.format(body=body)) for body in (
            "Split-Path $_.Path -Leaf; calc", "calc $_.Path -Leaf", "Split-Path $_.Path -Parent", "Split-Path $_.Name -Leaf",
            "Split-Path $_.Path -Leaf -Extra")]
        cases += [("ENG", "PowerShell", f"Get-FileHash {WT}/room/db.py | Format-Table -AutoSize -Property Hash, $_.Path"),
                  ("ENG", "PowerShell", f"Get-FileHash {WT}/room/db.py | Select-Object Hash, @{{n='X';e={{$_.Path}}}}")]
        cases += [("ENG", "Bash", f"git -C C:/projects/sample/tsar log --format={fmt} -1") for fmt in (
            "%h%w(1,2)", "%Cred%h%Creset", "%h$x", "%GG%h%x20%s", "%(trailers)%h%ad%", "%N%h", "%h%e", "%b$x", "%bb%GS",
            "%<(90,trunc)$x", "==%h$x", "%<(90,trunc)%PATH%", "%h%<(90,trunc)%Cred")]         # P23-256: the padding adds no reach
        cases += [("ENG", "Bash", f"{head} {tail}") for head, tail in (      # orch#400: `date` takes only a listed +FORMAT as data
            ("date +%Q%dT%H%", ""), ("date -u +%Y-%m-%dT$x", ""), ("echo", "+%Y-%m-%dT%H:%M:%SZ"),
            ("date -s", "+%Y-%m-%dT%H:%M:%SZ"), ("date -r C:/x/%dT%", ""), ("date -d @%dT% +%Y", ""))]
        cases += [("ENG", "Bash", "git -C C:/projects/sample/tsar log -1 --format=%h%x20%PATH%"),    # orch#415: a real %VAR% still asks
                  ("ENG", "Bash", "echo %PATH%")]
        for role, tool, command in cases:
            with self.subTest(command=command):
                v = self.verdict(role, tool, command)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "unjudged"), v)

    def test_the_leaf_name_formatter_admits_nothing_else(self):
        """P54-6 (revw room:1484313): `$($_.Path | Split-Path -Leaf)` is the only `|` an interpolated string may hold. Every other
        spelling stays unlocated; and the formatter lifts no path verdict: a secret is denied, a live config surface and an outside
        write still ask, and an outside read keeps exactly the verdict the old formatter gave it."""
        def fmt(body):
            return f"Get-FileHash {WT}/room/db.py | ForEach-Object {{ {body} }}"
        mutants = ('"$($_.Path | Split-Path -Parent)"', '"$($_.Path | Split-Path -Leaf -Extra)"', '"$($_.Path | Split-Path -Leaf; calc)"',
                   '"$($_.Path | Split-Path -Leaf | calc)"', '"$($_.Name | Split-Path -Leaf)"', '"$($_.Path | Remove-Item)"',
                   '"$($_.Path | Set-Content x)"', '"$($_.Path  |  Split-Path -Leaf)"', '"$($_.Path | split-path -leaf2)"',
                   '"$($_.Path | Split-Path -Leaf) $x"', '"$($_.Path | Split-Path -Leaf);calc"', '"$($_.Path | Split-Path -Leaf)`calc"',
                   '"$($_.Hash | Split-Path -Leaf)"', '"$($x.Path | Split-Path -Leaf)"')
        verb = ('"$(Split-Path $_.Path -Parent)"', '"$(Split-Path $_.Path -Leaf -Extra)"', '"$(Split-Path $_.Path -Leaf -Resolve)"',
                '"$(Split-Path $_.Path -Leaf; calc)"', '"$(Split-Path $_.Path -Leaf | calc)"', '"$(Split-Path $_.Name -Leaf)"',
                '"$(Split-Path $_.Hash -Leaf)"', '"$(Split-Path $x.Path -Leaf)"', '"$(Split-Path  $_.Path -Leaf)"', '"$(split-path $_.Path -leaf2)"',
                '"$(Split-Path $_.Path -Leaf) $x"', '"$(Split-Path $_.Path -Leaf);calc"', '"$(Split-Path $_.Path -Leaf)`calc"',
                '"$(Split-Path $_.Path -Leaf $x)"', '"$(Remove-Item $_.Path -Leaf)"', '"$(Split-Path -Leaf $_.Path)"', '"$(Split-Path $_.Path)"')
        cases = [("ENG", "PowerShell", fmt(body)) for body in mutants + verb]                                 # P54-7: the verb-first spelling admits no more
        cases.append(("ENG", "PowerShell", f"Get-FileHash {WT}/room/db.py | Format-List {LEAF_VERB}"))       # not inside a scriptblock
        cases.append(("ENG", "PowerShell", fmt(f"{LEAF_VERB}; calc")))
        cases.append(("ENG", "PowerShell", fmt(f"calc {LEAF_VERB}")))
        cases.append(("ENG", "PowerShell", f"Get-FileHash {WT}/room/db.py | Format-List {LEAF_FMT}"))       # not inside a scriptblock
        cases.append(("ENG", "PowerShell", fmt(f"{LEAF_FMT}; calc")))                                         # a second word in the braces
        cases.append(("ENG", "PowerShell", fmt(f"calc {LEAF_FMT}")))
        for role, tool, command in cases:
            with self.subTest(command=command):
                v = self.verdict(role, tool, command)
                self.assertNotEqual(v["disposition"], "allow", v)           # a deny rule that reads the quoted text first is no better for the caller
                if v["disposition"] == "escalate":
                    self.assertEqual(v["class"], "unjudged", v)
        outside = "C:/Windows/System32/cmd.exe"                                # the outside read: the old formatter and the new agree
        self.assertEqual(
            self.verdict("ENG", "PowerShell", f"Get-FileHash {outside} | ForEach-Object {{ {LEAF_FMT} }}")["disposition"],
            self.verdict("ENG", "PowerShell", f'Get-FileHash {outside} | ForEach-Object {{ "$($_.Hash.ToLower()) $($_.Path)" }}')["disposition"])
        v = self.verdict("ENG", "PowerShell", f"Get-FileHash C:/projects/sample/tsar-room/state/room.token | ForEach-Object {{ {LEAF_FMT} }}")
        self.assertEqual(v["disposition"], "deny", v)
        v = self.verdict("ENG", "PowerShell", f"Get-FileHash {str(config.RULES).replace(chr(92), '/')} | ForEach-Object {{ {LEAF_FMT} }}")
        self.assertIn(v["disposition"], ("escalate", "deny"), v)
        v = self.verdict("ENG", "PowerShell", f"Get-FileHash {WT}/room/db.py | ForEach-Object {{ {LEAF_FMT} }} > C:/x")
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "shell write outside the tree"), v)

    def test_the_rows_later_rules_ask_about_ask_under_their_class(self):
        for (role, tool, command), klass in NOW_ASK.items():
            with self.subTest(command=command):
                v = self.verdict(role, tool, command)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", klass), v)

    def test_a_web_request_that_posts_asks(self):
        for cmd in (READ.replace("-Method Get", "-Method Post") + ".errors | ConvertTo-Json -Compress",
                    f"{RAW} -Method Post"):
            with self.subTest(cmd=cmd):
                v = self.verdict("DESK", "PowerShell", cmd)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "network upload"), v)

    def test_a_secret_is_denied_by_the_builtin_not_the_row(self):
        for role, tool, cmd in DENY:
            with self.subTest(role=role, cmd=cmd):
                self.assertEqual(self.verdict(role, tool, cmd)["disposition"], "deny")


if __name__ == "__main__":
    unittest.main()
