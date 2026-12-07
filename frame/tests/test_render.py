"""frame/host.py's render watchdog: reload only while #conn still reads the markup's own "connecting…", at most
RENDER_TRIES times; any other text, or no #conn (the waiting page), is left alone. A fake window; no WebView2.

    frame\\.venv\\Scripts\\python -m unittest discover -s frame/tests -t .
"""
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from frame import host


class FakeWindow:
    """evaluate_js answers from `texts` in order (the last one repeats); a reload run through run_js is counted."""

    def __init__(self, *texts):
        self.texts, self.reloads = list(texts), 0

    def evaluate_js(self, _expr):
        text = self.texts[0] if len(self.texts) == 1 else self.texts.pop(0)
        if isinstance(text, Exception):
            raise text
        return text

    def run_js(self, script):
        self.reloads += script == "location.reload()"

    def load_url(self, _url):
        raise AssertionError("load_url to the loaded URL navigates nowhere; the watchdog must not use it")


class RecoveryWindow(FakeWindow):
    def __init__(self, *texts):
        super().__init__(*texts)
        self.urls = []

    def load_url(self, url):
        self.urls.append(url)


class StopAfter:
    def __init__(self, waits):
        self.waits = waits

    def wait(self, _seconds):
        self.waits -= 1
        return self.waits < 0


class Watchdog(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        args = types.SimpleNamespace(url="http://127.0.0.1:1/", smoke=False, hotkey="Ctrl+Alt+R")
        self.frame = host.Frame(args, pathlib.Path(d.name))
        patch = mock.patch.object(host, "RENDER_WAIT_S", 0)
        patch.start()
        self.addCleanup(patch.stop)

    def run_with(self, *texts):
        w = FakeWindow(*texts)
        self.frame.watch_first_render(w)
        return w.reloads

    def test_a_rendered_page_is_never_reloaded(self):
        self.assertEqual(self.run_with("live"), 0)

    def test_an_unrendered_page_is_reloaded_until_it_renders(self):
        self.assertEqual(self.run_with(host.UNRENDERED, host.UNRENDERED, "live"), 2)

    def test_it_gives_up_after_render_tries(self):
        self.assertEqual(self.run_with(host.UNRENDERED), host.RENDER_TRIES)

    def test_no_conn_element_is_left_alone(self):
        self.assertEqual(self.run_with(None), 0)       # the waiting page, or any page without #conn

    def test_a_failed_look_mid_navigation_is_looked_at_again_not_reloaded_and_claims_no_reload(self):
        with self.assertLogs("frame", "DEBUG") as logs:
            host.log.debug("marker")                   # assertLogs needs one record; the claim below is about the rest
            self.assertEqual(self.run_with(RuntimeError("navigating"), "live"), 0)
        self.assertFalse([m for m in logs.output if "rendered after" in m], logs.output)

    def test_failed_looks_do_not_spend_the_reload_budget(self):
        # cxv _027 F1: three failed looks, then an unrendered page, still gets all RENDER_TRIES reloads
        err = RuntimeError("navigating")
        texts = [err] * host.RENDER_TRIES + [host.UNRENDERED]
        with self.assertLogs("frame", "INFO") as logs:
            self.assertEqual(self.run_with(*texts), host.RENDER_TRIES)
        self.assertTrue([m for m in logs.output if f"still unrendered after {host.RENDER_TRIES} reloads" in m], logs.output)

    def test_a_page_that_cannot_be_read_at_all_is_left_alone_and_says_so(self):
        with self.assertLogs("frame", "ERROR") as logs:
            self.assertEqual(self.run_with(RuntimeError("gone")), 0)
        self.assertTrue([m for m in logs.output if "could not read the page" in m], logs.output)

    def test_the_log_counts_real_reloads(self):
        with self.assertLogs("frame", "INFO") as logs:
            self.assertEqual(self.run_with(host.UNRENDERED, RuntimeError("navigating"), "live"), 1)
        self.assertTrue([m for m in logs.output if "rendered after 1 reload(s)" in m], logs.output)

    def test_quitting_stops_it(self):
        self.frame.stop.set()
        self.assertEqual(self.run_with(host.UNRENDERED), 0)

    def test_recovery_never_arms_without_a_confirmed_first_render(self):
        w = RecoveryWindow(None)
        self.frame.stop = StopAfter(3)
        with mock.patch.object(host, "daemon_up", return_value=True):
            self.frame.watch_recovery(w)
        self.assertEqual(w.urls, [])

    def test_recovery_waits_out_a_transient_missing_conn(self):
        w = RecoveryWindow(None, "live", None, "live")
        self.frame.rendered.set()
        self.frame.stop = StopAfter(4)
        with mock.patch.object(host, "RECOVER_MISSING_S", 999), mock.patch.object(host, "daemon_up", return_value=True):
            self.frame.watch_recovery(w)
        self.assertEqual(w.urls, [])

    def test_recovery_navigates_once_per_missing_document(self):
        w = RecoveryWindow(None, None, "live", None, None)
        self.frame.rendered.set()
        self.frame.stop = StopAfter(5)
        with mock.patch.object(host, "RECOVER_MISSING_S", 0), mock.patch.object(host, "daemon_up", return_value=True):
            self.frame.watch_recovery(w)
        self.assertEqual(len(w.urls), 2)
        self.assertTrue(all("_frame_recover=" in url and url != self.frame.url for url in w.urls))

    def test_recovery_reloads_the_last_validated_page_not_the_start_room(self):
        w = RecoveryWindow(None, None)
        self.frame.rendered.set()
        self.frame.page = "http://127.0.0.1:8791/web/chair.html"      # the window was switched to another room
        self.frame.stop = StopAfter(3)
        with mock.patch.object(host, "RECOVER_MISSING_S", 0), mock.patch.object(host, "daemon_up", return_value=True) as up:
            self.frame.watch_recovery(w)
        self.assertEqual(len(w.urls), 1)
        self.assertTrue(w.urls[0].startswith("http://127.0.0.1:8791/web/chair.html?_frame_recover="), w.urls)
        up.assert_called_with(self.frame.page)


if __name__ == "__main__":
    unittest.main()
