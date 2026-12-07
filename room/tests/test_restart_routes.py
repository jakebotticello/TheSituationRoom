"""oc#256: POST/GET /api/rooms/restart and the lifecycle routes that refuse while a restart is in flight.

    python -m unittest room.tests.test_restart_routes
"""
import json
import pathlib
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room.room_tasks import RoomTaskError
from room.server import make_server
from room.store import Store
from room.tests.test_rooms_routes import ROOM_B, TSAR, isolate_marker


class Restart(unittest.TestCase):
    def setUp(self):
        isolate_marker(self)                     # never the real fleet marker on this machine
        self.srv = make_server(Store(), "tok", port=0)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        load = mock.patch("room.server.registry.load", return_value={"tsar": TSAR, "roomb": ROOM_B})
        load.start()
        self.addCleanup(load.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = pathlib.Path(folder.name) / "restart.json"
        patch = mock.patch("room.room_tasks.receipt_path", return_value=self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def request(self, path, body=None, token="tok"):
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-Room-Token": token,
                                              "Origin": self.url})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def in_flight(self):
        self.path.write_text(json.dumps({"op_id": "op1", "state": "running", "ts": time.time()}))

    def test_202_comes_only_after_the_launch_returned_and_names_the_operation(self):
        calls = []
        with mock.patch("room.server.room_tasks.launch_restart",
                        side_effect=lambda room_id: calls.append(room_id) or {"op_id": "abc", "room_id": room_id}):
            for room_id in ("tsar", "roomb"):                   # self and peer take the same path
                code, out = self.request("/api/rooms/restart", {"id": room_id})
                self.assertEqual((code, out["restarting"], out["op_id"], out["room"]["id"]), (202, True, "abc", room_id))
        self.assertEqual(calls, ["tsar", "roomb"])

    def test_a_launch_failure_is_409_by_name_and_never_a_202(self):
        with mock.patch("room.server.room_tasks.launch_restart", side_effect=RoomTaskError("the Scheduler did not start it")):
            code, out = self.request("/api/rooms/restart", {"id": "tsar"})
        self.assertEqual(code, 409)
        self.assertIn("Scheduler did not start", out["detail"])

    def test_token_unknown_id_and_extra_keys_are_refused_before_any_launch(self):
        with mock.patch("room.server.room_tasks.launch_restart") as launch:
            self.assertEqual(self.request("/api/rooms/restart", {"id": "tsar"}, token="wrong")[0], 403)
            self.assertEqual(self.request("/api/rooms/restart", {"id": "nope"})[0], 404)
            self.assertEqual(self.request("/api/rooms/restart", {"id": "tsar", "force": True})[0], 400)
        launch.assert_not_called()

    def test_a_second_restart_while_the_first_is_inside_the_launch_is_409(self):
        inside, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(action, room_id):
            inside.set()
            release.wait(5)
            return {"id": room_id}

        with mock.patch("room.room_tasks._run", side_effect=slow):
            first = threading.Thread(target=self.request, args=("/api/rooms/restart", {"id": "roomb"}))
            first.start()
            self.assertTrue(inside.wait(5))
            code, out = self.request("/api/rooms/restart", {"id": "roomb"})
            self.assertEqual(code, 409)
            self.assertIn("in flight", out["detail"])
            release.set()
            first.join(5)
        self.assertEqual(self.request("/api/rooms/restart", {"id": "roomb"})[0], 409)   # the receipt still reads accepted

    def test_start_refuses_while_a_restart_is_in_flight(self):
        self.in_flight()
        with mock.patch("room.server.room_tasks.start") as start:
            self.assertEqual(self.request("/api/rooms/start", {"id": "roomb"})[0], 409)
        start.assert_not_called()

    def test_get_serves_the_receipt_and_what_answers_now(self):
        self.in_flight()
        code, out = self.request("/api/rooms/restart?id=tsar")
        self.assertEqual((code, out["receipt"]["op_id"], out["live"]["room_id"]), (200, "op1", "tsar"))
        self.assertEqual(out["live"]["boot_id"], self.srv.store.boot_id)
        with socket.socket() as probe:                       # a peer whose port nothing listens on
            probe.bind(("127.0.0.1", 0))
            dead = probe.getsockname()[1]
        with mock.patch("room.server.registry.load", return_value={"tsar": TSAR, "roomb": dict(ROOM_B, port=dead)}):
            code, out = self.request("/api/rooms/restart?id=roomb")
        self.assertEqual((code, out["live"]), (200, None))
        self.assertEqual(self.request("/api/rooms/restart?id=nope")[0], 404)


if __name__ == "__main__":
    unittest.main()
