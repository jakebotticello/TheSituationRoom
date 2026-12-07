"""The page-test loop grant (oc `_719`, on the owner's "Go grants"), as Run Local reshaped it (owner room:78566, oc 78724): any
chair asks @VAL to start a throwaway headless Chrome on a profile under _scratch\\wt and to shoot a loopback page into
_scratch\\ (a test run, oc 81059), and any chair stops only the Chromes on such a profile. Every red control below is something the
grammar must NOT let through: another profile, a visible or flagged Chrome, a real URL, a traversal, a stray script,
chaining, and a bare kill.

    python -m unittest room.tests.test_pagetest_rule
"""
from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"
WT = rf"{REPO}\_scratch\wt\cockpit-r4"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)

CHROME = r"'C:\Program Files\Google\Chrome\Application\chrome.exe'"
PROFILE = rf"{WT}\.chrome-r4\profile"


def start(profile=PROFILE, extra="", head="$p = Start-Process -FilePath ", tail=" -PassThru", url="about:blank"):
    return (f"{head}{CHROME} -ArgumentList '--headless=new','--remote-debugging-port=9234','--user-data-dir={profile}',"
            f"'--window-size=3834,1005'{extra},'{url}'{tail}")


def stop(pattern=rf"*--user-data-dir={PROFILE}*", verb="Stop-Process -Id $_.ProcessId -Force"):
    return (f"Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object {{ $_.CommandLine -like '{pattern}' }} "
            f"| ForEach-Object {{ {verb} }}")


SHOT = r"node web\tools\shot.mjs 'http://127.0.0.1:8794/?fixtures=1' '{out}' 10000 9234"
OUT = rf"{REPO}\_scratch\design\visual_refs_2026-09-23\cxv2_r4_concept_3834x1005.png"

STARTS = [
    start(),
    start(head="Start-Process "),                                        # no $p =, no -FilePath
    start(tail=""),                                                      # no -PassThru
    (f"Start-Process {CHROME} -ArgumentList '--headless=new','--remote-debugging-port=9241',"
     rf"'--user-data-dir={REPO}\_scratch\wt\x\cdp','about:blank'"),     # no window size
]
SHOTS = [
    SHOT.format(out=OUT),
    SHOT.format(out=r"_scratch\shots\a.png"),
    r"node web\tools\shot.mjs http://127.0.0.1:8787/ _scratch\x.png",
]
STOPS = [
    stop(),
    stop(verb="Stop-Process -Id $_.ProcessId"),
]
RED = [
    # G1: the profile
    start(profile=r"C:\Users\someone\AppData\Local\Google\Chrome\User Data"),   # The owner's real profile
    start(profile=rf"{REPO}\_scratch\wt\..\..\..\Users\someone"),                # traversal
    start(profile=rf"{REPO}\_scratch\wt\x\..\..\y"),                           # traversal mid-path
    start(profile=rf"{REPO}\_scratch\wt"),                                     # wt itself, no worktree
    start(profile=rf"{REPO}\_scratch\x"),                                      # _scratch but not wt
    start(profile=r"\\server\share\p"),                                        # UNC
    start(profile=r"D:\projects\sample\tsar\_scratch\wt\x"),                  # another drive
    start(profile=rf"{REPO}/_scratch/wt/x"),                                   # other slashes: not the form
    # G1: the launch
    start().replace("'--headless=new',", ""),                                  # not headless
    start().replace("--headless=new", "--headless=old"),
    start().replace("9234", "9222"),                                           # The owner's own Chrome's port (oc 80348)
    start(extra=",'--remote-allow-origins=*'"),                                # an extra flag
    start(extra=",'--load-extension=C:\\x'"),
    start(url="https://mail.google.com/"),                                     # a real URL
    start(url="file:///C:/Users/someone/"),
    start() + "; Remove-Item x",                                               # chaining
    start() + " | Out-Null",
    start() + " && calc",
    start().replace(CHROME, "'C:\\Windows\\System32\\cmd.exe'"),               # another program
    r"Start-Process 'C:\Program Files\Google\Chrome\Application\chrome.exe'",  # a visible default launch
    # G2: the shot
    SHOT.format(out=OUT).replace("127.0.0.1", "example.com"),                  # not loopback
    SHOT.format(out=OUT).replace("http://127.0.0.1", "http://127.0.0.1.evil.com"),
    SHOT.format(out=OUT).replace("127.0.0.1", "localhost@evil.example"),
    SHOT.format(out=r"C:\Users\someone\x.png"),                                  # output outside _scratch
    SHOT.format(out=r"_scratch\..\..\x.png"),                                  # traversal
    SHOT.format(out=r"_scratch\x.exe"),                                        # not a png
    SHOT.format(out=OUT) + "; Remove-Item x",
    SHOT.format(out=OUT).replace("shot.mjs", "evil.mjs"),                      # another script
    r"node -e require('child_process').exec('calc')",
    r"node C:\elsewhere\shot.mjs 'http://127.0.0.1:8794/' _scratch\x.png",
    # G3: the stop
    r"Stop-Process -Id 1234",                                                  # a bare kill
    r"Stop-Process -Name chrome",
    stop(pattern="*"),                                                         # every Chrome
    stop(pattern="*chrome*"),
    stop(pattern=r"*--user-data-dir=C:\Users\someone*"),
    stop(pattern=rf"*--user-data-dir={REPO}\_scratch\wt*"),                    # every wt profile at once, no name
    stop(pattern=rf"*--user-data-dir={REPO}\_scratch\wt\..\..*"),
    stop().replace("chrome.exe", "Code.exe"),                                  # another program
    stop().replace("Win32_Process", "Win32_Service"),
    stop(verb="Stop-Process -Id 4"),
    stop(verb="Stop-Process -Id $_.ProcessId; Remove-Item x"),
    stop() + "; Remove-Item x",
]


class PageTestGrant(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool="PowerShell"):
        return self.r.evaluate(tool, {"command": command}, WT, REPO, chair=chair)

    def test_any_chair_asks_val_for_a_chrome_and_a_shot_and_stops_its_own(self):
        for chair in ("cc2", "occ", "cxc", "c1", "x1"):
            for cmd in SHOTS:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "test run", "@VAL"), v)
            for cmd in STARTS:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "run local", "@VAL"), v)
            for cmd in STOPS:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "run local"), v)

    def test_every_red_control_is_refused(self):
        for cmd in RED:
            with self.subTest(cmd=cmd):
                v = self.ev("cc2", cmd)
                # oc#267: what no rule names is the default allow; it must never be a run-row verdict
                self.assertTrue(v["disposition"] != "allow" or v["class"] == "default", v)
                self.assertNotIn(v["class"], ("run local", "test run"), v)

    def test_what_still_refuses_among_the_red_controls(self):
        for cmd, want in ((r"Stop-Process -Id 1234", ("escalate", "process")),
                          (stop(pattern="*"), ("escalate", "process")),
                          (start() + "; Remove-Item x", ("deny", "delete")),
                          (stop() + "; Remove-Item x", ("deny", "delete"))):
            with self.subTest(cmd=cmd):
                v = self.ev("cc2", cmd)
                self.assertEqual((v["disposition"], v["class"]), want, v)

    def test_a_launch_off_the_grammar_is_the_default_allow(self):
        v = self.ev("cc2", start(profile=r"C:\Users\someone\AppData\Local\Google\Chrome\User Data"))
        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_no_chair_is_allowed_a_shot_outright(self):
        """oc 81059: the ENG allow is retired; how the path is spelled no longer changes the route."""
        self.assertFalse(any(r["class"] == "page-test loop" for r in self.r.current()["rules"]))

    def test_the_process_rule_asks_for_every_other_stop_but_not_a_start(self):
        """oc#267: the process row names only stops; a start is the default allow."""
        self.assertEqual(self.ev("cc2", r"Stop-Process -Id 1234")["class"], "process")
        v = self.ev("cc2", r"Start-Process notepad")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)
