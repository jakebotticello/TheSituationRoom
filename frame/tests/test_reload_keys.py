"""frame/host.py puts F5 and Ctrl+R back on every page it loads (oc _836): pywebview turns WebView2's own browser keys
off. No Frame and no WebView2 (a Frame builds a pystray icon); the keystroke itself is the owner's press on their frame.

    frame\\.venv\\Scripts\\python -m unittest frame.tests.test_reload_keys
"""
import types
import unittest

from frame import host


class ReloadKeys(unittest.TestCase):
    def test_every_load_installs_a_listener_that_reloads_on_f5_and_ctrl_r(self):
        ran = []
        window = types.SimpleNamespace(run_js=ran.append)
        fake = types.SimpleNamespace(quiet=frozenset(), titled=lambda url: False)      # what install() reads; loaded() calls it first
        host.install(fake, window)
        host.install(fake, window)
        self.assertEqual(ran, [host.RELOAD_KEYS, host.POPOUT, host.ZOOM_WHEEL] * 2)     # pop-outs and Shift+wheel zoom ride every load too
        for part in ('"F5"', "ctrlKey", '"r"', "location.reload()", "window.__frameReload", "}, true)"):
            self.assertIn(part, host.RELOAD_KEYS)


if __name__ == "__main__":
    unittest.main()
