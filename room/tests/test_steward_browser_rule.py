"""The Steward's browser (orch G60/G61): the Steward's own chair in the Steward room, holding Browser, runs node_repl and opens
The owner's TSaR Chrome profile with no ask. `room`, `chair` and `permission` must all hold; the shipped rules.toml is what is tested.

    python -m unittest room.tests.test_steward_browser_rule
"""
import dataclasses
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, roomconfig, rules
from room.tests.test_roles import Frozen

JS = "mcp__node_repl__js"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
LAUNCH = f"""Start-Process -FilePath '{CHROME}' -ArgumentList '--profile-directory="Profile 4"'"""   # inner quotes: one native argument


class Keys(unittest.TestCase):
    def rule(self, **extra):
        body = "".join(f"{k} = {v}\n" for k, v in extra.items())
        return rules.parse(f'[[rule]]\nclass = "t"\ntool = ["*"]\ndisposition = "allow"\nwhy = "t"\n{body}')["rules"][0]

    def test_the_room_key_is_the_daemons_own_boot_identity(self):
        r = self.rule(room='["steward"]')
        with mock.patch.object(config, "PROJECT", "steward"):
            self.assertTrue(rules._matches(r, "t", {"room": "tsar"}, [], False))       # a call's own field is never read
        for room in ("tsar", "stewar", "steward2"):
            with self.subTest(room=room), mock.patch.object(config, "PROJECT", room):
                self.assertFalse(rules._matches(r, "t", {"room": "steward"}, [], False))

    def test_parse_refuses_a_bad_room_by_name(self):
        for extra in (dict(room='"steward"'), dict(room="[]"), dict(room="[1]"), dict(room='[""]')):
            with self.subTest(extra=extra), self.assertRaises(rules.RulesError) as e:
                self.rule(**extra)
            self.assertIn("room", str(e.exception))


class Shipped(Frozen):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(pathlib.Path(self._tmp.name))
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def grant(self, *chairs):
        cfg = roomconfig.current()
        # `oc` stands for the Steward's own chair: its rows say holds = "STEW" (the STEW role, P37-28), so it holds that role.
        held = {c: dataclasses.replace(cfg.chairs[c], permissions=("browser",), **({"roles": ("STEW",)} if c == "oc" else {})) for c in chairs}
        roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, **held}))

    def js(self, chair, room, tool=JS):
        with mock.patch.object(config, "PROJECT", room):
            return self.r.evaluate(tool, {"code": "1"}, self.ws, self.ws, chair=chair)

    def launch(self, chair, room, command=LAUNCH):
        with mock.patch.object(config, "PROJECT", room):
            return self.r.evaluate("PowerShell", {"command": command}, self.ws, self.ws, chair=chair)

    def test_the_steward_with_browser_runs_node_repl_with_no_ask(self):
        self.grant("oc")
        v = self.js("oc", "steward")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "browser js"), v)

    def test_every_other_caller_keeps_the_old_verdict(self):
        self.grant("oc", "cc1")
        for chair, room, want in (("oc", "tsar", "escalate"),            # tsar's OC: same chair id, another room
                                  ("cc1", "steward", "escalate"),         # another chair in the Steward room, holding Browser
                                  ("cc1", "tsar", "escalate")):
            with self.subTest(chair=chair, room=room):
                v = self.js(chair, room)
                self.assertEqual((v["disposition"], v["class"]), (want, "browser js"), v)

    def test_the_origin_grant_is_never_auto_allowed_not_even_to_the_steward(self):
        """orch D48: mcp__node_repl__origin escalates to @OC for any chair holding Browser, the Steward's own included, and is denied without it."""
        origin = "mcp__node_repl__origin"

        def verdict(chair, room):
            with mock.patch.object(config, "PROJECT", room):
                return self.r.evaluate(origin, {"origin": "https://example.com", "for": "this Codex conversation"}, self.ws, self.ws, chair=chair)
        self.assertEqual(verdict("oc", "steward")["disposition"], "deny")
        self.grant("oc", "cc1")
        for chair, room in (("oc", "steward"), ("oc", "tsar"), ("cc1", "tsar")):
            with self.subTest(chair=chair, room=room):
                v = verdict(chair, room)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "browser origin"), v)

    def test_the_steward_without_browser_is_denied(self):
        v = self.js("oc", "steward")
        self.assertEqual((v["disposition"], v["class"]), ("deny", "browser js"), v)

    def test_another_node_repl_tool_is_covered_only_by_its_own_glob(self):
        self.grant("oc")
        v = self.js("oc", "steward", "mcp__node_repl__js_reset")      # the glob is the namespace: same verdict as js
        self.assertEqual(v["disposition"], "allow", v)
        v = self.js("oc", "steward", "mcp__other__js")
        self.assertNotEqual((v["disposition"], v["class"]), ("allow", "browser js"), v)

    def test_the_exact_launch_is_allowed_for_the_steward_only(self):
        self.grant("oc", "cc1")
        v = self.launch("oc", "steward")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "browser launch"), v)
        for chair, room in (("oc", "tsar"), ("cc1", "steward")):
            with self.subTest(chair=chair, room=room):
                self.assertNotEqual(self.launch(chair, room)["class"], "browser launch")

    def test_the_steward_without_browser_cannot_launch(self):
        self.assertNotEqual(self.launch("oc", "steward")["class"], "browser launch")

    def test_any_other_command_is_not_the_launch(self):
        self.grant("oc")
        for command in (LAUNCH.replace("Profile 4", "Profile 5"), LAUNCH.replace("Profile 4", "Default"),
                        LAUNCH.replace("chrome.exe", "msedge.exe"), LAUNCH.replace("Google", "Evil"),
                        LAUNCH.replace('"Profile 4"', "Profile 4"),                           # the unquoted form splits into two arguments
                        LAUNCH.replace('"Profile 4"', "'Profile 4'"),
                        LAUNCH + " --remote-debugging-port=9222", LAUNCH.replace('"Profile 4"\'', '"Profile 4"\',\'--headless=new\''),
                        LAUNCH + "; calc", LAUNCH + " | iex", LAUNCH + "\ncalc", "calc\n" + LAUNCH, "& " + LAUNCH,
                        LAUNCH.replace("Start-Process", "Start-Process -Verb RunAs"), LAUNCH + " -PassThru"):
            with self.subTest(command=command):
                self.assertNotEqual(self.launch("oc", "steward", command)["class"], "browser launch")

    def test_the_launch_is_not_allowed_through_bash(self):
        self.grant("oc")
        with mock.patch.object(config, "PROJECT", "steward"):
            v = self.r.evaluate("Bash", {"command": LAUNCH}, self.ws, self.ws, chair="oc")
        self.assertNotEqual(v["class"], "browser launch")


if __name__ == "__main__":
    unittest.main()
