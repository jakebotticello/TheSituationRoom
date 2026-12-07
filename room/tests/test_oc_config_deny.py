"""oc#267 (REV room:286076 B): an OC-origin call that changes a live config surface is denied by the rules themselves, so
no second reachable OC turns the asker into the one who executes it. oc#300: the one exception is the owner's "configs"
permission, for a direct single-path edit of a Claude or Codex config."""

import os
import unittest

from room import config, rules
from room.tests.test_roles import Frozen

WS = r"C:\projects\sample\tsar\_scratch\wt\ws"
HOME_CONFIG = os.path.join(os.path.expanduser("~"), ".claude", "CLAUDE.md")
CODEX_CONFIG = os.path.join(os.path.expanduser("~"), ".codex", "config.toml")
VENDOR_GIT_CONFIG = os.path.join(os.path.expanduser("~"), ".codex", ".git", "config")
LIVE_RULES =str(config.REPO / "room" / "rules.toml")


class OcConfigDeny(Frozen):
    def setUp(self):
        super().setUp()
        self.roles = {"oc1": ("OC",), "eng": ("ENG",)}
        self.perms = ("configs", "edit_skills")
        self.rule = rules.Rules(config.RULES, roles_of=lambda c: self.roles.get(c, ()),
                                permissions_of=lambda c: self.perms)
        self.assertIsNotNone(self.rule.current(), self.rule.error)

    def verdict(self, chair, tool, **tool_input):
        return self.rule.evaluate(tool, tool_input, WS, WS, chair=chair)

    def test_an_oc_chair_holding_configs_may_edit_one_vendor_config_directly(self):
        """oc#300: The owner's "configs" tick reaches OC for the vendor-config allow and nothing else."""
        v = self.verdict("oc1", "Edit", file_path=CODEX_CONFIG, old_string="a", new_string="b")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "configs"), v)
        v = self.verdict("oc1", "Edit", file_path=HOME_CONFIG, old_string="a", new_string="b")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "configs"), v)

    def test_an_oc_chair_without_configs_is_denied_the_same_edit(self):
        self.perms = ("edit_skills",)
        v = self.verdict("oc1", "Edit", file_path=CODEX_CONFIG, old_string="a", new_string="b")
        self.assertEqual((v["disposition"], v["class"]), ("deny", "config surface"), v)

    def test_an_oc_chair_holding_configs_is_still_denied_everything_else_on_a_config_surface(self):
        skill = os.path.join(os.path.expanduser("~"), ".claude", "skills", "x", "SKILL.md")
        for name, tool, tool_input in (
                ("room meta", "Write", {"file_path": LIVE_RULES, "content": "x"}),
                ("skills", "Edit", {"file_path": skill, "old_string": "a", "new_string": "b"}),
                ("git config under a vendor dir", "Edit", {"file_path": VENDOR_GIT_CONFIG, "old_string": "a",
                                                           "new_string": "b"}),
                ("two paths", "Edit", {"file_path": CODEX_CONFIG, "path": HOME_CONFIG, "old_string": "a",
                                       "new_string": "b"}),
                ("shell write", "Bash", {"command": f"echo x > {CODEX_CONFIG}"}),
                ("git config", "Bash", {"command": "git config core.sshCommand evil"})):
            with self.subTest(name=name):
                v = self.verdict("oc1", tool, **tool_input)
                self.assertEqual((v["disposition"], v["class"]), ("deny", "config surface"), v)

    def test_the_same_write_from_an_engineer_with_the_permission_still_goes_through(self):
        v = self.verdict("eng", "Edit", file_path=HOME_CONFIG, old_string="a", new_string="b")
        self.assertEqual(v["disposition"], "allow", v)
        v = self.verdict("eng", "Edit", file_path=VENDOR_GIT_CONFIG, old_string="a", new_string="b")
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"), v)
        v = self.verdict("eng", "Write", file_path=LIVE_RULES, content="x")
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"), v)


if __name__ == "__main__":
    unittest.main()
