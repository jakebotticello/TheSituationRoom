"""Hide project changes presentation without deleting relay or project state."""
import json
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import arcid, config, hidden_arcs
from room.server import make_server
from room.store import Store


class HideProject(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        for module, name in ((arcid, "arc_identity.json"), (hidden_arcs, "hidden_arcs.json")):
            patch = mock.patch.object(module, "PATH", root / name)
            patch.start()
            self.addCleanup(patch.stop)
        arcid.create("PROJECT_B", "Project B")
        self.store = Store()
        self.store.set_arcs([{"arc": "RELAY_ONLY", "writable": False}])
        self.srv = make_server(self.store, "tok", port=0)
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

    def test_hide_and_restore_filter_both_project_list_and_dropdown_source(self):
        status, echo = self.request("/api/arc/visibility", {"arc": "PROJECT_B", "hidden": True})
        self.assertEqual((status, echo["arc"], echo["hidden"]), (200, "PROJECT_B", True))
        self.assertIn("Relay files and room history remain", echo["retained"])
        state = self.request("/api/state")[1]
        self.assertNotIn("PROJECT_B", [row["arc"] for row in state["arcs"]])
        self.assertEqual([row["arc"] for row in state["hidden_arcs"]], ["PROJECT_B"])
        self.assertEqual(state["hidden_arcs"][0]["project_name"], "Project B")
        self.assertIn("RELAY_ONLY", [row["arc"] for row in state["arcs"]])
        self.assertIsNotNone(arcid.project("PROJECT_B"))
        self.assertNotIn("PROJECT_B", [row["arc"] for row in Store().state()["arcs"]])  # persisted across stores
        status, echo = self.request("/api/arc/visibility", {"arc": "PROJECT_B", "hidden": False})
        self.assertEqual((status, echo["hidden"]), (200, False))
        self.assertIn("PROJECT_B", [row["arc"] for row in self.request("/api/state")[1]["arcs"]])

    def test_unknown_keys_room_arc_and_chair_arc_are_refused_without_writing(self):
        for body, status, word in (({"arc": "PROJECT_B", "hidden": True, "delete": True}, 400, "delete"),
                                   ({"arc": "UNKNOWN", "hidden": True}, 404, "UNKNOWN"),
                                   ({"arc": config.ROOM_ARC, "hidden": True}, 409, "own arc")):
            with self.subTest(body=body):
                code, out = self.request("/api/arc/visibility", body)
                self.assertEqual(code, status)
                self.assertIn(word, out["detail"])
        with mock.patch("room.server.roomconfig.current", return_value=types.SimpleNamespace(
                chairs={"b1": types.SimpleNamespace(arc="PROJECT_B")})):
            code, out = self.request("/api/arc/visibility", {"arc": "PROJECT_B", "hidden": True})
        self.assertEqual(code, 409)
        self.assertIn("b1", out["detail"])
        self.assertEqual(hidden_arcs.load(), set())


if __name__ == "__main__":
    unittest.main()
