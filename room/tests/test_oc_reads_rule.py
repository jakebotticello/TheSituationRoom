"""The OC chair's own reads (ocr `_20`) had a row; under oc#267 (the owner 10-7) the repo git reads and the clock are allowed by
default like any command. What still stops the OC chair at L1: a commit or push (it does not hold DESK), reset, the
destructive forms, and a delete.

    python -m unittest room.tests.test_oc_reads_rule
"""
from unittest import mock

from room import config, resolve, rules, roomconfig
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"
ALLOWED = [
    r"git -C C:/projects/sample/tsar log --oneline -5 origin/main",
    r"git -C C:\projects\sample\tsar status",
    r"date '+%Y-%m-%d %H:%M:%S ET   [WH clock]'",
    r"date +%H:%M:%S",
    r"date",
    r"(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ET   [WH clock]'",
    r"Get-Date -Format 'HH:mm:ss'",
    r"Get-Date",
    r"git -C C:/projects/sample/tsar add x",
]
STILL_STOPPED = {
    r"date '+%H'; Remove-Item x": "deny",
    r"git -C C:/projects/sample/tsar commit -m x": "deny",
    r"git -C C:/projects/sample/tsar push origin main": "deny",
    r"git -C C:/projects/sample/tsar reset --hard HEAD": "deny",
    r"git -C C:/projects/sample/tsar add -A": "deny",
    r"git -C C:/projects/sample/tsar checkout -- x": "escalate",
}


class OcReads(Frozen):
    # The shared frozen config seats `oc` on ROOM_ARC; this fixture adds an OC on TEST_ARC.
    TEXT = Frozen.TEXT + '\n[chairs.octest]\nvendor = "claude"\nroles = ["OC"]\narc = "TEST_ARC"\n'

    def setUp(self):
        super().setUp()
        # No pin reads the live registry: a registered room home under the repo makes the repo hold a secret, and every
        # `[` or `{` in a command then reads as a hidden wildcard (P11-26).
        patcher = mock.patch.object(resolve, "_homes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)
        self.assertIn("OC", roomconfig.current().roles_of("octest"))

    def ev(self, chair, command, tool="Bash"):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=chair)

    def test_the_oc_chair_reads_the_repo_and_the_clock_by_default(self):
        for cmd in ALLOWED:
            with self.subTest(cmd=cmd):
                v = self.ev("octest", cmd)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_what_still_stops_the_oc_chair(self):
        for cmd, want in STILL_STOPPED.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ev("octest", cmd)["disposition"], want, self.ev("octest", cmd))

    def test_a_room_home_under_the_repo_denies_a_bracketed_clock_read(self):
        """Known gap (orch g16 D13, REV 454451: the resolver redesign is deferred), pinned as today's behavior and not a wanted
        one: a retired room home nested in the repo makes the repo hold a secret, so the repo is no workspace, and the `[`
        in the clock text resolves at the repo root as a hidden wildcard. The conservative deny is the protection."""
        nested = [(resolve.real(REPO + "/_scratch/nested-room/state"), resolve.real(REPO + "/_scratch/nested-room/chairs"))]
        with mock.patch.object(resolve, "_homes", return_value=nested):
            v = self.ev("octest", ALLOWED[2])
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("deny", "secret", "builtin"), v)

    def test_the_clock_is_no_chairs_alone(self):
        for chair in ("occ", "cxc", "c1", None):
            with self.subTest(chair=chair):
                v = self.ev(chair, "date '+%H:%M:%S'")
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)
