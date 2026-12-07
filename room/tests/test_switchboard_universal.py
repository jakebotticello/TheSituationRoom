"""P21-5: the switchboard's universal snapshot routes, against a fake router (not wired to switchboard.py yet)."""

import json
import pathlib
import contextlib
import io
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import switchboard, switchboard_creds as creds, switchboard_universal as routes, universal_apply, universal_snapshot as snap
from room.flags import SWITCHBOARD_KEYS, Flags
from room.tests.test_universal_snapshot import bodies
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule


class Routes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.table = snap.publish(self.root, bodies(), "src", "2026-10-18T00:00:00Z")
        self.registered = {}
        routes.register_routes(lambda method, path, handler, *, auth: self.registered.update({(method, path): (handler, auth)}),
                               self.root)

    def get(self, path, **query):
        handler, auth = self.registered[("GET", path)]
        return handler(types.SimpleNamespace(query=query), None)

    def test_both_routes_are_get_only_and_auth_room(self):
        self.assertEqual({k: v[1] for k, v in self.registered.items()},
                         {("GET", "/api/universal"): "room", ("GET", "/api/universal/body"): "room"})

    def test_the_table_is_the_selected_verified_snapshot(self):
        status, headers, body = self.get("/api/universal")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), self.table)

    def test_a_body_comes_with_its_recorded_hash(self):
        status, headers, body = self.get("/api/universal/body", id=self.table["id"], name="OWNER-RULES.md")
        self.assertEqual((status, body), (200, b"rules v1\n"))
        row = next(f for f in self.table["files"] if f["name"] == "OWNER-RULES.md")
        self.assertEqual(headers["X-Sha256"], row["sha256"])

    def test_a_name_outside_the_table_or_a_bad_request_never_reaches_a_path(self):
        for query, want in (({"id": self.table["id"], "name": "../x"}, 404), ({"id": self.table["id"], "name": "Nope.md"}, 404),
                            ({"id": self.table["id"], "name": "current.txt"}, 404), ({"id": "../../etc", "name": "a"}, 400),
                            ({"id": self.table["id"]}, 400), ({"name": "BOOT.md"}, 400), ({"id": "0" * 16, "name": "BOOT.md"}, 404)):
            with self.subTest(query):
                self.assertEqual(self.get("/api/universal/body", **query)[0], want)

    def refused(self, path, **query):
        """-> (status, parsed body, stderr) of a GET whose refusal is expected."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status, _, body = self.get(path, **query)
        return status, json.loads(body), err.getvalue()

    def test_a_damaged_store_refuses_with_a_client_safe_body_and_the_detail_on_stderr(self):
        (self.root / self.table["id"] / "BOOT.md").write_bytes(b"damaged")
        for path, query in (("/api/universal/body", {"id": self.table["id"], "name": "BOOT.md"}), ("/api/universal", {})):
            with self.subTest(path):
                status, body, err = self.refused(path, **query)
                self.assertEqual((status, body), (500, {"error": "universal snapshot unavailable"}))
                self.assertIn("does not match", err)
                self.assertIn(str(self.root), err)

    def test_no_store_is_a_500_not_a_hang_and_names_no_path(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status, _, body = routes.table_handler(self.root / "none")(types.SimpleNamespace(query={}), None)
        self.assertEqual((status, json.loads(body)), (500, {"error": "universal snapshot unavailable"}))
        self.assertIn(str(self.root), err.getvalue())

    def test_the_other_refusals_name_no_path_either(self):
        for query, want in (({"id": "0" * 16, "name": "BOOT.md"}, "no such universal snapshot"),
                            ({"id": self.table["id"], "name": "Nope.md"}, "no such file in that universal snapshot")):
            with self.subTest(query):
                status, body, _ = self.refused("/api/universal/body", **query)
                self.assertEqual((status, body), (404, {"error": want}))

    def test_bytes_that_change_after_the_verify_are_not_served(self):
        real = snap.verify

        def verify_then_damage(folder, *args, **kwargs):
            table = real(folder, *args, **kwargs)
            (self.root / self.table["id"] / "BOOT.md").write_bytes(b"swapped after verify")
            return table

        with mock.patch.object(snap, "verify", verify_then_damage):
            status, body, err = self.refused("/api/universal/body", id=self.table["id"], name="BOOT.md")
        self.assertEqual((status, body), (500, {"error": "universal snapshot unavailable"}))
        self.assertIn("changed after it was verified", err)


ROOM_TOKEN = "a" * 40


class Wired(unittest.TestCase):
    """The `universal` switchboard flag: dark by default, and on it serves the verified table and body to a room's bearer."""

    def serve(self, on):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.table = snap.publish(root / "store", bodies(), universal_apply.SOURCE_LABEL, "2026-10-18T00:00:00Z")
        (root / "secret" / "room").mkdir(parents=True)
        (root / "secret" / "room" / "alpha.token").write_text(ROOM_TOKEN, encoding="ascii")
        flags = Flags({name: name == "universal" and on for name in SWITCHBOARD_KEYS}, {name: "default" for name in SWITCHBOARD_KEYS})
        patch = mock.patch.object(universal_apply, "default_root", lambda: root / "store")
        patch.start()
        self.addCleanup(patch.stop)
        srv = switchboard.Switchboard(port=0, credentials=creds.Store(root / "secret", registered=lambda: {"alpha"}), flags=flags)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"

    def get(self, path, token=None):
        req = urllib.request.Request(self.base + path, headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_off_both_routes_are_404(self):
        self.serve(on=False)
        self.assertEqual(self.get("/api/universal", ROOM_TOKEN)[0], 404)
        self.assertEqual(self.get("/api/universal/body?id=0123456789abcdef&name=BOOT.md", ROOM_TOKEN)[0], 404)

    def test_on_a_missing_or_wrong_bearer_is_401_and_a_room_bearer_gets_the_verified_table_and_body(self):
        self.serve(on=True)
        body = f"/api/universal/body?id={self.table['id']}&name=BOOT.md"
        for path in ("/api/universal", body):
            with self.subTest(path):
                self.assertEqual(self.get(path)[0], 401)
                self.assertEqual(self.get(path, "b" * 40)[0], 401)
        self.assertEqual(json.loads(self.get("/api/universal", ROOM_TOKEN)[1]), self.table)
        self.assertEqual(self.get(body, ROOM_TOKEN), (200, b"boot\n"))


if __name__ == "__main__":
    unittest.main()
