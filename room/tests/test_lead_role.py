"""P51-2 / plan FF1BD529 A1b: what a LEAD seat does NOT get, pinned on real verdicts, and the boot route it takes.

A call no rule matches is ALLOWED (rules.toml), so this file does not claim a LEAD is shell-denied. It pins the reserved
classes that a non-owner chair meets (a live config surface, shell git push, a delete): a LEAD's verdict is
exactly the verdict of a chair holding no role, and each is a real deny or escalation (so the pin has teeth). The role
table pins in test_role_table cover the behavior side (no manages_seats, owner_tools, commits, builds, permissions).
Boot: a LEAD keeps the full foundation READ set; only ENG opens tsar_Infrastructure.md and the project index on demand."""
import unittest

from room import canon, config, rules
from room.tests.test_roles import Frozen

WS = r"C:\projects\sample\tsar\_scratch\wt\ws"
ROLES = {"lead": ("LEAD",), "norole": ()}
REPO = config.REPO.as_posix()

# (label, tool, input, the dispositions a non-owner chair may get; the deny and escalate rows of rules.toml and rules.py)
RESERVED = (
    ("live config surface", "Edit", {"file_path": f"{REPO}/room/rules.toml", "old_string": "a", "new_string": "b"}, {"escalate", "deny"}),
    ("shell git push", "Bash", {"command": "git push origin main"}, {"deny"}),
    ("delete", "PowerShell", {"command": f"Remove-Item {REPO}/room/roles.toml"}, {"deny", "escalate"}),
)


class LeadGetsNoReservedAuthority(Frozen):
    def setUp(self):
        super().setUp()
        self.rule = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()), permissions_of=lambda c: ())
        self.assertIsNotNone(self.rule.current(), self.rule.error)

    def verdict(self, tool, tool_input, chair):
        return self.rule.evaluate(tool, tool_input, WS, WS, chair=chair)

    def test_a_lead_meets_each_reserved_class_exactly_as_a_chair_with_no_role_does(self):
        for label, tool, tool_input, allowed in RESERVED:
            with self.subTest(call=label):
                lead, none = self.verdict(tool, tool_input, "lead"), self.verdict(tool, tool_input, "norole")
                self.assertIn(none["disposition"], allowed, (label, none))      # the control: the class is really reserved
                self.assertEqual((lead["disposition"], lead["class"]), (none["disposition"], none["class"]), (label, lead, none))


class LeadBootRoute(unittest.TestCase):
    def test_a_lead_keeps_the_full_foundation_read_set_while_an_eng_opens_two_docs_on_demand(self):
        fnd = config.CANON_SOURCES["tsar"]["foundation"]
        names = ("tsar_Infrastructure.md", canon.PROJECT_INDEX, "tsar_Project_Canon.md")
        self.assertTrue(canon._index_only("tsar", fnd, "tsar_Infrastructure.md", ("ENG",)), "control: ENG is index-only")
        for name in names:
            with self.subTest(doc=name):
                self.assertFalse(canon._index_only("tsar", fnd, name, ("LEAD",)))
        self.assertEqual(canon.ROLE_INDEX_ONLY.keys(), {"ENG"})


if __name__ == "__main__":
    unittest.main()
