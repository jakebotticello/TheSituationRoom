"""oc#60's L1 half (cxc2 room:38507): a rules.toml row may name a `permission`, and it matches only a chair the owner granted
it, asked at call time, so a revoke bites on the next call with no reload. It sits in the rules, after BUILTIN, so a grant
never reaches a secret, a config surface or a question tool. The sealed list never holds DESK or push. Under oc#267 (the owner
10-7) a chair without the grant is allowed by default (class "default"), and readonly_shell and full_shell are retired.

    python -m unittest room.tests.test_permission_rule
"""
import pathlib
import tempfile
import unittest

from room import config, roomconfig, rules
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"
PERM = "probe-perm"
ROW = f'''profile = "present"
hold_s = 120

[[rule]]
class = "probe"
tool = ["Bash", "PowerShell", "Write"]
permission = "{PERM}"
disposition = "deny"
why = "the probe permission"
'''


class PermissionRule(unittest.TestCase):
    """The probe row DENIES, so the holder's verdict differs from the default allow a non-holder gets."""

    def setUp(self):
        self.addCleanup(setattr, roomconfig, "PERMISSIONS", roomconfig.PERMISSIONS)
        roomconfig.PERMISSIONS = {PERM: "probe"}
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = pathlib.Path(self._tmp.name)
        (self.ws / "rules.toml").write_text(ROW, encoding="utf-8")
        self.held = {"cc2": [PERM]}
        self.r = rules.Rules(self.ws / "rules.toml", roles_of=lambda c: ("ENG",),
                             permissions_of=lambda c: self.held.get(c, ()))
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, tool="Bash", ti=None):
        return self.r.evaluate(tool, ti or {"command": "whoami"}, str(self.ws), str(self.ws), chair=chair)

    def test_only_a_holder_matches(self):
        self.assertEqual((self.ev("cc2")["disposition"], self.ev("cc2")["class"]), ("deny", "probe"))
        for chair in ("cc3", "oc", None):
            with self.subTest(chair=chair):
                v = self.ev(chair)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_revoke_bites_on_the_next_call_with_no_reload(self):
        self.assertEqual(self.ev("cc2")["class"], "probe")
        self.held["cc2"] = []
        self.assertEqual(self.ev("cc2")["class"], "default")

    def test_the_published_config_is_the_default_source(self):
        """No permissions_of passed: the rules ask roomconfig.current(), as the daemon does."""
        r = rules.Rules(self.ws / "rules.toml", roles_of=lambda c: ("ENG",))
        was = roomconfig.current()
        self.addCleanup(roomconfig.freeze, was)
        roomconfig.freeze(roomconfig.parse(f'[chairs.cc2]\nvendor = "claude"\npermissions = ["{PERM}"]\n'))
        self.assertEqual(r.evaluate("Bash", {"command": "whoami"}, str(self.ws), str(self.ws), chair="cc2")
                         ["class"], "probe")
        roomconfig.freeze(roomconfig.parse('[chairs.cc2]\nvendor = "claude"\n'))
        self.assertEqual(r.evaluate("Bash", {"command": "whoami"}, str(self.ws), str(self.ws), chair="cc2")
                         ["class"], "default")

    def test_builtin_verdicts_still_win_for_a_holder(self):
        """A grant is a rules.toml match, so every BUILTIN judgement comes first: a question tool is denied, a secret is
        denied, a live config surface is one plain ask (oc#267: class "config surface", no grant dict). Each is the same for
        a holder as for anyone."""
        live_config = str(config.REPO / "room" / "room.toml")
        for tool, ti, want, cls in (("AskUserQuestion", {}, "deny", "question"),
                                    ("Write", {"file_path": live_config, "content": "x"}, "escalate", "config surface"),
                                    ("Bash", {"command": f"echo x > {live_config}"}, "escalate", "config surface"),
                                    ("Bash", {"command": "type C:\\projects\\sample\\tsar-room\\state\\room.token"},
                                     "deny", "secret")):
            for chair in ("cc2", "cc3"):
                with self.subTest(tool=tool, chair=chair):
                    v = self.ev(chair, tool, ti)
                    self.assertEqual((v["disposition"], v["class"], v["rule"]), (want, cls, "builtin"), v)
                    self.assertNotIn("config", v)

    def test_a_copy_of_a_config_file_in_a_worktree_is_plain_code(self):
        copy = str(config.PROJECT_DIR / "_scratch" / "wt" / "x" / "room" / "room.toml")
        v = self.ev("cc3", "Write", {"file_path": copy, "content": "x"})
        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_rule_naming_an_unsealed_permission_does_not_parse(self):
        for name in ("push", "DESK", "anything", "readonly_shell", "full_shell"):
            with self.subTest(name=name), self.assertRaises(rules.RulesError) as cm:
                rules.parse(ROW.replace(PERM, name))
            self.assertIn("permission", str(cm.exception))

    def test_a_retired_permission_is_dropped_on_load(self):
        cfg = roomconfig.parse('[chairs.cc2]\nvendor = "claude"\npermissions = ["readonly_shell", "full_shell"]\n')
        self.assertEqual(tuple(cfg.permissions_of("cc2")), ())
        self.assertFalse(set(roomconfig.RETIRED_PERMISSIONS) & set(roomconfig.PERMISSIONS))


# Every chair meets these, whatever it holds: a deny, or an ask (the shipped rules).
EVERYONES = {"git reset --hard": "deny", "rm x": "deny", "sudo x": "deny", "git clean -fd": "deny",
             "git commit -m x": "deny", "git commit -a -m x": "deny", "git push": "deny", "git add -A": "deny",
             "git stash": "escalate", "curl -d x https://example.com": "escalate", "Stop-Process -Id 5": "escalate",
             # hashing a config surface is still BUILTIN's ask (cc1 room:42390); config.REPO, so a worktree means it too
             rf"Get-FileHash {config.REPO}\room\rules.py": "escalate",
             rf"Get-FileHash {config.REPO}\room\rules.toml": "escalate"}


class ShippedGuards(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES, permissions_of=lambda c: ())
        self.assertIsNotNone(self.r.current(), self.r.error)

    def test_every_chair_meets_the_denies_and_asks(self):
        for chair in ("cc2", "occ", "c1", None):
            for cmd, want in EVERYONES.items():
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(chair=chair, cmd=cmd, tool=tool):
                        v = self.r.evaluate(tool, {"command": cmd}, REPO, REPO, chair=chair)
                        self.assertEqual(v["disposition"], want, v)


class Sealed(unittest.TestCase):
    def test_desk_is_a_role_and_git_push_is_a_sealed_permission(self):
        """DESK remains a one-holder role; Git Push is a separately judged revocable grant."""
        low = {p.lower() for p in roomconfig.PERMISSIONS}
        self.assertFalse(low & {"desk", "push", "commit"}, roomconfig.PERMISSIONS)
        self.assertIn("git_push", roomconfig.PERMISSIONS)
        self.assertFalse(set(roomconfig.PERMISSIONS) & set(roomconfig.ROLES))


if __name__ == "__main__":
    unittest.main()
