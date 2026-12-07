"""oc g171's read-only shell shapes (the Desk's hashes.py, Get-FileHash, listener and chrome-by-profile reads, a worktree cut at a
sha) had one exact rule each. Under oc#267 (the owner 10-7) none has a row: each is allowed by default, for every chair, and a
Stop-Process or any other stop word riding in the same command still asks.

    python -m unittest room.tests.test_roshell_rule
"""
from room import config, rules
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"
WT = rf"{REPO}\_scratch\wt\roshell"
CHROME = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object { $_.CommandLine -like "
          "'*chrome9342*' }")
SHA = "ccc84e8" + "0" * 33
HASHES = "python C:/projects/sample/tsar/_scratch/desk/hashes.py"

DEFAULT_ALLOWED = [
    f"{HASHES} --full C:/projects/sample/tsar room/mcp.py web/room.js",
    f"{HASHES} --full C:/projects/sample/tsar/_scratch/wt/x room/mcp.py",
    "Get-FileHash -Algorithm SHA256 room/mcp.py,room/server.py | Select-Object Path,Hash",
    "Get-NetTCPConnection -State Listen -LocalPort 8787,8799,9342 -ErrorAction SilentlyContinue",
    "Get-NetTCPConnection -State Listen -LocalPort 8788",
    CHROME,
    CHROME + " | Select-Object ProcessId,CommandLine",
    "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\"",
    f"git -C {REPO} worktree add --detach {WT} {SHA}",
    f"git -C {REPO} worktree add {WT} -b roshell HEAD",
    f"{HASHES} --full C:/projects/sample/tsar room/mcp.py > out.txt",
    f"{HASHES} --full C:/projects/sample/tsar-room room/mcp.py",
]
# A stop word in any of those shapes still asks (the `process` row).
STOPS = [
    "Get-FileHash room/mcp.py | Stop-Process",
    CHROME + " | Stop-Process",
    CHROME + " | ForEach-Object { Stop-Process -Id $_.ProcessId }",
    "Get-NetTCPConnection -State Listen -LocalPort 8787 | Stop-Process",
    "Get-NetTCPConnection -State Listen -LocalPort 8787 | ForEach-Object { Stop-Process -Id $_.OwningProcess }",
    f"{HASHES} --full C:/projects/sample/tsar room/mcp.py; Stop-Process -Id 4",
]


class RoshellRule(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES,
                             roles_of=lambda c: {"dk": ("DESK",), "en": ("ENG",)}.get(c, ()),
                             permissions_of=lambda c: ())
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool="PowerShell"):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=chair)

    def test_every_read_is_default_allowed_for_every_chair(self):
        for chair in ("dk", "en", "ro", "oc", None):
            for cmd in DEFAULT_ALLOWED:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_stop_word_in_the_same_command_still_asks(self):
        for chair in ("dk", "en", "ro", None):
            for cmd in STOPS:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)
