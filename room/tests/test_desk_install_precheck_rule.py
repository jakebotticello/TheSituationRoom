"""The Desk's exact install pre-checks lift only the unlocated-read fallback."""
import pathlib
import tempfile
from unittest import mock

from room import config, rules
from room.tests.outside_topology import outside_topology
from room.tests.test_roles import Frozen


SHIPPED = pathlib.Path(__file__).resolve().parents[1] / "rules.toml"
PRECHECKS = (
    "Get-CimInstance Win32_Process -Filter \"Name='python.exe' and CommandLine like '%testrun%'\" | "
    "Select-Object ProcessId,CreationDate",
    "Get-CimInstance Win32_Process -Filter \"Name='python.exe' and CommandLine like '%seam_run%'\" | "
    "Select-Object ProcessId,CreationDate",
    "Get-CimInstance Win32_Process -Filter \"Name='python.exe' and (CommandLine like '%testrun%' or "
    "CommandLine like '%seam_run%')\" | Select-Object ProcessId,CreationDate",
)
EMPTY = 'profile = "present"\nhold_s = 120\n'
ROW = '''
[[rule]]
class = "precheck policy"
tool = ["PowerShell"]
command = "Get-CimInstance"
disposition = "{disposition}"
why = "the explicit policy still judges an exact read"
to = "@OC"
'''


class InstallPrecheck(Frozen):
    def setUp(self):
        super().setUp()
        outside_topology(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.held = ("DESK",)
        self.cwd = str(config.REPO)
        self.r = self.policy()
        self.assertIsNotNone(self.r.current(), self.r.error)

    def policy(self, text=None):
        path = SHIPPED
        if text is not None:
            path = pathlib.Path(self.tmp.name) / "rules.toml"
            path.write_text(text, encoding="utf-8")
        return rules.Rules(path, roles_of=lambda _: self.held, permissions_of=lambda _: (), bound_of=lambda _: [])

    def verdict(self, command, tool="PowerShell", policy=None):
        return (policy or self.r).evaluate(tool, {"command": command}, self.cwd, self.cwd, chair="reader")

    def assertAsks(self, verdict):
        self.assertEqual((verdict["disposition"], verdict["class"], verdict.get("to")),
                         ("escalate", "unjudged", "@OC"), verdict)

    def test_the_three_observed_literals_are_allowed_for_a_desk_holder(self):
        for command in PRECHECKS:
            with self.subTest(command=command):
                verdict = self.verdict(command)
                self.assertEqual((verdict["disposition"], verdict["class"], verdict["rule"]),
                                 ("allow", "default", "default"), verdict)

    def test_without_the_exception_even_a_toml_allow_still_asks(self):
        allow = self.policy(EMPTY + ROW.format(disposition="allow"))
        with mock.patch.object(rules, "DESK_READS", rules.DESK_READS.difference(PRECHECKS)):
            for policy in (self.r, allow):
                with self.subTest(explicit_allow=policy is allow):
                    self.assertAsks(self.verdict(PRECHECKS[2], policy=policy))

    def test_an_engineer_does_not_gain_the_desk_read(self):
        self.held = ("ENG",)
        self.assertAsks(self.verdict(PRECHECKS[2]))

    def test_the_same_text_is_not_a_bash_exception(self):
        self.assertAsks(self.verdict(PRECHECKS[2], tool="Bash"))

    def test_toml_deny_and_escalate_still_win(self):
        for disposition in ("deny", "escalate"):
            with self.subTest(disposition=disposition):
                policy = self.policy(EMPTY + ROW.format(disposition=disposition))
                verdict = self.verdict(PRECHECKS[2], policy=policy)
                self.assertEqual((verdict["disposition"], verdict["class"], verdict.get("to")),
                                 (disposition, "precheck policy", "@OC"), verdict)

    def test_never_parsed_rules_do_not_allow_the_exception(self):
        policy = self.policy("profile = [")
        self.assertIsNone(policy.current())
        self.assertTrue(policy.error)
        self.assertEqual((self.verdict(PRECHECKS[2], policy=policy)["disposition"], policy.current()),
                         ("escalate", None))

    def test_representative_column_class_filter_writer_and_chain_changes_still_ask(self):
        command = PRECHECKS[2]
        changed = {
            "column": command.replace("ProcessId,CreationDate", "ProcessId,CreationDate,CommandLine"),
            "class": command.replace("Win32_Process", "Win32_Service"),
            "filter": command.replace("%testrun%", "%another_test%"),
            "writer": command + " | Set-Content _scratch/precheck.txt",
            "chain": command + "; Get-Date",
        }
        for kind, near in changed.items():
            with self.subTest(kind=kind):
                self.assertAsks(self.verdict(near))
