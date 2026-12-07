"""frame/geometry.py's pure half: where a saved window comes back, on the monitor sets this box has and the ones it
could have after an unplug or a scale change. No window, no Win32.

    frame\\.venv\\Scripts\\python -m unittest discover -s frame/tests -t .
"""
import pathlib
import tempfile
import unittest

from frame import geometry as g

# This box on 2026-09-23 (the §14.2 probe): four monitors, one at 144 DPI to the left of the primary.
PRIMARY = {"device": r"\\.\DISPLAY2", "rect": (0, 0, 3840, 1080), "work": (0, 0, 3840, 1032), "primary": True}
TALL = {"device": r"\\.\DISPLAY3", "rect": (3840, -1315, 4920, 1245), "work": (3840, -1315, 4920, 1245), "primary": False}
SIDE = {"device": r"\\.\DISPLAY1", "rect": (4920, -963, 6840, 117), "work": (4920, -963, 6840, 117), "primary": False}
LEFT = {"device": r"\\.\DISPLAY4", "rect": (-3440, -370, 0, 1070), "work": (-3440, -370, 0, 1070), "primary": False}
DESK = [PRIMARY, TALL, SIDE, LEFT]
WORKS = [m["work"] for m in DESK]


def inside(rect, area):
    return area[0] <= rect[0] and area[1] <= rect[1] and rect[2] <= area[2] and rect[3] <= area[3]


class Clamp(unittest.TestCase):
    def test_a_rect_already_inside_a_work_area_is_untouched(self):
        r = (100, 100, 1300, 900)
        self.assertEqual(g.clamp(r, WORKS), r)

    def test_a_rect_hanging_off_the_right_edge_slides_back_at_the_same_size(self):
        got = g.clamp((3500, 100, 4300, 700), [PRIMARY["work"]])
        self.assertEqual(got, (3040, 100, 3840, 700))

    def test_a_rect_under_the_taskbar_comes_up_into_the_work_area(self):
        got = g.clamp((100, 900, 900, 1080), [PRIMARY["work"]])
        self.assertTrue(inside(got, PRIMARY["work"]), got)
        self.assertEqual(got[2] - got[0], 800)

    def test_the_monitor_it_was_on_was_unplugged_so_it_lands_on_the_nearest_one_there(self):
        on_left = (-3000, 0, -1800, 800)                   # was on DISPLAY4
        got = g.clamp(on_left, [PRIMARY["work"], TALL["work"], SIDE["work"]])
        self.assertTrue(inside(got, PRIMARY["work"]), got)   # the primary is the nearest to the left
        self.assertEqual((got[2] - got[0], got[3] - got[1]), (1200, 800))

    def test_bigger_than_the_work_area_shrinks_to_fit(self):
        got = g.clamp((-100, -100, 5000, 2000), [PRIMARY["work"]])
        self.assertEqual(got, PRIMARY["work"])

    def test_a_scale_change_that_shrinks_the_work_area_pulls_it_back_inside(self):
        # 144 DPI -> the same monitor reported smaller after a resolution drop: the window must still fit.
        shrunk = (-2560, -370, 0, 1070)
        got = g.clamp((-3300, 0, -300, 1000), [shrunk, PRIMARY["work"]])
        self.assertTrue(inside(got, shrunk), got)

    def test_a_tiny_or_corrupt_size_comes_back_usable(self):
        got = g.clamp((10, 10, 12, 11), [PRIMARY["work"]])
        self.assertEqual((got[2] - got[0], got[3] - got[1]), (g.MIN_W, g.MIN_H))

    def test_far_off_every_monitor_still_lands_inside_one(self):
        got = g.clamp((-50000, -50000, -49000, -49400), WORKS)
        self.assertTrue(any(inside(got, w) for w in WORKS), got)


class Choose(unittest.TestCase):
    def test_first_launch_is_centred_on_the_primary(self):
        rect, maximized = g.choose({}, DESK)
        self.assertFalse(maximized)
        self.assertTrue(inside(rect, PRIMARY["work"]), rect)

    def test_the_same_desk_gets_its_own_entry_back_exactly(self):
        saved = g.remember({}, DESK, (-3000, 0, -1800, 800), True)
        self.assertEqual(g.choose(saved, DESK), ((-3000, 0, -1800, 800), True))

    def test_a_different_desk_uses_the_last_entry_clamped(self):
        saved = g.remember({}, DESK, (-3000, 0, -1800, 800), False)
        rect, _ = g.choose(saved, [PRIMARY, TALL])
        self.assertTrue(inside(rect, PRIMARY["work"]), rect)

    def test_each_desk_keeps_its_own_placement(self):
        saved = g.remember({}, DESK, (100, 100, 900, 700), False)
        saved = g.remember(saved, [PRIMARY], (200, 200, 1000, 800), False)
        self.assertEqual(g.choose(saved, DESK)[0], (100, 100, 900, 700))
        self.assertEqual(g.choose(saved, [PRIMARY])[0], (200, 200, 1000, 800))

    def test_the_key_does_not_depend_on_enumeration_order(self):
        self.assertEqual(g.key_of(DESK), g.key_of(list(reversed(DESK))))


class File(unittest.TestCase):
    def test_round_trip_and_a_corrupt_file_is_kept_aside_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "geometry.json"
            self.assertEqual(g.load(p), {})
            g.save(p, g.remember({}, DESK, (1, 2, 3, 4), False))
            self.assertEqual(g.load(p)["last"]["rect"], [1, 2, 3, 4])
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(g.load(p), {})
            self.assertTrue((pathlib.Path(d) / "geometry.corrupt.json").exists())


if __name__ == "__main__":
    unittest.main()
