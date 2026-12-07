"""roles.toml has the existing live-config fence; a worktree copy is code."""
import pathlib
import tempfile
import unittest

from room import config, rules


class RoleProtection(unittest.TestCase):
    def test_all_write_paths_match_the_existing_config_fence(self):
        with tempfile.TemporaryDirectory() as tmp:
            judge = rules.Rules(config.RULES, roles_of=lambda _: ("ENG",))
            workspace = str(pathlib.Path(tmp))
            live = config.REPO / "room" / "roles.toml"
            for tool, payload in [
                ("Write", {"file_path":str(live),"content":"bad"}),
                ("Edit", {"file_path":str(live),"old_string":"old","new_string":"bad"}),
                ("MultiEdit", {"file_path":str(live),"edits":[]}),
                ("PowerShell", {"command":f"Set-Content {live.as_posix()} bad"}),
                ("mcp__files__write", {"file_path":str(live),"content":"bad"})
            ]:
                with self.subTest(tool=tool):
                    result = judge.evaluate(tool,payload,workspace,workspace,chair="eng")
                    self.assertEqual((result["disposition"],result["class"]),("escalate","config surface"))

    def test_worktree_write_and_live_read_stay_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            judge = rules.Rules(config.RULES,roles_of=lambda _: ("ENG",))
            workspace = str(pathlib.Path(tmp))
            copy = pathlib.Path(tmp) / "room" / "roles.toml"
            self.assertEqual(judge.evaluate("Write",{"file_path":str(copy),"content":"new"},
                workspace,workspace,chair="eng")["disposition"],"allow")
            live = config.REPO / "room" / "roles.toml"
            self.assertEqual(judge.evaluate("Read",{"file_path":str(live)},
                workspace,workspace,chair="eng")["disposition"],"allow")


if __name__ == "__main__":
    unittest.main()
