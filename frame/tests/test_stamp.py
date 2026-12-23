"""P54-50: FrameApi.stamp, the one way a page writes a switch timing line to frame.log. Bounded: a single printable line that starts
with `switch` and fits STAMP_MAX; anything else is refused whole, never cut or logged.

    frame\\.venv\\Scripts\\python -m unittest frame.tests.test_stamp
"""
import unittest

from frame import host


class Stamp(unittest.TestCase):
    def setUp(self):
        self.api = host.FrameApi(None)

    def test_a_switch_line_reaches_frame_log_verbatim(self):
        line = "switch room=tsar sw=steward-tsar-1766291000000 t0=1766291000123 html=40 content=2100 view=dashboard"
        with self.assertLogs("frame", "INFO") as seen:
            self.assertTrue(self.api.stamp(line))
        self.assertEqual(seen.records[0].getMessage(), line)

    def test_a_line_at_the_cap_passes_and_one_over_is_refused_whole(self):
        edge = "switch " + "x" * (host.STAMP_MAX - len("switch "))
        with self.assertLogs("frame", "INFO") as seen:
            self.assertTrue(self.api.stamp(edge))
            self.assertFalse(self.api.stamp(edge + "x"))
        self.assertEqual([r.getMessage() for r in seen.records], [edge])

    def test_anything_else_is_refused_and_nothing_is_logged(self):
        for bad in ("popout http://x/", " switch a", "Switch a", "switch a\nINFO forged line", "switch a\r", "switch a\x00", 7, None, b"switch a", ["switch"]):
            with self.assertNoLogs("frame", "INFO"):
                self.assertFalse(self.api.stamp(bad), repr(bad))


if __name__ == "__main__":
    unittest.main()
