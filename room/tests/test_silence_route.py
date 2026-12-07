"""P12-4: POST /api/silence saves the owner's override, refuses what it does not handle, and /api/state carries the echo."""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import silence
from room.server import make_server
from room.store import Store


class SilenceRoute(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "silence.json"
        patch = mock.patch.object(silence, "PATH", self.path)
        patch.start()
        self.addCleanup(patch.stop)
        self.srv = make_server(Store(), "tok", port=0)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def request(self, path, body=None):
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-Room-Token": "tok",
                                              "Origin": self.url})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_state_starts_at_the_toml_default_then_follows_a_save(self):
        self.assertEqual(self.request("/api/state")[1]["silence"]["source"], "toml")
        code, echo = self.request("/api/silence", {"minutes": 45, "enabled": False})
        self.assertEqual((code, echo), (200, {"minutes": 45, "enabled": False, "source": "state"}))
        self.assertEqual(self.request("/api/state")[1]["silence"], echo)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"minutes": 45, "enabled": False})

    def test_bad_bodies_are_refused_by_name_and_write_nothing(self):
        for body, word in (({"minutes": 5, "enabled": True, "arc": "A"}, "arc"), ({"minutes": 5}, "requires"),
                           ({"minutes": 0, "enabled": True}, "minutes"), ({"minutes": "5", "enabled": True}, "minutes"),
                           ({"minutes": 5, "enabled": 1}, "enabled"), ([], "takes")):
            with self.subTest(body=body):
                code, out = self.request("/api/silence", body)
                self.assertEqual(code, 400)
                self.assertIn(word, out["detail"])
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
