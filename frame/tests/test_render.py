"""frame/host.py's render watchdog: reload only while #conn still reads the markup's own "connecting…", at most
RENDER_TRIES times; any other text is the render, and no mark yet is looked for again until one arrives. A fake window; no WebView2.

    frame\\.venv\\Scripts\\python -m unittest discover -s frame/tests -t .
"""
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from frame import host


class FakeWindow:
    """Both watchers read the page mark through run_js, which needs no pywebview bridge: it answers from `texts` in order (the last
    one repeats), and a reload run through run_js is counted. evaluate_js, which does need the bridge, answers None as it does on a
    document the bridge has not reached yet (P54-50, P56-20)."""

    def __init__(self, *texts):
        self.texts, self.reloads = list(texts), 0

    def evaluate_js(self, _expr):
        return None

    def run_js(self, script):
        if script != host.PAGE_MARK_JS:
            self.reloads += script == "location.reload()"
            return None
        text = self.texts[0] if len(self.texts) == 1 else self.texts.pop(0)
        if isinstance(text, Exception):
            raise text
        return text

    def load_url(self, _url):
        raise AssertionError("load_url to the loaded URL navigates nowhere; the watchdog must not use it")


class RecoveryWindow(FakeWindow):
    """`current` is what get_current_url answers (an Exception is raised, as WebView2 can mid-navigation); None names no page."""

    def __init__(self, *texts, current=None):
        super().__init__(*texts)
        self.urls, self.current = [], current

    def get_current_url(self):
        if isinstance(self.current, Exception):
            raise self.current
        return self.current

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

    def run_with(self, *texts, waits=None):
        """-> the reloads the watch ran. `waits` bounds the looks for a mark that never arrives (the watch otherwise looks until quit)."""
        w = FakeWindow(*texts)
        if waits:
            self.frame.stop = StopAfter(waits)
        self.frame.watch_first_render(w)
        return w.reloads

    def test_a_rendered_page_is_never_reloaded(self):
        self.assertEqual(self.run_with("live"), 0)

    def test_an_unrendered_page_is_reloaded_until_it_renders(self):
        self.assertEqual(self.run_with(host.UNRENDERED, host.UNRENDERED, "live"), 2)

    def test_it_gives_up_after_render_tries(self):
        self.assertEqual(self.run_with(host.UNRENDERED), host.RENDER_TRIES)

    def test_no_mark_is_looked_for_again_and_never_reloaded_nor_called_rendered(self):
        with mock.patch.object(host.startup, "finish") as finish:
            self.assertEqual(self.run_with(None, waits=host.RENDER_TRIES + 3), 0)       # no #conn and no steward mark yet
        finish.assert_not_called()

    def test_a_mark_that_arrives_after_more_empty_looks_than_the_old_cap_ends_the_launch_rendered(self):
        # P56-20: run_js answers None until the load event; the first page of a fresh install is /console, whose mark is 'steward'
        nones = [None] * (host.RENDER_TRIES + 3)
        with mock.patch.object(host.startup, "finish") as finish:
            self.assertEqual(self.run_with(*nones, "steward"), 0)
        finish.assert_called_once_with("rendered", mark="steward")
        self.assertTrue(self.frame.rendered.is_set())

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

    def test_a_page_that_cannot_be_read_is_looked_at_again_not_given_up_on_and_says_so(self):
        with self.assertLogs("frame", "WARNING") as logs, mock.patch.object(host.startup, "finish") as finish:
            self.assertEqual(self.run_with(RuntimeError("gone"), waits=host.RENDER_TRIES + 3), 0)
        self.assertEqual(len([m for m in logs.output if "could not read the page" in m]), host.RENDER_TRIES + 3, logs.output)
        finish.assert_not_called()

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

    def test_a_rendered_page_the_bridge_has_not_reached_is_not_recovered(self):
        # P54-50: evaluate_js answers None until pywebview's bridge is injected (after the load event); run_js reads the mark
        w = RecoveryWindow("live", "live", "live", "live")
        self.frame.rendered.set()
        self.frame.stop = StopAfter(5)
        with mock.patch.object(host, "RECOVER_MISSING_S", 0), mock.patch.object(host, "daemon_up", return_value=True):
            self.frame.watch_recovery(w)
        self.assertEqual(w.urls, [])

    def test_a_missing_mark_is_recovered_only_after_recover_missing_s(self):
        w = RecoveryWindow(*[None] * 5)
        self.frame.rendered.set()
        now = [100.0]

        class Clock(StopAfter):                           # each poll wait is RECOVER_POLL_S of the clock
            def wait(self, seconds):
                now[0] += seconds
                return super().wait(seconds)

        self.frame.stop = Clock(5)
        seen = []
        real = w.load_url
        w.load_url = lambda url: (seen.append(now[0]), real(url))
        with (mock.patch.object(host.time, "monotonic", side_effect=lambda: now[0]),
              mock.patch.object(host, "daemon_up", return_value=True)):
            self.frame.watch_recovery(w)
        # the first poll (after two waits) logs the miss; the navigation comes at the first poll RECOVER_MISSING_S old, once
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0], 100.0 + 2 * host.RECOVER_POLL_S + host.RECOVER_MISSING_S)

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

    def test_a_slow_first_render_of_the_room_just_switched_to_is_not_bounced_to_the_room_left(self):
        # P54-50: the new page sits on "connecting…" while self.page still names the room left; it renders inside the first-render window
        w = RecoveryWindow(host.UNRENDERED, host.UNRENDERED, host.UNRENDERED, "live", current="http://127.0.0.1:1/web/chair.html")
        self.frame.rendered.set()
        self.frame.page = "http://127.0.0.1:2/"
        self.frame.stop = StopAfter(5)
        with (mock.patch.object(host, "RECOVER_MISSING_S", 0), mock.patch.object(host, "RENDER_WAIT_S", 999),
              mock.patch.object(host, "daemon_up", return_value=True)):
            self.frame.watch_recovery(w)
        self.assertEqual(w.urls, [])

    def test_a_null_mark_is_still_rescued_after_the_short_wait_not_the_render_window(self):
        w = RecoveryWindow(None, None)
        self.frame.rendered.set()
        self.frame.stop = StopAfter(3)
        with (mock.patch.object(host, "RECOVER_MISSING_S", 0), mock.patch.object(host, "RENDER_WAIT_S", 999),
              mock.patch.object(host, "daemon_up", return_value=True)):
            self.frame.watch_recovery(w)
        self.assertEqual(len(w.urls), 1)
        self.assertEqual(host.RECOVER_MISSING_S, 4)

    def test_recovery_reloads_the_page_the_window_is_on_and_falls_back_to_the_last_validated_one(self):
        last = "http://127.0.0.1:2/"
        cases = (("an allowed page the window is on", "http://127.0.0.1:1/web/chair.html", "http://127.0.0.1:1/web/chair.html"),
                 ("a page allowed() refuses", "chrome-error://chromewebdata/", last),
                 ("no url yet", None, last),
                 ("a failed read", RuntimeError("navigating"), last))
        for name, current, expected in cases:
            with self.subTest(name):
                w = RecoveryWindow(None, None, current=current)
                self.frame.rendered.set()
                self.frame.page = last
                self.frame.stop = StopAfter(3)
                with mock.patch.object(host, "RECOVER_MISSING_S", 0), mock.patch.object(host, "daemon_up", return_value=True) as up:
                    self.frame.watch_recovery(w)
                self.assertEqual(len(w.urls), 1)
                self.assertTrue(w.urls[0].startswith(expected + "?_frame_recover="), w.urls)
                up.assert_called_with(expected)

    def test_an_earlier_frame_recover_is_dropped_and_every_other_pair_and_the_fragment_stay(self):
        w = RecoveryWindow(None, None)
        self.frame.rendered.set()
        self.frame.page = "http://127.0.0.1:1/web/x.html?a=1&_frame_recover=5&b=2&_frame_recover=9#frag"
        self.frame.stop = StopAfter(3)
        with mock.patch.object(host, "RECOVER_MISSING_S", 0), mock.patch.object(host, "daemon_up", return_value=True):
            self.frame.watch_recovery(w)
        self.assertRegex(w.urls[0], r"\Ahttp://127\.0\.0\.1:1/web/x\.html\?a=1&b=2&_frame_recover=\d+#frag\Z")


if __name__ == "__main__":
    unittest.main()
