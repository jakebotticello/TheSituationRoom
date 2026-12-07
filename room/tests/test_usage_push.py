"""oc#44 (cc5 room:11713, oc ruling room:11722, 11736): usage reaches an open page. store.set_usage publishes SSE
`usage` when the value changes and stays quiet when it does not, the way set_reviews does. A page that loaded at boot,
when no chair was seated and usage was an error, gets the real values from the first roster pass without a reload.
Fixture statusline in a temp dir: no chair's real status.json is read here.

    python -m unittest room.tests.test_usage_push
"""
import json
import pathlib
import tempfile
import unittest

from room.store import Store
from room.usage import build_usage

LIMITS = {"five_hour": {"used_percentage": 25, "resets_at": 1790349600},
          "seven_day": {"used_percentage": 71, "resets_at": 1790744400}}


class Push(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.sub = self.store.subscribe()
        self.addCleanup(self.store.unsubscribe, self.sub)

    def drain(self):
        got = []
        while not self.sub.empty():
            got.append(self.sub.get_nowait())
        return got

    def test_a_change_is_published_and_an_unchanged_value_is_not(self):
        self.store.set_usage({"five_hour": 0.25})
        self.assertEqual(self.drain(), [("usage", {"five_hour": 0.25})])
        self.store.set_usage({"five_hour": 0.25})
        self.assertEqual(self.drain(), [], "nothing changed, nothing sent")
        self.store.set_usage({"five_hour": 0.26})
        self.assertEqual(self.drain(), [("usage", {"five_hour": 0.26})])
        self.assertEqual(self.store.state()["usage"], {"five_hour": 0.26}, "/api/state carries the same value")

    def test_a_page_loaded_at_boot_recovers_on_the_first_roster_pass(self):
        """oc room:11736: the boot build_usage (no handles) publishes its error; the first pass with a seated Claude
        chair then publishes the measured windows. Before this, the page kept the boot error until a reload."""
        now = 1790338000
        self.store.set_usage(build_usage())                                 # __main__ at boot: no handles
        boot = self.drain()
        self.assertEqual([name for name, _ in boot], ["usage"])
        self.assertEqual(boot[0][1]["reporters"], [], "oc#54's one shape: nobody reports yet")
        self.assertIn("no room Claude chair is seated", boot[0][1]["absent"]["claude"])

        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "status.json").write_text(
                json.dumps({"rate_limits": LIMITS, "_room_read_at": now}), encoding="utf-8")
            self.store.set_usage(build_usage({"cc5": {"dir": d}}))            # the first roster pass
        live = self.drain()
        self.assertEqual([name for name, _ in live], ["usage"])
        u = live[0][1]
        self.assertEqual([r["id"] for r in u["reporters"]], ["claude"])
        self.assertEqual([w["used_pct"] for w in u["reporters"][0]["windows"]], [25.0, 71.0])
        self.assertNotIn("claude", u["absent"])


if __name__ == "__main__":
    unittest.main()
