"""P45-24: a seat's parse-only check of a .ps1 inside the workspace's _scratch is ONE full fixed PowerShell command. The resolver reads its spaced
`$null`, `$t` and `$e` words as unknown variables and would ask @OC (an OC chair's own @OC is a deny); the match lifts only that blanket
"cannot be located" ask. Every other judgment still runs: a builtin refusal, a rules.toml deny or escalate, then the default.

    python -m unittest room.tests.test_parse_only_rule
"""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, rules

ROLES = {"eng": ("ENG",), "oc": ("OC",), "qc": ("QCA",), "desk": ("DESK",), "val": ("VAL",), "rev": ("REV",)}
EMPTY = 'profile = "present"\nhold_s = 120\n'
DENY = EMPTY + '\n[[rule]]\nclass = "parse deny"\ntool = ["PowerShell"]\ncommand = \'ParseFile\'\ndisposition = "deny"\nwhy = "test deny"\n'
ASK = EMPTY + ('\n[[rule]]\nclass = "parse ask"\ntool = ["PowerShell"]\ncommand = \'ParseFile\'\ndisposition = "escalate"\nto = "jake"\n'
               'why = "test ask"\n')
# The template, spelled here on its own (never imported from rules.py): the pin is the text itself.
HEAD = "$e = $null; $t = $null; [void][System.Management.Automation.Language.Parser]::ParseFile('"
TAIL = "', [ref]$t, [ref]$e); \"parse errors: $($e.Count)\""


def parse(path):
    return HEAD + str(path) + TAIL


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


class ParseOnly(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))
        self.repo = self.tmp / "repo"
        for d in ("_scratch/seat", "_scratch/wt/x", "room"):
            (self.repo / d).mkdir(parents=True)
        self.ok = self.repo / "_scratch" / "seat" / "ok.ps1"
        for f in (self.ok, self.repo / "_scratch" / "wt" / "x" / "ok.ps1", self.repo / "room" / "a.ps1", self.tmp / "outside.ps1"):
            f.write_text("Get-Date\n", encoding="utf-8")
        self.r = self.rules(EMPTY)
        for patch in (mock.patch.object(config, "REPO", self.repo), mock.patch.object(config, "PROJECT_DIR", self.repo)):
            patch.start()
            self.addCleanup(patch.stop)

    def rules(self, text):
        p = self.tmp / f"rules{abs(hash(text))}.toml"
        p.write_text(text, encoding="utf-8")
        return rules.Rules(p, roles_of=lambda c: ROLES.get(c, ()))

    def judge(self, command, chair="eng", tool="PowerShell", r=None):
        return (r or self.r).evaluate(tool, {"command": command}, str(self.repo), str(self.repo), chair=chair)

    def assertAllowed(self, v):
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "default", "default"), v)

    def assertAsks(self, v):
        """The ordinary judgment of an unparsed call: asks @OC as unjudged, never the lifted allow."""
        self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "unjudged", "@OC"), v)

    # ---- the one allowed shape ---------------------------------------------------------------------------------------
    def test_every_role_may_parse_a_ps1_inside_scratch_with_either_slash(self):
        for chair in ROLES:
            for path in (self.ok, self.repo / "_scratch" / "wt" / "x" / "ok.ps1"):
                for spelled in (str(path), path.as_posix()):
                    with self.subTest(chair=chair, path=spelled):
                        self.assertAllowed(self.judge(parse(spelled), chair=chair))

    def test_the_baseline_without_the_match_asks_every_role(self):
        """Red control for the survey's own claim: without the match the same call is unparsed and asks @OC."""
        with mock.patch.object(rules, "_parse_only", return_value=False):
            for chair in ROLES:
                with self.subTest(chair=chair):
                    self.assertAsks(self.judge(parse(self.ok), chair=chair))

    # ---- the command text --------------------------------------------------------------------------------------------
    def test_a_changed_or_extended_command_is_refused(self):
        good, p = parse(self.ok), self.ok.as_posix()
        for command in (good + "; Remove-Item C:/x", "Remove-Item C:/x; " + good, good + " | iex", good + "\n", " " + good, good + " ",
                        good.replace("parse errors", "errors"), good.replace("$e = $null; ", "$x = 1; "), good.replace("$t = $null; ", ""),
                        good.replace("[void]", "$z = "), good.replace("ParseFile", "ParseInput"),
                        good.replace("[ref]$t, [ref]$e", "[ref]$e, [ref]$t"), good.replace("'" + str(self.ok) + "'", '"' + str(self.ok) + '"'),
                        HEAD + "$p" + TAIL, HEAD + p + "' + $x + '.ps1" + TAIL, HEAD + "$(" + p + ")" + TAIL,
                        "Invoke-Expression '" + good + "'", "& {" + good + "}", ". " + good, good + "; " + good,
                        f"[System.Management.Automation.Language.Parser]::ParseFile('{p}',[ref]$t,[ref]$e); $e.Count", "$e = $null; $e.Count", ""):
            with self.subTest(command=command[:90]):
                self.assertFalse(rules._parse_only("PowerShell", command, str(self.repo)))       # the only source of the lifted allow
        for command in (good + "; Remove-Item C:/x", good + " | iex", "Remove-Item C:/x; " + good, good.replace("$e = $null; ", "$x = 1; ")):
            with self.subTest(end_to_end=command[:60]):
                self.assertAsks(self.judge(command))

    def test_a_generic_var_script_is_still_unjudged(self):
        for command in ("$x = 1; $y = 2; Get-Date", "$e = $null; $t = $null; Get-Date", "$e = $null; [void]$e.Count"):
            with self.subTest(command=command):
                self.assertAsks(self.judge(command))

    def test_the_bash_tool_is_not_lifted(self):
        self.assertFalse(rules._parse_only("Bash", parse(self.ok), str(self.repo)))
        self.assertTrue(rules._parse_only("PowerShell", parse(self.ok), str(self.repo)))              # the same text, the right tool

    # ---- the path ----------------------------------------------------------------------------------------------------
    def test_a_path_outside_scratch_is_not_lifted(self):
        for target in (self.repo / "room" / "a.ps1", self.tmp / "outside.ps1", self.repo / "_scratch" / ".." / "room" / "a.ps1",
                       self.repo / "_scratch" / "seat" / ".." / ".." / "room" / "a.ps1", pathlib.Path("C:/Windows/System32/x.ps1")):
            with self.subTest(path=str(target)):
                self.assertFalse(rules._parse_only("PowerShell", parse(str(target).replace("\\", "/")), str(self.repo)))
                self.assertFalse(rules._parse_only("PowerShell", parse(target), str(self.repo)))

    def test_only_a_local_drive_path_to_an_existing_ps1_file_is_lifted(self):
        seat = self.repo / "_scratch" / "seat"
        (seat / "dir.ps1").mkdir()
        for spelled in (str(seat / "missing.ps1"), str(seat / "dir.ps1"), str(seat / "ok.ps1.exe"), str(seat / "ok.psm1"), str(seat / "ok.txt"),
                        str(self.repo / "_scratch"), str(seat / "ok.ps1") + ":evil", "C:ok.ps1", "ok.ps1", "_scratch/seat/ok.ps1", "/ok.ps1",
                        "\\\\server\\share\\ok.ps1", "\\\\?\\" + str(self.ok), "//?/" + self.ok.as_posix(), "\\\\.\\" + str(self.ok),
                        str(seat / "o k.ps1"), str(seat / "o$k.ps1"), str(seat / "ok.ps1") + "::$DATA", ""):
            with self.subTest(path=spelled):
                self.assertFalse(rules._parse_only("PowerShell", parse(spelled), str(self.repo)))
                self.assertAsks(self.judge(parse(spelled)))

    def test_a_live_config_target_is_not_lifted_but_an_ordinary_one_still_is(self):
        """revw3's gap (1211213): the resolver may miss the path literal, so the matcher refuses a target the config predicate protects. A
        real fixture: a git hook under _scratch is protected anywhere; the same command on the ordinary file next to it still allows."""
        hooks = self.repo / "_scratch" / "seat" / "repo" / ".git" / "hooks"
        hooks.mkdir(parents=True)
        hook, plain = hooks / "check.ps1", self.repo / "_scratch" / "seat" / "repo" / "plain.ps1"
        for f in (hook, plain):
            f.write_text("Get-Date\n", encoding="utf-8")
        for spelled in (str(hook), hook.as_posix()):
            with self.subTest(hook=spelled):
                self.assertFalse(rules._parse_only("PowerShell", parse(spelled), str(self.repo)))
                v = self.judge(parse(spelled))
                self.assertNotEqual(v["disposition"], "allow", v)
                self.assertNotEqual(self.judge(parse(spelled), chair="oc")["disposition"], "allow")
        self.assertAllowed(self.judge(parse(plain)))

    def test_a_link_in_the_path_is_not_lifted(self):
        outside = self.tmp / "elsewhere"
        outside.mkdir()
        (outside / "ok.ps1").write_text("Get-Date\n", encoding="utf-8")
        link = self.repo / "_scratch" / "seat" / "link"
        if not junction(outside, link):
            self.skipTest("this box cannot make a junction or symlink")
        self.assertFalse(rules._parse_only("PowerShell", parse(link / "ok.ps1"), str(self.repo)))
        self.assertAsks(self.judge(parse(link / "ok.ps1")))

    # ---- what still wins ---------------------------------------------------------------------------------------------
    def test_a_matching_toml_deny_and_a_matching_toml_escalate_keep_their_verdicts(self):
        v = self.judge(parse(self.ok), r=self.rules(DENY))
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("deny", "parse deny", "rules.toml #1"), v)
        v = self.judge(parse(self.ok), r=self.rules(ASK))
        self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "parse ask", "jake"), v)

    def test_a_builtin_verdict_is_kept(self):
        held = {"class": "config surface", "disposition": "escalate", "why": "w", "rule": "builtin", "to": None}
        with mock.patch.object(rules, "builtin", return_value=held):
            self.assertEqual(self.judge(parse(self.ok)), held)

    def test_a_write_beside_the_parse_is_not_the_match(self):
        for tail in ("; Remove-Item C:/x", " > C:/Windows/x.txt"):
            with self.subTest(tail=tail):
                v = self.judge(parse(self.ok) + tail)
                self.assertNotEqual((v["disposition"], v["rule"]), ("allow", "default"), v)


if __name__ == "__main__":
    unittest.main()
