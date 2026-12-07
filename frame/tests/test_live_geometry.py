"""frame/host.py saves its geometry as it changes, not only at Quit: at the end of a move or resize by hand, and on a
maximize or restore; never on a minimize (oc _648). No window: the state readback and the save are stubbed.

    frame\\.venv\\Scripts\\python -m unittest discover -s frame/tests -t .
"""
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from frame import host


class LiveSave(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        args = types.SimpleNamespace(url="http://127.0.0.1:1/", smoke=False, hotkey="Ctrl+Alt+R")
        self.frame = host.Frame(args, pathlib.Path(d.name))
        self.saves = 0

        def save():
            self.saves += 1
        self.frame.save_geometry = save

    def go(self, *states):
        """The window passes through `states`, one WM_SIZE each; returns how many saves that made."""
        for s in states:
            with mock.patch.object(self.frame, "window_state", return_value=s):
                self.frame.on_size_changed()
        return self.saves

    def test_a_maximize_is_saved_as_it_happens(self):
        self.frame.win_state = "normal"
        self.assertEqual(self.go("maximized"), 1)

    def test_a_restore_is_saved(self):
        self.frame.win_state = "maximized"
        self.assertEqual(self.go("normal"), 1)

    def test_a_minimize_is_not_saved_so_a_maximized_window_keeps_its_maximize(self):
        self.frame.win_state = "maximized"
        self.assertEqual(self.go("minimized"), 0)

    def test_back_from_minimized_is_saved(self):
        self.frame.win_state = "maximized"
        self.assertEqual(self.go("minimized", "maximized"), 1)

    def test_a_resize_drag_saves_once_at_its_end_not_on_every_wm_size(self):
        self.frame.win_state = "normal"
        self.assertEqual(self.go("normal", "normal", "normal"), 0)
        self.frame.on_resize_end()
        self.assertEqual(self.saves, 1)

    def test_a_failed_save_is_logged_and_not_raised_into_the_gui_loop(self):
        def boom():
            raise OSError("disk")
        self.frame.save_geometry = boom
        self.frame.win_state = "normal"
        with self.assertLogs("frame", "ERROR") as logs:
            self.go("maximized")
            self.frame.on_resize_end()
        self.assertEqual(len([m for m in logs.output if "geometry not saved" in m]), 2, logs.output)


if __name__ == "__main__":
    unittest.main()
