"""The seam_run helper's move from _scratch/seam_run.py to the tracked tools/seam_run.py (oc g184, B0; REV room:170687).

While OLD_ROUTED is True both exact forms ask @VAL; at the last step it flips to False and the old path is denied with the
new form named. At EVERY step the new path's malformed forms are denied and no exact form of either path reaches ROUTINE's
fallback: ROUTINE only refines a verdict that has no `to`, and these all carry @VAL.

    python -m unittest room.tests.test_seam_cutover
"""
from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

OLD_ROUTED = False
NEW, OLD = "tools/seam_run.py", "_scratch/seam_run.py"
ROOT = "C:/projects/sample/tsar"


def setUpModule():
    rootfix.pin(ROOT, tree=True)        # the fixtures spell the checkout as this literal root (P49-10 @ROOT@)
ENV = "& 'C:/Program Files/Git/usr/bin/env.exe' "
EVERY = ("c1", "x1", "cc2", "occ", "cxc")


def exact(p):
    wt = f"SEAM_WT={ROOT}/_scratch/wt/x"
    return [
        ("Bash", f"python {p} room.tests.test_x"),
        ("Bash", f"{wt} python {p} room.tests.test_x room.tests.test_y"),
        ("Bash", f"SEAM_WT={ROOT} python {ROOT}/{p}"),
        ("Bash", f"{wt} python {p} room.tests.test_x 2>&1 | grep -E '^(Ran|OK|FAILED)'"),
        ("PowerShell", ENV + f"{wt} python {p} room.tests.test_x"),
    ]


def malformed(p):
    return [
        ("Bash", f"python {p} room.tests.test_x > x.out 2>&1"),
        ("Bash", f"python {p} room.tests.test_x > {ROOT}/_scratch/probes/x.out 2>&1"),
        ("Bash", f"python {p} room.tests.test_x; calc"),
        ("Bash", f"python {p} room.tests.test_x && calc"),
        ("Bash", f"python {p} room.tests.test_x | tee x.txt"),
        ("Bash", f"python {p} room.tests.test_x | grep x | tee x.txt"),
        ("Bash", f"python -u {p} room.tests.test_x"),
        ("Bash", f"python3 {p} room.tests.test_x"),
        ("Bash", f"SEAM_WT={ROOT} ROOM_RULES={ROOT}/_scratch/x.toml python {p}"),
        ("PowerShell", f"$env:SEAM_WT='{ROOT}'; python {p} room.tests.test_x"),
        ("PowerShell", rf'"C:\Program Files\Python313\python.exe" -u {p} x'),
    ]


NONCE = "a" * 32
WTN = f"SEAM_WT={ROOT}/_scratch/wt/x SEAM_RUN_ID={NONCE}"


def nonce_exact():
    ten = " ".join(f"room.tests.t{i}" for i in range(10))
    return [
        ("Bash", f"{WTN} python {NEW} room.tests.test_x"),
        ("Bash", f"{WTN} python.exe {ROOT}/{NEW} room.tests.test_x room.tests.test_y"),
        ("Bash", f"{WTN} python {NEW} {ten}"),
    ]


def nonce_malformed():
    ten = " ".join(f"room.tests.t{i}" for i in range(11))
    return [
        ("Bash", f"{WTN} python ./{NEW} room.tests.test_x"),                                    # the ./ form (oc 173243)
        ("Bash", f"{WTN} python {OLD} room.tests.test_x"),
        ("Bash", f"SEAM_RUN_ID={NONCE} SEAM_WT={ROOT}/_scratch/wt/x python {NEW} room.tests.test_x"),
        ("Bash", f"SEAM_WT={ROOT}/_scratch/wt/x SEAM_RUN_ID={'a' * 31} python {NEW} room.tests.test_x"),
        ("Bash", f"SEAM_WT={ROOT} SEAM_RUN_ID={NONCE} python {NEW} room.tests.test_x"),
        ("Bash", f"{WTN} python {NEW} room.tests.test_x room.tests.a.B"),
        ("Bash", f"{WTN} python {NEW} {ten}"),
        ("Bash", f"{WTN} python {NEW}"),
        ("Bash", f"{WTN} python {NEW} -v room.tests.test_x"),
        ("Bash", f"{WTN} python {NEW} room.tests.test_x > x.out 2>&1"),
        ("Bash", f"{WTN} python {NEW} room.tests.test_x | grep OK"),
        ("Bash", f"{WTN} python {NEW} room.tests.test_x; calc"),
        ("Bash", f"{WTN} python -u {NEW} room.tests.test_x"),
        ("PowerShell", ENV + f"{WTN} python {NEW} room.tests.test_x"),
    ]


class SeamCutover(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, tool, command):
        return self.r.evaluate(tool, {"command": command}, ROOT.replace("/", "\\"), ROOT.replace("/", "\\"), chair=chair)

    def assertVal(self, chair, tool, cmd):
        v = self.ev(chair, tool, cmd)
        self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "test run", "@VAL"), v)
        self.assertNotEqual(v["rule"], "ROUTINE", v)

    def assertDenied(self, chair, tool, cmd):
        v = self.ev(chair, tool, cmd)
        self.assertEqual((v["disposition"], v["class"]), ("deny", "test run form"), v)

    def test_the_new_path_exact_forms_ask_val_and_never_reach_routine(self):
        for chair in EVERY:
            for tool, cmd in exact(NEW):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertVal(chair, tool, cmd)

    def test_the_new_path_malformed_forms_are_denied_with_the_form_named(self):
        for chair in EVERY:
            for tool, cmd in malformed(NEW):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertDenied(chair, tool, cmd)
                    self.assertIn("tools/seam_run.py", self.ev(chair, tool, cmd)["why"])

    def test_the_old_path_malformed_forms_are_denied(self):
        for chair in EVERY:
            for tool, cmd in malformed(OLD):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertDenied(chair, tool, cmd)

    def test_the_old_path_exact_forms_follow_the_cutover_step(self):
        for chair in EVERY:
            for tool, cmd in exact(OLD):
                with self.subTest(chair=chair, cmd=cmd, old_routed=OLD_ROUTED):
                    if OLD_ROUTED:
                        self.assertVal(chair, tool, cmd)
                    else:
                        self.assertDenied(chair, tool, cmd)
                        self.assertIn("tools/seam_run.py", self.ev(chair, tool, cmd)["why"])

    def test_the_nonce_grammar_asks_val_and_never_reaches_routine(self):
        for chair in EVERY:
            for tool, cmd in nonce_exact():
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertVal(chair, tool, cmd)

    def test_every_malformed_nonce_form_is_denied_by_the_catch_all(self):
        for chair in EVERY:
            for tool, cmd in nonce_malformed():
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertDenied(chair, tool, cmd)

    def test_an_upper_case_nonce_only_asks_val(self):
        # the rules engine matches case-insensitively, so the row routes it; seam_gate.candidate refuses it (test_seam_gate)
        self.assertVal("cc2", "Bash", f"SEAM_WT={ROOT}/_scratch/wt/x SEAM_RUN_ID={'A' * 32} python {NEW} room.tests.test_x")

    def test_a_read_or_hash_of_either_helper_is_not_a_run(self):
        for p in (NEW, OLD):
            for tool, cmd in (("PowerShell", f"Get-Content {p}"), ("Bash", f"sha256sum {p}"), ("Bash", f"cat {p}")):
                with self.subTest(cmd=cmd):
                    self.assertNotEqual(self.ev("cc2", tool, cmd)["class"], "test run form")
