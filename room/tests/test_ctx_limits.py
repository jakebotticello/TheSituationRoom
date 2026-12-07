"""oc#263: a Codex seat's limits are lowered to its reported window (70/80/85%), by one calculation.

    python -m unittest room.tests.test_ctx_limits
"""
import unittest
from unittest import mock

from room import config, context, roomconfig

WINDOW = 258_400
CEILINGS = {"seam": 180_880, "handoff": 206_720, "hard": 219_640}
ENG = roomconfig.default_limits()["ENG"]


class Effective(unittest.TestCase):
    def test_context_alias_uses_lookup_limits_without_changing_display_role(self):
        with mock.patch.object(context, "context_of", return_value={"used": 1}), \
                mock.patch.object(roomconfig, "current", return_value=roomconfig.RoomConfig()):
            [row] = context.annotate([{"role": "engi", "vendor": "claude", "session_id": "test"}], now=1)
        self.assertEqual((row["role"], row["context"]["seam"], row["context"]["limit"]), ("engi", 350_000, 450_000))

    def test_codex_takes_the_lower_of_configured_and_the_window_ceiling(self):
        got, basis = roomconfig.effective_limits(ENG, "codex", WINDOW)
        self.assertEqual(got, CEILINGS)
        self.assertEqual(basis, {"source": "window", "window": WINDOW, "reason": None})

    def test_a_limit_already_under_the_ceiling_is_kept(self):
        low = {"seam": 100_000, "handoff": 150_000, "hard": 200_000}
        got, basis = roomconfig.effective_limits(low, "codex", WINDOW)
        self.assertEqual((got, basis["source"]), (low, "configured"))

    def test_claude_is_unchanged(self):
        self.assertEqual(roomconfig.effective_limits(ENG, "claude", WINDOW)[0], ENG)

    def test_only_a_positive_int_window_counts_and_the_reason_is_named(self):
        for bad in (None, 0, -5, True, 258400.0, "258400"):
            with self.subTest(window=bad):
                got, basis = roomconfig.effective_limits(ENG, "codex", bad)
                self.assertEqual((got, basis["window"]), (ENG, None))
                self.assertIn("no usable context window", basis["reason"])


if __name__ == "__main__":
    unittest.main()
