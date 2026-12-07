"""The two routes for a headless chair (oc room:1686, piece 1): GET /api/chair/<chair>/feed (SSE) and POST
/api/chair/keys. A fake occupancy and a real Feed on disk; no process runs here.
"""
import base64
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import feed, shim
from room.occupancy import Occupancy
from room.server import make_server
from room.store import Store

TOKEN = "t"


class Ref:
    def __init__(self, handle):
        self.handle = handle
        self.generation = handle.get("generation") if isinstance(handle, dict) else None


class Occ:
    # The real "still the same chair" check (occ W1), so these routes test what the room does, not a copy of it.
    current_ref = Occupancy.current_ref

    def __init__(self, refs):
        self.refs = refs
        self._lock = threading.RLock()

    def ref(self, chair):
        return self.refs.get(chair)

    def _chair(self, chair):             # Occupancy.current_ref's own lock
        return self._lock

    def chair_lock(self, chair):
        return self._lock


class FakePty:
    size = (100, 30)

    def resize(self, cols, rows):
        self.size = (cols, rows)


class Routes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.feed = shim.Feed(self.dir, FakePty())
        self.addCleanup(self.feed.close)
        self.feed.write(b"\x1b[2JHELLO")
        self.occ = Occ({"cc9": Ref({"key": "cc9.g1", "generation": 1, "dir": str(self.dir)}), "cx9": Ref(object())})
        self.srv = make_server(Store(), TOKEN, port=0, occupancy=self.occ)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url      # bound on port 0, the server names itself :0; the live room's port is fixed
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def first_event(self, path, headers=None):
        req = urllib.request.Request(self.url + path, headers={"X-Room-Token": TOKEN, **(headers or {})})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertTrue(r.headers["Content-Type"].startswith("text/event-stream"))
            fields = {}
            for raw in r:
                line = raw.decode("utf-8").rstrip("\n")
                if not line:
                    return fields
                k, _, v = line.partition(": ")
                fields[k] = v

    def post(self, body, token=TOKEN, origin=True):
        headers = {"Content-Type": "application/json", **({"X-Room-Token": token} if token else {})}
        if origin is True:
            headers["Origin"] = self.url
        elif origin:
            headers["Origin"] = origin
        req = urllib.request.Request(self.url + "/api/chair/keys", data=json.dumps(body).encode(), method="POST",
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_feed_streams_the_screen_with_its_cursor_as_the_event_id(self):
        ev = self.first_event("/api/chair/cc9/feed")
        self.assertEqual(ev["event"], "feed")
        data = json.loads(ev["data"])
        self.assertEqual((base64.b64decode(data["data"]), data["reset"], data["cols"]), (b"\x1b[2JHELLO", True, 100))
        self.assertEqual(ev["id"], data["cursor"])
        self.assertEqual(data["generation"], 1)                  # what /api/chair/keys must echo back (cxw F1)

    def test_the_feed_event_says_whether_a_terminal_sits_behind_the_screen(self):
        """orch#240: a pane seat is writable; a stream seat (class attribute on a dict) and a Codex view dict (a key) are read-only."""
        class Stream(dict):
            readonly_screen = True
        self.occ.refs["st9"] = Ref(Stream(key="st9.g1", generation=1, dir=str(self.dir)))
        self.occ.refs["cv9"] = Ref({"key": "cv9.g1", "generation": 1, "dir": str(self.dir), "readonly_screen": True})
        got = {c: json.loads(self.first_event(f"/api/chair/{c}/feed")["data"])["readonly_screen"] for c in ("cc9", "st9", "cv9")}
        self.assertEqual(got, {"cc9": False, "st9": True, "cv9": True})
        self.assertEqual(self.post({"chair": "st9", "generation": 1, "keys": "x"})[0], 404)     # keys() still refuses the stream seat

    def test_a_reconnect_resumes_from_last_event_id(self):
        cursor = json.loads(self.first_event("/api/chair/cc9/feed")["data"])["cursor"]
        self.feed.write(b" MORE")
        data = json.loads(self.first_event("/api/chair/cc9/feed", {"Last-Event-ID": cursor})["data"])
        self.assertEqual((base64.b64decode(data["data"]), data["reset"]), (b" MORE", False))

    def test_a_chair_with_no_pane_is_404_before_any_stream(self):
        for chair in ("cx9", "nobody"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(urllib.request.Request(self.url + f"/api/chair/{chair}/feed", headers={"X-Room-Token": TOKEN}), timeout=10)
            self.assertEqual(cm.exception.code, 404, chair)
            self.assertIn(chair, json.loads(cm.exception.read())["detail"])

    def test_keys_need_the_browser_token_and_exactly_chair_generation_and_keys(self):
        self.assertEqual(self.post({"chair": "cc9", "generation": 1, "keys": "\r"}, token=None)[0], 403)
        self.assertEqual(self.post({"chair": "cc9", "keys": "\r"})[0], 400)             # no generation
        self.assertEqual(self.post({"chair": "cc9", "generation": 1, "keys": "\r", "enter": True})[0], 400)
        self.assertEqual(self.post({"chair": "cx9", "generation": 1, "keys": "\r"})[0], 404)

    def test_keys_need_the_rooms_own_origin_present(self):
        """cxw F2: every other POST lets an absent Origin through; this one types into any chair, so it does not."""
        sent = []
        with mock.patch.object(feed.shim, "keys", lambda h, raw: sent.append(raw) or {"bytes": 1}):
            absent = self.post({"chair": "cc9", "generation": 1, "keys": "\r"}, origin=None)
            foreign = self.post({"chair": "cc9", "generation": 1, "keys": "\r"}, origin="http://evil.example")
            ok = self.post({"chair": "cc9", "generation": 1, "keys": "\r"})
        self.assertEqual((absent[0], foreign[0], ok[0]), (403, 403, 200))
        self.assertIn("Origin", absent[1]["detail"])
        self.assertEqual(sent, ["\r"], "only the request with the room's origin reached a pane")

    def test_keys_for_a_generation_that_is_no_longer_current_are_refused_409(self):
        """cxw F1: The owner presses Enter on generation 1's dialog just as a respawn makes generation 2 current."""
        sent = []
        self.occ.refs["cc9"] = Ref({"key": "cc9.g2", "generation": 2, "dir": str(self.dir)})
        with mock.patch.object(feed.shim, "keys", lambda h, raw: sent.append(h["key"]) or {"bytes": 1}):
            stale = self.post({"chair": "cc9", "generation": 1, "keys": "\r"})
            current = self.post({"chair": "cc9", "generation": 2, "keys": "\r"})
        self.assertEqual((stale[0], current[0]), (409, 200))
        self.assertIn("generation 2, not 1", stale[1]["detail"])
        self.assertEqual(sent, ["cc9.g2"], "the stale Enter never reached the new occupant")

    def test_keys_reach_the_chairs_own_pane(self):
        sent = []
        with mock.patch.object(feed.shim, "keys", lambda h, raw: sent.append((h["key"], raw)) or {"bytes": len(raw)}):
            status, body = self.post({"chair": "cc9", "generation": 1, "keys": "\x1b[B\r"})
        self.assertEqual((status, body, sent), (200, {"bytes": 4}, [("cc9.g1", "\x1b[B\r")]))

    def test_a_pane_that_will_not_answer_is_502(self):
        def refuse(h, raw):
            raise shim.ShimError("chair 'cc9.g1' is not listening")
        with mock.patch.object(feed.shim, "keys", refuse):
            status, body = self.post({"chair": "cc9", "generation": 1, "keys": "\r"})
        self.assertEqual(status, 502)
        self.assertIn("not listening", body["detail"])


class RoleOcc:
    """A chair's occupants by role, as Occupancy holds them: current, candidate and predecessor."""

    def __init__(self, refs):
        self.refs = refs
        self._lock = threading.RLock()

    def ref(self, chair, role="current"):
        return (self.refs.get(chair) or {}).get(role)

    def chair_lock(self, chair):
        return self._lock


class CandidateScreen(unittest.TestCase):
    """oc#97 (cxc2 room:42935, oc g59 42948): oc g60 hung unbooted for an hour and no seat could see its screen, because
    the feed shows only the CURRENT occupant. POST /api/chair/screen reads ONE generation's pane, read-only, for the owner."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = pathlib.Path(self._tmp.name)
        self.feeds = {}
        for g, text in ((1, b"G1 WORKING"), (2, b"\x1b[2JDo you trust the files in this folder?")):
            (base / f"g{g}").mkdir()
            self.feeds[g] = shim.Feed(base / f"g{g}", FakePty())
            self.addCleanup(self.feeds[g].close)
            self.feeds[g].write(text)
        handle = lambda g: {"key": f"oc.g{g}", "generation": g, "dir": str(base / f"g{g}")}   # noqa: E731
        self.occ = RoleOcc({"oc": {"current": Ref(handle(1)), "candidate": Ref(handle(2))}})
        self.srv = make_server(Store(), TOKEN, port=0, occupancy=self.occ)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, body, headers=None):
        h = {"Content-Type": "application/json", "X-Room-Token": TOKEN, "Origin": self.url, **(headers or {})}
        h = {k: v for k, v in h.items() if v is not None}
        req = urllib.request.Request(self.url + "/api/chair/screen", data=json.dumps(body).encode(), method="POST",
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_owner_reads_the_candidate_by_its_generation_while_its_predecessor_is_current(self):
        status, body = self.post({"chair": "oc", "generation": 2})
        self.assertEqual((status, body["generation"]), (200, 2))
        self.assertIn(b"Do you trust the files", base64.b64decode(body["data"]))
        status, body = self.post({"chair": "oc", "generation": 1})
        self.assertEqual(base64.b64decode(body["data"]), b"G1 WORKING")

    def test_a_cursor_reads_only_what_is_new(self):
        first = self.post({"chair": "oc", "generation": 2})[1]
        self.feeds[2].write(b" > Yes")
        status, body = self.post({"chair": "oc", "generation": 2, "cursor": first["cursor"]})
        self.assertEqual((status, base64.b64decode(body["data"]), body["reset"]), (200, b" > Yes", False))

    def test_a_generation_the_chair_does_not_hold_is_404_naming_both_and_never_the_current(self):
        status, body = self.post({"chair": "oc", "generation": 7})
        self.assertEqual(status, 404)
        for part in ("generation 7", "current 1", "candidate 2"):
            self.assertIn(part, body["detail"])
        self.assertNotIn("data", body)

    def test_a_chair_s_bearer_is_refused(self):
        """Screen text can hold a secret (cxc2 26943): the owner's browser token only, never a chair's own credential."""
        status, _ = self.post({"chair": "oc", "generation": 2},
                              {"X-Room-Token": None, "Authorization": "Bearer chair-token", "X-Room-Chair": "cc1"})
        self.assertEqual(status, 403)

    def test_it_needs_the_rooms_origin_and_exactly_its_keys(self):
        self.assertEqual(self.post({"chair": "oc", "generation": 2}, {"Origin": None})[0], 403)
        self.assertEqual(self.post({"chair": "oc", "generation": 2, "keys": "\r"})[0], 400)
        self.assertEqual(self.post({"chair": "oc", "generation": "2"})[0], 400)

    def test_the_alarm_s_page_reads_that_generation_and_has_no_way_to_type(self):
        """web/screen.html, the not_going link: it polls THIS route with the generation from its query, and carries no
        keys, no Stop and no feed of the current occupant (a source pin: the page is a dozen lines of module)."""
        from room import config
        page = (pathlib.Path(config.WEB_DIR) / "screen.html").read_text(encoding="utf-8")
        self.assertIn('api.post("/api/chair/screen"', page)
        self.assertIn('q.get("generation")', page)
        for absent in ("/api/chair/keys", "/api/chair/interrupt", "/feed`", "EventSource"):
            self.assertNotIn(absent, page)

    def test_reading_a_screen_never_types(self):
        typed = []
        with mock.patch.object(feed.shim, "keys", lambda *a, **k: typed.append(a)), \
                mock.patch.object(feed.shim, "inject", lambda *a, **k: typed.append(a)):
            self.post({"chair": "oc", "generation": 2})
        self.assertEqual(typed, [])


if __name__ == "__main__":
    unittest.main()
