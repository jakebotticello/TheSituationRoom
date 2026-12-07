"""oc#263: one stale/invalid-window policy (context.limits_with_window) for display, watch and hard stop.

    python -m unittest room.tests.test_ctx_window_age
"""
import datetime
import time
import unittest

from room import context
from room.tests.test_ctx_limits import CEILINGS, ENG, WINDOW


def ctx(age_s, now):
    read = datetime.datetime.fromtimestamp(now - age_s, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return {"window": WINDOW, "read_at": read}


class Stale(unittest.TestCase):
    def test_a_fresh_window_lowers_the_limits(self):
        now = time.time()
        self.assertEqual(context.limits_with_window(ENG, "codex", ctx(5, now), now)[0], CEILINGS)

    def test_stale_missing_or_garbled_keeps_configured_and_says_why(self):
        now = time.time()
        for c in (ctx(context.WINDOW_FRESH_S + 1, now), {"window": WINDOW}, {"window": WINDOW, "read_at": "soon"}):
            got, basis = context.limits_with_window(ENG, "codex", c, now)
            self.assertEqual(got, ENG)
            self.assertIn("stale", basis["reason"])

    def test_claude_ignores_the_window(self):
        now = time.time()
        self.assertEqual(context.limits_with_window(ENG, "claude", ctx(5, now), now)[0], ENG)


if __name__ == "__main__":
    unittest.main()
