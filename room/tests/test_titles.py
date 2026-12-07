"""Chair titles (oc room:5029): POST /api/chair/title, mcp__room__title, the roster's `title`, and the log line for each
change. A temp titles file; no live state is touched.

    python -m unittest room.tests.test_titles
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from room import db, jsonstore, mcp, seats, titles
from room.occupancy import Principal
from room.server import make_server
from room.store import Store
from room.tests.test_seats import CFG, NOW, Store as SeatStore


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = pathlib.Path(self._tmp.name)
        saved = titles.PATH
        titles.PATH = tmp / "chair_titles.json"
        self.addCleanup(setattr, titles, "PATH", saved)
        jsonstore._cache.clear()
        self.store = Store()
        self.store.set_roster([{"chair": "oc", "instance": "oc", "session_id": "s-oc"}])
        self.log = db.Log(tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")

    def title_events(self):
        return [(e["from"], e["meta"]["chair"], e["meta"]["title"]) for e in self.log.since(0)
                if (e.get("meta") or {}).get("event") == "title"]

    def roster_title(self, chair):
        return seats.annotate([{"origin": None, "chair": chair, "vendor": "claude", "session_id": "s-x", "arc": None,
                                "last_event_age_s": 5}], SeatStore([]), CFG, {}, NOW)[0]["title"]


class Rules(Base):
    def test_trimmed_capped_one_line_and_blank_clears(self):
        self.assertEqual(titles.set_title("oc", "  Running the Desk  "), "Running the Desk")
        self.assertEqual(titles.set_title("oc", "x" * 120), "x" * 120)
        for bad, word in (("x" * 121, "most is 120"), ("a\nb", "one line"), ("a\tb", "one line"), (7, "string")):
            with self.subTest(bad=bad), self.assertRaises(titles.TitleError) as c:
                titles.set_title("oc", bad)
            self.assertIn(word, str(c.exception))
        self.assertEqual(titles.of("oc"), "x" * 120, "a refusal changes nothing")
        self.assertIsNone(titles.set_title("oc", "   "))
        self.assertIsNone(titles.of("oc"))

    def test_per_chair_so_a_new_generation_inherits_it_and_it_survives_a_restart(self):
        titles.set_title("oc", "Running the Desk")
        jsonstore._cache.clear()                                         # a fresh daemon reading the file again
        self.assertEqual(titles.of("oc"), "Running the Desk")
        self.assertEqual(titles.of("oc.prev"), "Running the Desk", "the chair's, not the occupant's")
        self.assertEqual(self.roster_title("oc"), "Running the Desk")
        self.assertIsNone(self.roster_title("cc5"), "unset is null: the page shows its own fallback")


class Tool(Base):
    def call(self, who, args):
        return mcp.handle(self.room, who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "title", "arguments": args}})["result"]

    def test_a_chair_sets_only_its_own_and_it_is_logged(self):
        r = self.call(Principal("oc", 4), {"title": " Running the Desk "})
        self.assertFalse(r["isError"], r)
        self.assertEqual(r["structuredContent"], {"chair": "oc", "title": "Running the Desk"})
        self.assertEqual(titles.of("oc"), "Running the Desk")
        other = self.call("oc", {"title": "x", "chair": "cc5"})
        self.assertTrue(other["isError"], "there is no way to name another chair")
        self.assertIn("chair", other["content"][0]["text"])
        self.assertIsNone(titles.of("cc5"))
        self.assertEqual(self.title_events(), [("oc", "oc", "Running the Desk")])

    def test_a_bad_title_is_refused_and_nothing_is_logged(self):
        r = self.call("oc", {"title": "x" * 121})
        self.assertTrue(r["isError"])
        self.assertIn("most is 120", r["content"][0]["text"])
        self.assertEqual(self.title_events(), [])

    def test_a_predecessor_may_not_set_it(self):
        self.room.occupancy = None
        with self.assertRaises(mcp.ToolError):
            self.room.call(Principal("oc", 3, "prev"), "title", {"title": "x"})
        self.assertIsNone(titles.of("oc"))


class Route(Base):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.store, "tok", port=0, room=self.room)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, body, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok", **({"Origin": self.url} if origin else {})}
        req = urllib.request.Request(self.url + "/api/chair/title", method="POST", data=json.dumps(body).encode(),
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_owner_sets_it_gets_the_stored_value_back_and_it_is_logged(self):
        self.assertEqual(self.post({"chair": "oc", "title": "  Running the Desk  "}),
                         (200, {"chair": "oc", "title": "Running the Desk"}))
        self.assertEqual(self.post({"chair": "oc", "title": ""}), (200, {"chair": "oc", "title": None}))
        self.assertEqual(self.title_events(), [("jake", "oc", "Running the Desk"), ("jake", "oc", None)])

    def test_refusals_are_by_name_and_change_nothing(self):
        for body, status, word in (({"chair": "oc", "title": "x", "session_id": "s"}, 400, "session_id"),
                                   ({"chair": "oc"}, 400, "needs title"),
                                   ({"chair": "oc", "title": "x" * 121}, 400, "most is 120"),
                                   ({"chair": "nobody", "title": "x"}, 404, "nobody")):
            with self.subTest(body=body):
                got, out = self.post(body)
                self.assertEqual(got, status)
                self.assertIn(word, out["detail"])
        self.assertEqual(self.post({"chair": "oc", "title": "x"}, origin=False)[0], 403)
        self.assertIsNone(titles.of("oc"))
        self.assertEqual(self.title_events(), [])


if __name__ == "__main__":
    unittest.main()
