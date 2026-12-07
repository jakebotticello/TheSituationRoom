"""frame/host.py's Tray: every message handler the frame adds is one pystray's dispatcher can convert. The dispatcher
returns int(handler(w, l) or 0); a handler returning a tuple still does its work and then logs a false error on every
message (cxv _007 F1, WM_DISPLAYCHANGE). No window is created: pystray only makes one in run().

    frame\\.venv\\Scripts\\python -m unittest discover -s frame/tests -t .
"""
import unittest

from frame import host


class StubFrame:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *a: self.calls.append(name)


class TrayHandlers(unittest.TestCase):
    def test_every_frame_handler_is_dispatcher_convertible_and_does_its_work(self):
        frame = StubFrame()
        tray = host.Tray(frame, "test", host._glyph(), "test")
        cases = {host.WM_FRAME_INIT: (0, "register_hotkey"), host.WM_HOTKEY: (host.HOTKEY_ID, "raise_"),
                 host.WM_FRAME_RAISE: (0, "raise_and_open"), host.WM_FRAME_QUIT: (0, "quit"),
                 host.WM_DISPLAYCHANGE: (0, "reclamp"), host.WM_SETTINGCHANGE: (host.SPI_SETWORKAREA, "reclamp")}
        for msg, (wparam, called) in cases.items():
            with self.subTest(msg=hex(msg)):
                frame.calls.clear()
                self.assertIsInstance(int(tray._message_handlers[msg](wparam, 0) or 0), int)   # pystray's own conversion
                self.assertEqual(frame.calls, [called])


if __name__ == "__main__":
    unittest.main()
