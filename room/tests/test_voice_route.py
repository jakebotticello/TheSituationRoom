"""P40-1: POST /api/voice saves the owner's choice, refuses what it does not handle by name, tells the seated OC once on a CHANGE,
says so when no OC is seated, and leaves the choice saved when the notice fails. /api/state carries the echo.

    python -m unittest room.tests.test_voice_route
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import config, db, mcp, roomconfig, voice
from room.server import make_server
from room.store import Store

ARC = "T_arc"
SEATED = "".join(f'[chairs.{chair}]\nvendor = "claude"\nroles = ["{role}"]\narc = "{ARC}"\n' for chair, role in (("c1", "ENG"), ("o1", "OC")))
UNSEATED = f'[chairs.c1]\nvendor = "claude"\nroles = ["ENG"]\narc = "{ARC}"\n'


class VoiceRoute(unittest.TestCase):
    CONFIG = SEATED

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.path = root / "voice.json"
        for patch in (mock.patch.object(voice, "PATH", self.path), mock.patch.object(config, "ROOM_ARC", ARC)):
            patch.start()
            self.addCleanup(patch.stop)
        was = roomconfig.freeze(roomconfig.parse(self.CONFIG))
        self.addCleanup(roomconfig.freeze, was)
        self.store, self.log = Store(), db.Log(root / "room.db")
        self.addCleanup(self.log.close)
        self.srv = make_server(self.store, "tok", port=0, room=mcp.Room(self.store, self.log, ARC))
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def request(self, path, body=None):
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-Room-Token": "tok", "Origin": self.url})
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def told(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "voice_changed"]


class Seated(VoiceRoute):
    def test_state_starts_at_the_default_then_follows_a_save_and_the_oc_is_told_once(self):
        self.assertEqual(self.request("/api/state")[1]["voice"]["source"], "default")
        code, echo = self.request("/api/voice", {"voice": "items_first"})
        self.assertEqual(code, 200)
        self.assertEqual((echo["voice"], echo["source"], echo["options"]), ("items_first", "state", voice.OPTIONS))
        self.assertTrue(echo["notice"]["told"])
        self.assertEqual(self.request("/api/state")[1]["voice"], {k: v for k, v in echo.items() if k != "notice"})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"voice": "items_first"})
        (ev,) = self.told()
        self.assertEqual((ev["to"], ev["meta"]["voice"]), (["o1"], "items_first"))

    def test_the_same_choice_again_tells_nobody(self):
        self.request("/api/voice", {"voice": "simple_technical"})
        code, echo = self.request("/api/voice", {"voice": "simple_technical"})
        self.assertEqual((code, echo["notice"]["told"]), (200, None))
        self.assertIn("did not change", echo["notice"]["why"])
        self.assertEqual(len(self.told()), 1)

    def test_bad_bodies_are_refused_by_name_and_write_nothing(self):
        for body, word in (({"voice": "items_first", "arc": "A"}, "arc"), ({}, "requires"), ({"voice": "loud"}, "voice must be one of"),
                           ({"voice": 5}, "voice must be one of"), ([], "takes")):
            with self.subTest(body=body):
                code, out = self.request("/api/voice", body)
                self.assertEqual(code, 400)
                self.assertIn(word, out["detail"])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.told(), [])

    def test_a_notice_that_fails_leaves_the_choice_saved_and_names_why(self):
        with mock.patch.object(voice, "tell_oc", side_effect=RuntimeError("boom")):
            code, echo = self.request("/api/voice", {"voice": "items_first"})
        self.assertEqual((code, echo["voice"], echo["notice"]["told"]), (200, "items_first", None))
        self.assertIn("boom", echo["notice"]["why"])
        self.assertEqual(voice.settings()["voice"], "items_first")


class Unseated(VoiceRoute):
    CONFIG = UNSEATED

    def test_with_no_oc_seated_it_saves_and_says_the_next_oc_gets_it_at_boot(self):
        code, echo = self.request("/api/voice", {"voice": "items_first"})
        self.assertEqual((code, echo["voice"], echo["notice"]["told"]), (200, "items_first", None))
        self.assertIn("no OC is seated", echo["notice"]["why"])
        self.assertEqual(self.told(), [])


if __name__ == "__main__":
    unittest.main()
