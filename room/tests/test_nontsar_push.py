"""A non-tsar room's Desk keeps git_push in its seat registry, but shell pushes always require the broker.
The room boots as the website daemon does (load_config's non-tsar chair swap, then seatreg.boot over that room's
seats.json), the grant is written by the seat tool's own `permission` op, and the judge is asked as `desk`.

    python -m unittest room.tests.test_nontsar_push
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import __main__ as daemon
from room import config, roomconfig, rules, seatreg

TOML = '''
[chairs.oc]
vendor = "claude"
roles = ["OC"]
'''
PUSH = "git push --no-follow-tags origin HEAD:refs/heads/main"


class NonTsarPush(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.ws = self.tmp / "website"
        self.ws.mkdir()
        self.toml = self.tmp / "room.toml"
        self.toml.write_text(TOML, encoding="utf-8")
        self.seats = self.tmp / "state" / "seats.json"
        self.seats.parent.mkdir()
        # The registry as the website room had it: oc and a desk that holds only use_disk.
        desk = roomconfig.Chair("claude", str(self.ws), ("DESK",), permissions=("use_disk",))
        oc = roomconfig.parse_chair("oc", {"vendor": "claude", "roles": ["OC"]})
        self.seats.write_text(json.dumps({"chairs": {"oc": roomconfig.chair_row(oc),
                                                     "desk": roomconfig.chair_row(desk)}}), encoding="utf-8")
        for name, value in (("PROJECT", "website"), ("PROJECT_DIR", self.ws), ("BRIDGE_ENABLED", config.BRIDGE_ENABLED),
                            ("ROLE_LIMITS", self.tmp / "state" / "role_limits.json")):
            self.addCleanup(setattr, config, name, getattr(config, name))
            setattr(config, name, value)
        self.addCleanup(roomconfig.freeze, roomconfig.current())

    def boot(self):
        """What the daemon does at start: load_config (publishes), then load_seats over this room's registry."""
        cfg, _ = daemon.load_seats(daemon.load_config(str(self.toml)), self.seats)
        return cfg

    def verdict(self, command=PUSH, chair="desk"):
        judge = rules.Rules(config.RULES)
        self.assertIsNotNone(judge.current(), judge.error)
        return judge.evaluate("Bash", {"command": command}, str(self.ws), str(self.ws), chair=chair)

    def grant(self):
        seats = seatreg.Seats(None, {}, lambda name, chair: ("adapter", name), lambda name, chair: None,
                              lambda to, body, meta: {"id": "room:1"}, errors=lambda *a: None, path=self.seats)
        seats.apply("jake", "permission", {"name": "desk", "permission": "git_push", "enabled": True})

    def test_the_granted_shell_push_is_denied_from_every_spelling_of_the_workspace_cwd(self):
        self.boot()
        self.grant()
        judge = rules.Rules(config.RULES)
        ws = str(self.ws)
        spellings = {"posix slashes": self.ws.as_posix(), "trailing sep": ws + "\\", "upper": ws.upper(),
                     "lower": ws.lower()}
        for label, cwd in spellings.items():
            with self.subTest(cwd=label):
                v = judge.evaluate("Bash", {"command": PUSH}, cwd, ws, chair="desk")
                self.assertEqual(v["disposition"], "deny", (cwd, v))
                self.assertIn("mcp__room__push", v["why"])
        # Even another cwd cannot select a direct push path.
        v = judge.evaluate("Bash", {"command": PUSH}, "/" + ws[0].lower() + ws[2:].replace("\\", "/"), ws, chair="desk")
        self.assertEqual((v["disposition"], v["why"]), ("deny", rules.PUSH_FORM_WHY))

    def test_the_boot_swap_leaves_the_registrys_desk_in_place(self):
        cfg = self.boot()
        self.assertEqual((cfg.roles_of("desk"), cfg.permissions_of("desk")), (("DESK",), ("use_disk",)))

    def test_a_seat_tool_grant_never_enables_shell_push_live_or_after_a_reboot(self):
        self.boot()
        self.assertNotEqual(self.verdict()["disposition"], "allow")          # control: no grant yet, the push is refused
        self.grant()
        self.assertEqual(roomconfig.current().permissions_of("desk"), ("use_disk", "git_push"))
        live = self.verdict()
        self.assertEqual(live["disposition"], "deny", live)
        self.assertIn("mcp__room__push", live["why"])
        self.boot()                                                          # the registry written by the tool, read back
        self.assertEqual(roomconfig.current().permissions_of("desk"), ("use_disk", "git_push"))
        again = self.verdict()
        self.assertEqual(again["disposition"], "deny", again)
        self.assertIn("mcp__room__push", again["why"])


if __name__ == "__main__":
    unittest.main()
