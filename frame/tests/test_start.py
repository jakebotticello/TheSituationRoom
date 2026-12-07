"""frame/host.py's start choice (P21-67 A): the window opens on the last-used room if it answers, else the first running one (tsar
first), else the Steward's empty console; a bad lastroom.json is ignored loudly. And the last validated page (B). Fakes only; no WebView2.

    frame\\.venv\\Scripts\\python -m unittest frame.tests.test_start
"""
import json
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from frame import host

ROWS = {"tsar": {"port": 8787}, "kestrel": {"port": 8790}, "website": {"port": 8791}}
CONSOLE = "http://127.0.0.1:8780/console"


def answers(*up):
    """A probe that says yes for exactly the room ids in `up`, and records what it was asked."""
    asked = []

    def probe(room_id, origin):
        asked.append((room_id, origin))
        return room_id in up
    probe.asked = asked
    return probe


class PickHome(unittest.TestCase):
    def test_the_last_used_room_wins_when_it_answers(self):
        self.assertEqual(host.pick_home(ROWS, "kestrel", 8780, answers("kestrel", "tsar")), "http://127.0.0.1:8790/")

    def test_a_last_room_that_is_down_falls_to_tsar_then_the_rest(self):
        self.assertEqual(host.pick_home(ROWS, "kestrel", 8780, answers("tsar", "website")), "http://127.0.0.1:8787/")
        self.assertEqual(host.pick_home(ROWS, "kestrel", 8780, answers("website")), "http://127.0.0.1:8791/")

    def test_no_room_running_is_the_empty_console_on_the_steward_port(self):
        self.assertEqual(host.pick_home(ROWS, "kestrel", 8780, answers()), CONSOLE)
        self.assertEqual(host.pick_home({}, None, 8781, answers("tsar")), "http://127.0.0.1:8781/console")

    def test_an_id_the_registry_does_not_list_is_never_probed_or_opened(self):
        probe = answers("ghost", "tsar")
        self.assertEqual(host.pick_home(ROWS, "ghost", 8780, probe), "http://127.0.0.1:8787/")
        self.assertNotIn("ghost", [room_id for room_id, _ in probe.asked])

    def test_the_url_is_built_from_the_registered_port_only(self):
        probe = answers()
        host.pick_home({"tsar": {"port": 8787}}, None, 8780, probe)
        self.assertEqual(probe.asked, [("tsar", "http://127.0.0.1:8787/")])


class ProbeRoom(unittest.TestCase):
    def answer(self, body):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = body
        return mock.patch.object(host.urllib.request, "urlopen", return_value=response)

    def test_only_an_identity_answered_as_the_registered_id_counts(self):
        with self.answer(json.dumps({"room_id": "kestrel", "boot_id": "b1"}).encode()):
            self.assertTrue(host.probe_room("kestrel", "http://127.0.0.1:8790/"))
        with self.answer(json.dumps({"room_id": "website"}).encode()):
            self.assertFalse(host.probe_room("kestrel", "http://127.0.0.1:8790/"))

    def test_a_hang_an_unreadable_answer_or_no_room_id_is_down(self):
        with mock.patch.object(host.urllib.request, "urlopen", side_effect=OSError("refused")):
            self.assertFalse(host.probe_room("kestrel", "http://127.0.0.1:8790/"))
        for body in (b"not json", b"{}", b"[]"):
            with self.subTest(body=body), self.answer(body):
                self.assertFalse(host.probe_room("kestrel", "http://127.0.0.1:8790/"))


class LastRoom(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.state = pathlib.Path(d.name)

    def test_a_missing_file_is_none_and_says_nothing(self):
        with self.assertNoLogs("frame", "WARNING"):
            self.assertIsNone(host.read_last_room(self.state))

    def test_a_good_file_is_its_room_id(self):
        (self.state / "lastroom.json").write_text(json.dumps({"room": "kestrel"}), encoding="utf-8")
        self.assertEqual(host.read_last_room(self.state), "kestrel")

    def test_a_bad_file_is_ignored_loudly_and_never_raises(self):
        for text in ("{not json", "[]", "{}", json.dumps({"room": 7}), json.dumps({"room": None})):
            with self.subTest(text=text):
                (self.state / "lastroom.json").write_text(text, encoding="utf-8")
                with self.assertLogs("frame", "WARNING") as logs:
                    self.assertIsNone(host.read_last_room(self.state))
                self.assertIn("lastroom.json ignored", logs.output[0])


class RegisteredRoom(unittest.TestCase):
    def test_a_room_page_is_its_registered_id_and_nothing_else_is(self):
        self.assertEqual(host.registered_room("http://127.0.0.1:8790/web/chair.html?x=1", ROWS), "kestrel")
        for url in ("http://127.0.0.1:8780/", "https://127.0.0.1:8790/", "http://localhost:8790/", "chrome-error://chromewebdata/", "", None):
            with self.subTest(url=url):
                self.assertIsNone(host.registered_room(url, ROWS))


class FakeWindow:
    def __init__(self, url):
        self.url = url

    def get_current_url(self):
        return self.url


class RememberPage(unittest.TestCase):
    """B: the last VALIDATED page, never a native error page; a registered room's page is the next launch's start."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.state = pathlib.Path(d.name)
        args = types.SimpleNamespace(url="http://127.0.0.1:8787/", smoke=False, hotkey="Ctrl+Alt+R")
        self.frame = host.Frame(args, self.state)
        self.frame.steward = ("http://127.0.0.1:8780/",)
        self.frame.rooms_fn = lambda: tuple(f"http://127.0.0.1:{row['port']}/" for row in ROWS.values())
        patch = mock.patch("room.registry.load", return_value=ROWS)
        patch.start()
        self.addCleanup(patch.stop)

    def last(self):
        path = self.state / "lastroom.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def test_a_switched_room_is_remembered_and_written_once(self):
        self.frame.remember_page(FakeWindow("http://127.0.0.1:8790/"))
        self.assertEqual((self.frame.page, self.last()), ("http://127.0.0.1:8790/", {"room": "kestrel"}))
        with mock.patch.object(pathlib.Path, "write_text") as write:
            self.frame.remember_page(FakeWindow("http://127.0.0.1:8790/web/chair.html"))
        write.assert_not_called()

    def test_the_steward_is_a_valid_page_but_never_the_last_room(self):
        self.frame.remember_page(FakeWindow("http://127.0.0.1:8780/console"))
        self.assertEqual((self.frame.page, self.last()), ("http://127.0.0.1:8780/console", None))

    def test_an_error_page_or_foreign_origin_changes_nothing(self):
        self.frame.page = "http://127.0.0.1:8790/"
        for url in ("chrome-error://chromewebdata/", "https://example.com/", "http://127.0.0.1:9/"):
            with self.subTest(url=url):
                self.frame.remember_page(FakeWindow(url))
                self.assertEqual((self.frame.page, self.last()), ("http://127.0.0.1:8790/", None))

    def test_an_unreadable_registry_keeps_the_page_and_never_raises(self):
        with mock.patch("room.registry.load", side_effect=OSError("gone")), self.assertLogs("frame", "WARNING"):
            self.frame.remember_page(FakeWindow("http://127.0.0.1:8790/"))


if __name__ == "__main__":
    unittest.main()
