"""Frame broker refuses stale windows, lost room, and input outside the live WebView."""
import base64
import ctypes
import io
import json
import multiprocessing
import os
import threading
import types
import unittest

from unittest import mock

from PIL import Image

from frame import broker, host


URL = "http://127.0.0.1:8787/"


class Answer:
    """What urlopen returns: a context manager with a status."""

    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Window:
    def __init__(self, hwnd, url=URL):
        self.native = types.SimpleNamespace(Handle=types.SimpleNamespace(ToInt64=lambda: hwnd))
        self.url = url
        self.probes = []
        self.answer = json.dumps({"ok": True, "tag": "INPUT", "id": "box"})

    def get_current_url(self):
        return self.url

    def evaluate_js(self, js):
        self.probes.append(js)
        if isinstance(self.answer, Exception):
            raise self.answer
        if callable(self.answer):
            return self.answer()
        return self.answer


class Native:
    def __init__(self):
        self.focus_checks = []
        self.clicks = []
        self.screenshots = []
        self.typed = []
        self.pressed = []

    def type_text(self, text):
        self.typed.append(text)

    def press(self, key):
        self.pressed.append(key)

    def checked(self, window, focus=False):
        self.focus_checks.append(focus)
        return window.native.Handle.ToInt64(), 22, 100, 80

    def screenshot(self, child, width, height):
        self.screenshots.append((child, width, height))
        return b"png bytes"

    def click(self, child, x, y):
        self.clicks.append((child, x, y))


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.window = Window(11)
        self.frame = types.SimpleNamespace(url=URL, window=self.window, popouts={}, pop_lock=threading.Lock(),
                                           quitting=False, stop=threading.Event(),
                                           allowed=lambda url: host.popout_target(URL, url))     # Frame.allowed: the home's origin here
        self.native = Native()
        self.broker = broker.Broker(self.frame, native=self.native, room_alive=lambda: True)
        self.target = {"hwnd": 11, "url": URL}

    def test_inventory_screenshot_and_click_use_named_live_window(self):
        self.assertEqual(self.broker.handle({"op": "windows"})["windows"][0]["hwnd"], 11)
        image = self.broker.handle({"op": "screenshot", "target": self.target})
        self.assertEqual(base64.b64decode(image["png"]), b"png bytes")
        self.assertEqual(self.broker.handle({"op": "click", "target": self.target, "x": 99, "y": 79})["action"],
                         "click")
        self.assertEqual(self.native.focus_checks, [False, False, True, True])      # click: checked, then re-checked after the guard
        self.assertEqual(self.native.screenshots, [(22, 100, 80)])
        self.assertEqual(self.native.clicks, [(22, 99, 79)])

    def refused(self, request, pattern):
        with self.assertRaisesRegex(broker.BrokerError, pattern):
            self.broker.handle(request)

    def test_type_and_key_reach_the_native_layer_after_the_guard_and_echo_the_element_not_the_text(self):
        typed = self.broker.handle({"op": "type", "target": self.target, "text": "héllo 😀"})
        self.assertEqual((typed["action"], typed["chars"], typed["element"]), ("type", 7, {"tag": "INPUT", "id": "box"}))
        self.assertNotIn("llo", json.dumps(typed))
        pressed = self.broker.handle({"op": "key", "target": self.target, "key": "Enter"})
        self.assertEqual((pressed["action"], pressed["key"]), ("key", "Enter"))
        self.assertEqual((self.native.typed, self.native.pressed), (["héllo 😀"], ["Enter"]))
        self.assertEqual(self.native.focus_checks, [True, True, True, True])    # each: checked, then re-checked after the guard
        self.assertTrue(all("'focus'" in probe for probe in self.window.probes))

    def test_foreground_lost_while_the_guard_ran_sends_nothing_for_click_type_and_key(self):
        """F2: the page guard can be slow; the target is re-checked as foreground right before input, and a miss sends nothing."""
        requests = [{"op": "click", "target": self.target, "x": 1, "y": 1},
                    {"op": "type", "target": self.target, "text": "a"}, {"op": "key", "target": self.target, "key": "Enter"}]
        for request in requests:
            with self.subTest(op=request["op"]):
                calls = []

                def checked(window, focus=False, _calls=calls):
                    _calls.append(focus)
                    if len(_calls) == 2:
                        raise broker.BrokerError("target frame is not foreground")
                    return 11, 22, 100, 80
                self.native.checked = checked
                self.refused(request, "not foreground")
                self.assertEqual(calls, [True, True])
        self.assertEqual((self.native.clicks, self.native.typed, self.native.pressed), ([], [], []))

    def test_a_click_into_a_window_resized_during_the_guard_is_refused(self):
        sizes = iter([(11, 22, 100, 80), (11, 22, 50, 40)])
        self.native.checked = lambda window, focus=False: next(sizes)
        self.refused({"op": "click", "target": self.target, "x": 60, "y": 10}, "outside the WebView")
        self.assertEqual(self.native.clicks, [])

    def test_input_past_the_budget_is_refused_for_click_type_and_key_even_when_the_slow_part_was_the_room_probe(self):
        """F1: the clock starts at handle entry, before room_alive, so every blocking step counts; a late request sends nothing."""
        for request in ({"op": "click", "target": self.target, "x": 1, "y": 1},
                        {"op": "type", "target": self.target, "text": "a"}, {"op": "key", "target": self.target, "key": "Tab"}):
            with self.subTest(op=request["op"]):
                now = [100.0]
                self.broker.clock = lambda: now[0]
                self.broker.room_alive = lambda: (now.__setitem__(0, now[0] + broker.INPUT_BUDGET_S + 0.01), True)[1]
                self.refused(request, "ran out of time")
        self.assertEqual((self.native.clicks, self.native.typed, self.native.pressed), ([], [], []))

    def test_input_exactly_at_the_budget_still_goes(self):
        now = [100.0]
        self.broker.clock = lambda: now[0]
        self.broker.room_alive = lambda: (now.__setitem__(0, now[0] + broker.INPUT_BUDGET_S), True)[1]
        self.assertEqual(self.broker.handle({"op": "key", "target": self.target, "key": "Tab"})["action"], "key")

    def test_a_malformed_reply_from_one_origin_does_not_hide_a_live_one(self):
        """F5: http.client.HTTPException is neither OSError nor ValueError; the scan must go on to the next origin."""
        self.frame.live_origins = lambda: ["http://127.0.0.1:8790/", "http://127.0.0.1:8791/"]

        def urlopen(url, timeout):
            if url.endswith("8790/"):
                raise broker.http.client.BadStatusLine("garbage")
            return Answer(200)
        with mock.patch("frame.broker.urllib.request.urlopen", urlopen):
            self.assertTrue(broker.Broker(self.frame, native=self.native)._room_alive())

    def test_click_runs_the_point_guard_at_the_click_pixel_before_input(self):
        self.broker.handle({"op": "click", "target": self.target, "x": 40, "y": 30})
        self.assertTrue(self.window.probes[0].endswith("('point', 40, 30)"))
        self.assertEqual(self.native.clicks, [(22, 40, 30)])

    def test_a_guard_that_refuses_errors_hangs_or_answers_oddly_stops_every_input(self):
        """Fail-closed: only {ok: true} lets input through."""
        answers = [json.dumps({"ok": False, "reason": "a password or one-time-code field", "tag": "INPUT", "id": None}),
                   json.dumps({"ok": False, "reason": "a framed page is never driven"}),
                   json.dumps({"reason": "no ok key"}), json.dumps({"ok": "yes"}), json.dumps([True]), "not json", None,
                   RuntimeError("page gone")]
        requests = [{"op": "click", "target": self.target, "x": 1, "y": 1},
                    {"op": "type", "target": self.target, "text": "a"}, {"op": "key", "target": self.target, "key": "Tab"}]
        for answer in answers:
            for request in requests:
                with self.subTest(answer=answer, op=request["op"]):
                    self.window.answer = answer
                    self.refused(request, "input refused")
        self.assertEqual((self.native.clicks, self.native.typed, self.native.pressed), ([], [], []))

    def test_the_refusal_names_the_reason_the_page_gave(self):
        self.window.answer = json.dumps({"ok": False, "reason": "a password or one-time-code field"})
        self.refused({"op": "type", "target": self.target, "text": "a"}, "password or one-time-code")

    def test_a_page_that_never_answers_the_guard_refuses_after_the_probe_timeout(self):
        release = threading.Event()
        self.window.answer = lambda: release.wait(5)
        with mock.patch.object(broker, "PROBE_S", 0.05):
            self.refused({"op": "key", "target": self.target, "key": "Enter"}, "did not answer")
        release.set()
        self.assertEqual(self.native.pressed, [])

    def test_text_that_issues_the_overrule_is_refused_before_any_page_is_asked(self):
        for text in ("chimichanga", "xx CHIMICHANGA yy", "Chimichanga!"):
            with self.subTest(text=text):
                self.refused({"op": "type", "target": self.target, "text": text}, "overrule")
        self.assertEqual((self.window.probes, self.native.typed), ([], []))

    def test_type_and_key_refuse_malformed_requests_by_name(self):
        for request, pattern in (({"op": "type", "target": self.target, "text": ""}, "printable"),
                                 ({"op": "type", "target": self.target, "text": "a" * 501}, "printable"),
                                 ({"op": "type", "target": self.target, "text": "a\nb"}, "printable"),
                                 ({"op": "type", "target": self.target, "text": 5}, "printable"),
                                 ({"op": "type", "target": self.target, "text": "a", "x": 1}, "unexpected"),
                                 ({"op": "key", "target": self.target, "key": "Ctrl+C"}, "key is one of"),
                                 ({"op": "key", "target": self.target, "key": "a"}, "key is one of"),
                                 ({"op": "key", "target": self.target, "key": ["Enter"]}, "key is one of"),
                                 ({"op": "key", "target": self.target}, "unexpected")):
            with self.subTest(request=request):
                self.refused(request, pattern)
        self.assertEqual((self.window.probes, self.native.typed, self.native.pressed), ([], [], []))
        self.assertEqual(self.broker.handle({"op": "type", "target": self.target, "text": "a" * 500})["chars"], 500)

    def test_type_to_a_stale_window_never_probes_or_types(self):
        self.window.url = "https://example.com/"
        self.refused({"op": "type", "target": self.target, "text": "a"}, "URL or origin changed")
        self.assertEqual((self.window.probes, self.native.typed), ([], []))

    def test_guard_script_source_pins_the_refusals_it_promises(self):
        """The script itself runs in a browser; this pins that each refusal it makes is still written into it."""
        for needle in ("password", "one-time-code", "IFRAME|FRAME|OBJECT|EMBED", "window.self !== window.top", "elementFromPoint",
                       "activeElement", "isContentEditable", "devicePixelRatio"):
            self.assertIn(needle, broker.GUARD_JS)

    def test_native_key_events_are_unicode_units_and_plain_virtual_keys_without_modifiers(self):
        sent = []
        native = broker.Windows.__new__(broker.Windows)
        native.u32 = types.SimpleNamespace(SendInput=lambda n, seq, size: (sent.append([(s.u.ki.wVk, s.u.ki.wScan, s.u.ki.dwFlags) for s in seq]), n)[1])
        native.type_text("a😀")
        self.assertEqual(sent[0], [(0, 0x61, 4), (0, 0x61, 6), (0, 0xD83D, 4), (0, 0xD83D, 6), (0, 0xDE00, 4), (0, 0xDE00, 6)])
        native.press("Enter")
        native.press("ArrowLeft")
        self.assertEqual(sent[1], [(0x0D, 0, 0), (0x0D, 0, 2)])
        self.assertEqual(sent[2], [(0x25, 0, 1), (0x25, 0, 3)])
        native.u32.SendInput = lambda n, seq, size: n - 1
        with self.assertRaisesRegex(broker.BrokerError, "not fully sent"):
            native.press("Tab")

    def test_a_registered_room_window_is_listed_beside_the_steward_home_and_another_origin_is_not(self):
        """P21-62: the home is the Steward, so the room windows the screen tools drive are admitted by Frame.allowed, not by the home's origin."""
        steward, room_page = "http://127.0.0.1:8780/", "http://127.0.0.1:8790/web/chair.html"
        self.frame.url, self.frame.allowed = steward, lambda url: host.popout_target(steward, url, ("http://127.0.0.1:8790/",))
        self.window.url = steward
        self.frame.popouts = {room_page: Window(12, room_page), "x": Window(13, "http://127.0.0.1:8791/")}
        urls = sorted(row["url"] for row in self.broker.handle({"op": "windows"})["windows"])
        self.assertEqual(urls, sorted([steward, room_page]))

    def test_capture_crops_to_client_dimensions_and_refuses_uniform_rgb(self):
        image = Image.new("RGBA", (5, 4), (255, 255, 255, 0))
        image.putpixel((2, 1), (255, 0, 0, 0))
        png = broker.Windows._encode_capture(image, (1, 1, 4, 3), (3, 2))
        with Image.open(io.BytesIO(png)) as captured:
            self.assertEqual(captured.size, (3, 2))
            self.assertEqual(captured.getpixel((1, 0)), (255, 0, 0))
        with self.assertRaisesRegex(broker.BrokerError, "uniform RGB"):
            broker.Windows._encode_capture(image, (0, 0, 2, 1), (2, 1))
        with self.assertRaisesRegex(broker.BrokerError, "wrong dimensions"):
            broker.Windows._encode_capture(image, (1, 1, 4, 3), (4, 2))

    def test_stale_url_and_wrong_origin_never_reach_input(self):
        for url in (URL + "other", "https://example.com/"):
            with self.subTest(url=url):
                self.window.url = url
                with self.assertRaisesRegex(broker.BrokerError, "URL or origin changed"):
                    self.broker.handle({"op": "click", "target": self.target, "x": 1, "y": 1})
        self.assertEqual(self.native.clicks, [])

    def test_the_room_gate_is_any_registered_up_room_not_the_start_home(self):
        """P25-3: the start home stopping must not close frame control while another room is up; none up, or nothing registered, does."""
        up, answers = ["http://127.0.0.1:8790/", "http://127.0.0.1:8791/"], {}

        def urlopen(url, timeout):
            if isinstance(answers.get(url), Exception):
                raise answers[url]
            return Answer(answers.get(url, 200))
        self.frame.live_origins = lambda: up
        gate = broker.Broker(self.frame, native=self.native)
        with mock.patch("frame.broker.urllib.request.urlopen", urlopen):
            self.assertTrue(gate._room_alive())                                    # the first answers
            answers[up[0]] = OSError("refused")
            self.assertTrue(gate._room_alive())                                    # it is down: the next answers
            answers[up[1]] = 503
            self.assertFalse(gate._room_alive())                                   # none answers 200: closed
            up.clear()
            self.assertFalse(gate._room_alive())                                   # no registered up room: closed, as the old home down was

    def test_dead_room_out_of_bounds_and_extra_fields_refuse(self):
        self.broker.room_alive = lambda: False
        with self.assertRaisesRegex(broker.BrokerError, "room is not answering"):
            self.broker.handle({"op": "windows"})
        self.broker.room_alive = lambda: True
        for x, y in ((-1, 1), (100, 1), (1, 80), (True, 1)):
            with self.subTest(x=x, y=y), self.assertRaisesRegex(broker.BrokerError, "outside"):
                self.broker.handle({"op": "click", "target": self.target, "x": x, "y": y})
        with self.assertRaisesRegex(broker.BrokerError, "unexpected"):
            self.broker.handle({"op": "screenshot", "target": self.target, "extra": 1})
        self.assertEqual(self.native.clicks, [])

    def test_null_foreground_refuses_click_and_next_request_still_answers(self):
        self.window.native.webview = types.SimpleNamespace(Handle=types.SimpleNamespace(ToInt64=lambda: 22))

        class User32:
            def IsWindow(self, hwnd):
                return True

            def GetWindowThreadProcessId(self, hwnd, pid):
                ctypes.cast(pid, ctypes.POINTER(broker.W.DWORD))[0] = os.getpid()
                return 1

            def GetAncestor(self, hwnd, root):
                return 11

            def GetForegroundWindow(self):
                return None

            def GetClientRect(self, hwnd, rect):
                bounds = ctypes.cast(rect, ctypes.POINTER(broker.W.RECT)).contents
                bounds.right, bounds.bottom = 100, 80
                return True

        native = broker.Windows.__new__(broker.Windows)
        native.u32 = User32()
        self.broker.native = native

        class Conn:
            def __init__(self, request):
                self.request, self.replies = request, []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def poll(self, timeout):
                return True

            def recv(self):
                return self.request

            def send(self, reply):
                self.replies.append(reply)

        first = Conn({"op": "click", "target": self.target, "x": 1, "y": 1})
        second = Conn({"op": "windows"})

        class Listener:
            def __init__(self):
                self.connections = iter((first, second))

            def accept(self):
                try:
                    return next(self.connections)
                except StopIteration as e:
                    raise OSError("test listener closed") from e

        self.broker.listener = Listener()
        self.broker._serve()
        self.assertEqual(first.replies[0]["ok"], False)
        self.assertIn("no foreground window", first.replies[0]["error"])
        self.assertEqual(second.replies[0]["result"]["windows"][0]["hwnd"], 11)

    def test_a_wrong_key_client_does_not_end_the_accept_loop(self):
        """P37-5 #4: accept() raises AuthenticationError (a ProcessError, not an OSError) for a client with the wrong key; the broker keeps serving the next one."""
        replies = []

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def poll(self, timeout):
                return True

            def recv(self):
                return {"op": "windows"}

            def send(self, reply):
                replies.append(reply)

        class Listener:
            def __init__(self):
                self.steps = iter((multiprocessing.AuthenticationError("digest received was wrong"), Conn()))

            def accept(self):
                try:
                    step = next(self.steps)
                except StopIteration as e:
                    raise OSError("test listener closed") from e
                if isinstance(step, Exception):
                    raise step
                return step

        self.broker.listener = Listener()
        self.broker._serve()
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["result"]["windows"][0]["hwnd"], 11)

    def test_a_wrong_key_while_closing_ends_the_loop(self):
        """P37-5 #4: the retry runs only while the broker is not stopping: close() mid-accept must still end the thread."""
        calls = []
        broker_ = self.broker

        class Listener:
            def accept(self):
                calls.append(1)
                broker_.stop.set()     # close() sets stop, then the pending accept fails
                raise multiprocessing.AuthenticationError("digest sent was rejected")

        self.broker.listener = Listener()
        self.broker._serve()
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main()
