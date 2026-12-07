"""Claude in Chrome acts in the owner's own Chrome: Browser holders ask OC; nonholders are denied.
Nothing in the namespace is allowed by rule. The `chair` and `origin` match keys stay tested here.

    python -m unittest room.tests.test_browser_rule
"""
import dataclasses
import pathlib
import tempfile
import unittest

from room import config, roomconfig, rules
from room.tests.test_roles import Frozen

B = "mcp__claude-in-chrome__"
COCKPIT = "http://127.0.0.1:8787/"
TAB = {"tabId": 75723419}
READS = ("read_page", "get_page_text", "find", "read_console_messages", "read_network_requests", "tabs_context_mcp")


class Keys(unittest.TestCase):
    def rule(self, **extra):
        body = "".join(f"{k} = {v}\n" for k, v in extra.items())
        return rules.parse(f'[[rule]]\nclass = "t"\ntool = ["*"]\ndisposition = "allow"\nwhy = "t"\n{body}')["rules"][0]

    def test_origin_is_scheme_host_and_port(self):
        self.assertEqual(rules.origin_of("http://127.0.0.1:8787/"), ("http", "127.0.0.1", 8787))
        self.assertEqual(rules.origin_of("HTTP://LOCALHOST/x?y"), ("http", "localhost", 80))
        self.assertEqual(rules.origin_of("https://example.com"), ("https", "example.com", 443))
        for bad in ("http://127.0.0.1:8787@elsewhere.test/", "http://u:p@127.0.0.1:8787/", "127.0.0.1:8787", "",
                    "http://127.0.0.1:notaport/", "javascript:alert(1)"):
            with self.subTest(url=bad):
                self.assertIsNone(rules.origin_of(bad))

    def test_the_origin_key_tests_the_calls_own_url(self):
        r = self.rule(origin=f'"{COCKPIT}"')
        m = lambda ti: rules._matches(r, "t", ti, [], False)
        self.assertTrue(m({"url": COCKPIT}))
        self.assertTrue(m({"url": "http://127.0.0.1:8787/api/state"}))       # same origin, another path
        for url in ("http://127.0.0.1:8788/", "https://127.0.0.1:8787/", "http://localhost:8787/",
                    "http://127.0.0.1:8787@elsewhere.test/", "http://evil.test/?u=http://127.0.0.1:8787/"):
            with self.subTest(url=url):
                self.assertFalse(m({"url": url}))
        self.assertFalse(m(TAB))                                             # no url: never a match

    def test_the_chair_key_is_exact(self):
        r = self.rule(chair='["c1"]')
        self.assertTrue(rules._matches(r, "t", {}, [], False, chair="c1"))
        for chair in ("c10", "C1", "x1", None):
            with self.subTest(chair=chair):
                self.assertFalse(rules._matches(r, "t", {}, [], False, chair=chair))

    def test_parse_refuses_a_bad_key_by_name(self):
        for extra, word in ((dict(chair='"c1"'), "chair"), (dict(chair="[]"), "chair"), (dict(chair="[1]"), "chair"),
                            (dict(origin='"127.0.0.1:8787"'), "origin"), (dict(origin="8787"), "origin"),
                            (dict(origin='"http://u@127.0.0.1:8787/"'), "origin")):
            with self.subTest(extra=extra), self.assertRaises(rules.RulesError) as e:
                self.rule(**extra)
            self.assertIn(word, str(e.exception))


class ShippedStanza(Frozen):
    """The shipped rules.toml, not a copy."""
    CHAIRS = ("c1", "x1", "oc", "cc1", "cc2", "occ", "cxc", "cxw", None)
    CALLS = (("navigate", {"url": COCKPIT, **TAB}), ("navigate", {"url": "https://mail.google.com/", **TAB}),
             *((tool, TAB) for tool in READS),
             ("computer", {"action": "screenshot", **TAB}), ("computer", {"action": "left_click", **TAB}), ("computer", {"action": "scroll", **TAB}),
             ("javascript_tool", {"text": "1", **TAB}), ("tabs_close_mcp", TAB), ("form_input", TAB),
             ("tabs_create_mcp", {}))

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(pathlib.Path(self._tmp.name))
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, tool, ti):
        return self.r.evaluate(B + tool, ti, self.ws, self.ws, chair=chair)

    def test_every_browser_call_requires_the_browser_grant(self):
        for chair in self.CHAIRS:
            for tool, ti in self.CALLS:
                with self.subTest(chair=chair, tool=tool, ti=ti):
                    v = self.ev(chair, tool, ti)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "browser"), v)
        cfg = roomconfig.current()
        holder = dataclasses.replace(cfg.chairs["cc1"], permissions=("browser",))
        roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, "cc1": holder}))
        for tool, ti in self.CALLS:
            with self.subTest(chair="cc1", tool=tool, ti=ti):
                v = self.ev("cc1", tool, ti)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "browser"), v)    # acting included (oc#273)

    def test_a_holder_of_any_role_is_allowed_including_oc(self):
        cfg = roomconfig.current()
        for chair in ("oc", "cc2", "cxc"):
            holder = dataclasses.replace(cfg.chairs[chair], permissions=("browser",))
            roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, chair: holder}))
            for tool, ti in self.CALLS:
                with self.subTest(chair=chair, tool=tool):
                    v = self.ev(chair, tool, ti)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "browser"), v)
            v = self.r.evaluate("mcp__chrome-devtools__click", {"uid": "1"}, self.ws, self.ws, chair=chair)
            self.assertEqual(v["disposition"], "allow", v)         # the other namespace, a click

    def test_node_repl_js_is_denied_without_browser_and_escalated_never_allowed_with_it(self):
        """orch#228 route A: `js` is arbitrary Node, so the held Browser permission asks @OC with the code and never allows."""
        call = lambda chair, tool="mcp__node_repl__js": self.r.evaluate(tool, {"code": "1"}, self.ws, self.ws, chair=chair)
        for chair in self.CHAIRS:
            with self.subTest(chair=chair):
                v = call(chair)
                self.assertEqual((v["disposition"], v["class"]), ("deny", "browser js"), v)
        cfg = roomconfig.current()
        for chair in ("cc1", "oc", "cxc"):
            holder = dataclasses.replace(cfg.chairs[chair], permissions=("browser",))
            roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, chair: holder}))
            for tool in ("mcp__node_repl__js", "mcp__node_repl__js_reset"):
                with self.subTest(chair=chair, tool=tool):
                    v = call(chair, tool)
                    self.assertEqual((v["disposition"], v["class"]), ("escalate", "browser js"), v)
        # the Chrome namespaces are untouched: a holder is still allowed there
        v = self.ev("cxc", "tabs_context_mcp", TAB)                              # cxc is the holder frozen last
        self.assertEqual((v["disposition"], v["class"]), ("allow", "browser"), v)

    def test_the_phase_4_walker_grant_is_gone(self):
        v = self.ev("c1", "navigate", {"url": COCKPIT, **TAB})
        self.assertNotEqual(v["class"], "walker browser")
        self.assertFalse(any(r["class"] == "walker browser" for r in self.r.current()["rules"]))


if __name__ == "__main__":
    unittest.main()
