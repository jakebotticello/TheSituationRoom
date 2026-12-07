"""R3 browser-token rotation: the first boot with no `.r3` marker replaces whatever token is on disk (and never adopts a
legacy copy), the marker follows the token, and every later boot reuses. Synthetic tokens in temp dirs only; no live token is read.
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import canon, db, mcp, roomconfig
from room.runtime import TOKEN_RE, load_or_make_token
from room.server import make_server
from room.store import Store
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

OLD = "o" * 43


class Rotation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.path = self.dir / "room.token"
        self.marker = self.dir / "room.token.r3"

    def test_a_valid_token_with_no_marker_is_replaced_and_the_marker_follows(self):
        self.path.write_text(OLD, encoding="utf-8")
        token, note = load_or_make_token(self.path)
        self.assertNotEqual(token, OLD)
        self.assertTrue(TOKEN_RE.match(token))
        self.assertEqual(self.path.read_text(encoding="utf-8"), token)
        self.assertTrue(self.marker.exists())
        self.assertIn("rotated", note)

    def test_the_next_boot_reuses_it(self):
        first, _ = load_or_make_token(self.path)
        again, note = load_or_make_token(self.path)
        self.assertEqual(again, first)
        self.assertIn("reused", note)

    def test_a_missing_token_with_no_file_at_all_is_made_once(self):
        token, _ = load_or_make_token(self.path)
        self.assertTrue(TOKEN_RE.match(token) and self.marker.exists())

    def test_a_legacy_copy_beside_it_is_never_adopted(self):
        (self.dir / "legacy").mkdir()
        (self.dir / "legacy" / "room.token").write_text(OLD, encoding="utf-8")
        token, _ = load_or_make_token(self.path)
        self.assertNotEqual(token, OLD)
        self.assertNotIn(OLD, self.path.read_text(encoding="utf-8"))

    def test_marker_present_with_the_token_missing_or_corrupt_makes_a_new_one(self):
        first, _ = load_or_make_token(self.path)
        for label, damage in (("missing", lambda: self.path.unlink()), ("corrupt", lambda: self.path.write_text("short!", encoding="utf-8")),
                              ("empty", lambda: self.path.write_text("", encoding="utf-8"))):
            damage()
            token, note = load_or_make_token(self.path)
            self.assertTrue(TOKEN_RE.match(token), label)
            self.assertNotEqual(token, first, label)
            self.assertIn("regenerated", note, label)
            self.assertEqual(self.path.read_text(encoding="utf-8"), token, label)
            first = token

    def test_a_crash_between_the_token_write_and_the_marker_rotates_again(self):
        real = canon.write_atomic

        def flaky(path, data):
            if path.endswith(".r3"):
                raise OSError("disk full")
            real(path, data)
        self.path.write_text(OLD, encoding="utf-8")
        with mock.patch.object(canon, "write_atomic", flaky), self.assertRaises(OSError):
            load_or_make_token(self.path)
        self.assertFalse(self.marker.exists())
        half = self.path.read_text(encoding="utf-8")
        self.assertNotEqual(half, OLD)
        token, note = load_or_make_token(self.path)
        self.assertNotEqual(token, half)
        self.assertIn("rotated", note)
        self.assertTrue(self.marker.exists())

    def test_a_failed_token_write_aborts_and_leaves_no_marker(self):
        self.path.write_text(OLD, encoding="utf-8")
        with mock.patch.object(canon, "write_atomic", side_effect=OSError("denied")), self.assertRaises(OSError):
            load_or_make_token(self.path)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.path.read_text(encoding="utf-8"), OLD)

    def test_the_server_rejects_the_old_token_and_takes_the_new_one(self):
        self.path.write_text(OLD, encoding="utf-8")
        new, _ = load_or_make_token(self.path)
        store, log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(log.close)
        was = roomconfig.freeze(roomconfig.parse('[chairs.o1]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n'))
        self.addCleanup(roomconfig.freeze, was)
        srv = make_server(store, new, port=0, room=mcp.Room(store, log, "T_arc"))
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{srv.server_address[1]}"
        srv.origin = origin

        def status(token):
            """A POST is where the token is checked; an empty body passes auth and is refused by name after it."""
            req = urllib.request.Request(origin + "/api/cmds/clear", method="POST", data=b"{}",
                                         headers={"Content-Type": "application/json", "X-Room-Token": token, "Origin": origin})
            try:
                urllib.request.urlopen(req, timeout=15)
            except urllib.error.HTTPError as e:
                json.loads(e.read())
                return e.code
            return 200
        self.assertEqual(status(OLD), 403)
        self.assertNotEqual(status(new), 403)


if __name__ == "__main__":
    unittest.main()
