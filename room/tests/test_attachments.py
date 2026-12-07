"""The owner's attachments (oc room:5179): POST /api/attachment stores a pasted or dropped file where a chair can Read it,
/api/say carries it, and the chair's inbox names its path. A temp root; no live state is touched.

    python -m unittest room.tests.test_attachments
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import attachments, config, db, jsonstore, mcp, rules
from room.seating import Seating
from room.server import make_server
from room.store import Store

ARC = "T_arc"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        p = mock.patch.object(config, "ATTACHMENTS", self.dir / "attachments")
        p.start()
        self.addCleanup(p.stop)
        jsonstore._cache.clear()


class Store_(Base):
    def test_a_file_is_saved_whole_with_its_record(self):
        rec = attachments.save("C:\\Users\\sample\\shot.PNG", "image/png", PNG)
        self.assertEqual((rec["name"], rec["type"], rec["bytes"]), ("shot.PNG", "image/png", len(PNG)))
        self.assertEqual(pathlib.Path(rec["path"]).read_bytes(), PNG)
        self.assertTrue(pathlib.Path(rec["path"]).is_relative_to(self.dir / "attachments"))
        jsonstore._cache.clear()
        self.assertEqual(attachments.get(rec["id"])["path"], rec["path"], "a restart still finds it")

    def test_a_record_whose_stored_home_is_dead_resolves_under_the_current_root(self):
        """P36-17: a moved home keeps serving what it saved. The record still names the old folder, which no longer exists."""
        rec = attachments.save("shot.png", "image/png", PNG)
        dead = "C:\\projects\\sample\\tsar-room\\attachments\\" + pathlib.Path(rec["path"]).name
        index = jsonstore.load(self.dir / "attachments" / "index.json")
        index[rec["id"]]["path"] = dead
        jsonstore.write_atomic(self.dir / "attachments" / "index.json", index)
        jsonstore._cache.clear()
        self.assertFalse(pathlib.Path(dead).exists())
        self.assertEqual(attachments.get(rec["id"])["path"], rec["path"])
        self.assertEqual(attachments.for_message([rec["id"]])[0]["path"], rec["path"])
        (self.dir / "attachments" / pathlib.Path(rec["path"]).name).unlink()
        self.assertIsNone(attachments.get(rec["id"]), "a file that is gone is still gone")

    def test_a_stored_path_cannot_point_outside_the_attachments_root(self):
        rec = attachments.save("a.md", "text/markdown", b"# hi")
        index = jsonstore.load(self.dir / "attachments" / "index.json")
        index[rec["id"]]["path"] = "C:\\elsewhere\\..\\..\\Windows\\win.ini"
        jsonstore.write_atomic(self.dir / "attachments" / "index.json", index)
        jsonstore._cache.clear()
        self.assertIsNone(attachments.get(rec["id"]))

    def test_refusals_are_by_name(self):
        for name, data, status, word in (("x.exe", b"MZ", 400, ".exe"), ("noext", b"a", 400, "no extension"),
                                         ("", b"a", 400, "file name"), ("e.txt", b"", 400, "empty")):
            with self.subTest(name=name), self.assertRaises(attachments.AttachmentError) as c:
                attachments.save(name, None, data)
            self.assertEqual(c.exception.status, status)
            self.assertIn(word, c.exception.detail)
        with mock.patch.object(attachments, "MAX_BYTES", 10), self.assertRaises(attachments.AttachmentError) as c:
            attachments.save("big.txt", None, b"x" * 11)
        self.assertEqual(c.exception.status, 413)

    def test_a_message_names_only_ids_the_room_issued(self):
        rec = attachments.save("a.md", "text/markdown", b"# hi")
        self.assertEqual(attachments.for_message([rec["id"]])[0]["path"], rec["path"])
        self.assertEqual(attachments.for_message(None), [])
        for bad in (["../../state/room.token"], ["0123456789abcdef"], "abc", [rec["id"]] * 11):
            with self.subTest(bad=bad), self.assertRaises(attachments.AttachmentError):
                attachments.for_message(bad)

    def test_a_chair_may_read_where_it_is_saved_and_that_is_not_under_state(self):
        rec = attachments.save("shot.png", "image/png", PNG)
        self.assertFalse(pathlib.Path(rec["path"]).is_relative_to(config.STATE))
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        live = config.ROOM_HOME / "attachments" / "0123456789abcdef.png"         # where the daemon keeps them
        v = r.evaluate("Read", {"file_path": str(live)}, str(config.REPO), str(config.REPO), chair="cc6")
        self.assertEqual(v["disposition"], "allow", v)


class Route(Base):
    def setUp(self):
        super().setUp()
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        seating = Seating(self.dir / "seating.json", chairs=("c1",), arc=ARC)
        self.srv = make_server(self.store, "tok", port=0, room=self.room, seating=seating)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, path, data, ctype="application/json", origin=True):
        headers = {"X-Room-Token": "tok", "Content-Type": ctype, **({"Origin": self.url} if origin else {})}
        req = urllib.request.Request(self.url + path, method="POST", headers=headers,
                                     data=data if isinstance(data, bytes) else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_upload_then_say_carries_it_to_the_chairs_inbox(self):
        code, rec = self.post("/api/attachment?name=screen.png", PNG, "image/png")
        self.assertEqual(code, 200, rec)
        code, out = self.post("/api/say", {"chair": "c1", "body": "look at this", "attachments": [rec["id"]]})
        self.assertEqual(code, 200, out)
        ev = self.store.events[out["id"]]
        self.assertEqual([a["path"] for a in ev["attachments"]], [rec["path"]])
        self.assertIn(f"[attachment: screen.png (image/png, {len(PNG)} bytes) at {rec['path']}]", ev["body"])
        box = mcp.handle(self.room, "c1", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "inbox", "arguments": {}}})["result"]["structuredContent"]
        self.assertEqual(box["events"][0]["attachments"][0]["path"], rec["path"])
        durable = next(e for e in self.log.since(0) if e["id"] == out["id"])
        self.assertEqual(durable["attachments"][0]["id"], rec["id"], "durable: the log keeps it")

    def test_a_file_alone_is_a_message_and_a_bad_id_is_refused(self):
        _, rec = self.post("/api/attachment?name=notes.txt", b"hello", "text/plain")
        code, out = self.post("/api/say", {"chair": "c1", "attachments": [rec["id"]]})
        self.assertEqual(code, 200, out)
        code, out = self.post("/api/say", {"chair": "c1", "body": "x", "attachments": ["ffffffffffffffff"]})
        self.assertEqual(code, 400)
        self.assertIn("no attachment", out["detail"])
        self.assertEqual(self.post("/api/say", {"chair": "c1"})[0], 400, "no body and no file")

    def test_upload_refusals(self):
        self.assertEqual(self.post("/api/attachment?name=a.png", PNG, "image/png", origin=False)[0], 403)
        code, out = self.post("/api/attachment?name=run.exe", b"MZ", "application/octet-stream")
        self.assertEqual(code, 400)
        self.assertIn(".exe", out["detail"])
        with mock.patch.object(attachments, "MAX_BYTES", 16):
            self.assertEqual(self.post("/api/attachment?name=big.txt", b"x" * 17, "text/plain")[0], 413)


if __name__ == "__main__":
    unittest.main()
