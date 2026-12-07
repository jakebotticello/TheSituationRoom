"""room/layout.py: a window's maximized, minimized, dead or duplicate state at save and at restore (QCA room:193883,
Fable room_layout.py 64b68fdc F1-F6, F8). The fake OS is test_layout's; `Win` itself is run against a stub user32."""
import unittest
from unittest.mock import patch

from room import layout
from room.tests.test_layout import PORTRAIT, PRIMARY, SCEPTRE, Base, FakeWin


class SavedAndRestored(Base):
    def test_a_window_the_os_says_is_gone_is_failed_not_placed(self):
        self.save()
        self.win.place = lambda h, r: None if h == 11 else FakeWin.place(self.win, h, r)
        rep = self.restore()
        self.assertIn("room: the window closed or refused the move", rep["failed"])
        self.assertNotIn("room", [p["what"] for p in rep["placed"]])

    def test_a_maximized_window_that_missed_its_monitor_is_not_maximized_and_says_so(self):
        self.win.maximized.add(11)
        self.save()
        self.win.maximized.clear()
        self.win.windows[11]["rect"] = (0, 0, 640, 480)
        self.win.stuck.add(11)                                      # lands on the primary, not on the portrait
        rep = self.restore()
        self.assertNotIn(11, self.win.maximized)
        self.assertEqual(rep["failed"], [f"room: not maximized, it did not land on its monitor {PORTRAIT['id']}"])
        self.assertIs(next(p for p in rep["placed"] if p["what"] == "room")["maximized"], False)

    def test_the_report_carries_what_each_window_is_afterwards(self):
        self.win.maximized.update({11, 21})
        self.save()
        rep = self.restore()
        self.assertEqual({p["what"]: p["maximized"] for p in rep["placed"]},
                         {"room": True, "room-2": False, "/": True, "/web/chair.html?chair=c1": False})
        self.assertEqual(rep["failed"], [])

    def test_a_window_still_maximized_against_the_layout_is_named(self):
        self.save()
        self.win.maximized.add(11)                                  # the fake's place() does not un-maximize
        rep = self.restore()
        self.assertEqual(rep["failed"], ["room: still maximized after placing it"])

    def test_two_entries_in_one_wt_window_are_placed_once(self):
        self.save()
        self.hosts["x9"] = 11                                       # room-2's chair is now in room's window
        rep = self.restore()
        self.assertEqual([p["what"] for p in rep["placed"] if p["what"].startswith("room")], ["room"])
        self.assertEqual(len(rep["moved"]), 1)
        self.assertIn("room-2: its chairs are in a WT window an earlier entry already placed", rep["moved"][0])

    def test_a_window_whose_monitor_changed_mid_save_is_skipped_with_the_reason(self):
        monitor_of = self.win.monitor_of
        self.win.monitor_of = lambda h: "ghost" if h in (11, 22) else monitor_of(h)
        lay = self.save()
        self.assertEqual([w["chairs"] for w in lay["windows"]], [["x9"]])
        self.assertEqual([c["page"] for c in lay["cockpit"]], ["/"])
        self.assertEqual(sum("monitor changed while the layout was being read" in s for s in lay["skipped"]), 2)

    def test_no_primary_monitor_falls_back_to_the_first_and_no_monitor_refuses(self):
        self.save()
        self.win.mons = [dict(m, primary=False) for m in self.win.mons if m["id"] != SCEPTRE["id"]]
        self.assertEqual(len(self.restore()["fallback"]), 2)
        self.win.mons = []
        with self.assertRaises(layout.LayoutError):
            self.restore()

    def test_a_fallback_offset_never_goes_negative(self):
        item = {"name": "w", "monitor": "gone", "at": [-8, -8, 1000, 900]}
        rect, mon = layout._target(item, {PRIMARY["id"]: PRIMARY}, {"fallback": []})
        self.assertEqual((rect, mon), ([0, 0, 1000, 900], PRIMARY["id"]))


class _U:
    """A stub user32 holding one window: showCmd 1 normal, 2 minimized, 3 maximized; `back` = minimized from maximized."""

    def __init__(self, show=1, back=False):
        self.show, self.flags, self.shows = show, 2 if back else 0, []
        self.normal, self.rect = (10, 20, 110, 220), (-8, -8, 1920, 1080)       # the placement's, then GetWindowRect's

    def SetThreadDpiAwarenessContext(self, ctx):
        return 0

    def IsWindow(self, h):
        return h != 0

    def IsIconic(self, h):
        return int(self.show == 2)

    def IsZoomed(self, h):
        return int(self.show == 3)

    def GetWindowPlacement(self, h, ref):
        wp = ref._obj
        wp.showCmd, wp.flags = self.show, self.flags
        r = wp.rcNormalPosition
        r.left, r.top, r.right, r.bottom = self.normal
        return 1

    def GetWindowRect(self, h, ref):
        x, y, w, hh = self.rect
        r = ref._obj
        r.left, r.top, r.right, r.bottom = x, y, x + w, y + hh
        return 1

    def ShowWindow(self, h, cmd):
        self.shows.append(cmd)
        if cmd == layout.SW_RESTORE:
            self.show, self.flags = (3 if self.show == 2 and self.flags else 1), 0

    def SetWindowPos(self, h, z, x, y, w, hh, flags):
        self.rect = (x, y, w, hh)
        return 1


def _win(u):
    win = layout.Win.__new__(layout.Win)
    win.u = u
    return win


class WinReads(unittest.TestCase):
    def test_a_maximized_or_minimized_window_is_read_by_the_rect_it_restores_to(self):
        for show, back in ((3, False), (2, True), (2, False)):
            with self.subTest(show=show, back=back):
                win = _win(_U(show, back))
                self.assertEqual(win.rect(1), (10, 20, 100, 200))
                self.assertEqual(win.zoomed(1), show == 3 or back)

    def test_a_normal_window_is_read_by_its_own_rect(self):
        win = _win(_U(1))
        self.assertEqual((win.rect(1), win.zoomed(1)), ((-8, -8, 1920, 1080), False))

    def test_a_dead_window_has_no_rect(self):
        self.assertIsNone(_win(_U()).rect(0))

    def test_place_brings_a_minimized_from_maximized_window_all_the_way_back(self):
        u = _U(2, back=True)
        with patch.object(layout.time, "sleep"):
            got = _win(u).place(1, (100, 200, 640, 480))
        self.assertEqual((got, u.shows, u.show), ((100, 200, 640, 480), [9, 9], 1))

    def test_place_reports_a_dead_or_refusing_window_as_none(self):
        u = _U()
        u.SetWindowPos = lambda *a: 0
        with patch.object(layout.time, "sleep"):
            self.assertIsNone(_win(u).place(1, (0, 0, 10, 10)))
            self.assertIsNone(_win(_U()).place(0, (0, 0, 10, 10)))


if __name__ == "__main__":
    unittest.main()
