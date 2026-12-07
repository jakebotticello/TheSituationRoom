"""POST /api/seat/name and the roster's display_name (oc _870). A temp names file; no live state is touched."""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import jsonstore, names, seats
from room.server import make_server
from room.store import Store
from room.tests.test_seats import CFG, NOW, Store as SeatStore

SID = "11111111-2222-3333-4444-555555555555"
SID2 = "66666666-7777-8888-9999-000000000000"       # the same chair's next generation


class SeatName(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        saved = names.PATH
        names.PATH = pathlib.Path(self._tmp.name) / "seat_names.json"
        self.addCleanup(setattr, names, "PATH", saved)
        jsonstore._cache.clear()
        self.store = Store()
        self.store.set_roster([{"chair": "cc5", "instance": "cc5", "session_id": SID}])
        self.srv = make_server(self.store, "tok", port=0)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, body):
        req = urllib.request.Request(self.url + "/api/seat/name", method="POST", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-Room-Token": "tok", "Origin": self.url})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_a_name_is_set_survives_a_reload_and_reaches_the_roster_row(self):
        self.assertEqual(self.post({"session_id": SID, "name": "  Desk review  "}),
                         (200, {"session_id": SID, "display_name": "Desk review"}))
        jsonstore._cache.clear()                                        # a fresh daemon reading the file again
        self.assertEqual(names.of(SID), "Desk review")
        row = seats.annotate([{"origin": None, "chair": "cc5", "vendor": "claude", "session_id": SID, "arc": None,
                               "last_event_age_s": 5}], SeatStore([]), CFG, {}, NOW)[0]
        self.assertEqual((row["display_name"], row["chair"]), ("Desk review", "cc5"))   # display only: instance kept

    def test_an_empty_name_clears_it(self):
        self.post({"session_id": SID, "name": "Desk review"})
        self.assertEqual(self.post({"session_id": SID, "name": ""}), (200, {"session_id": SID, "display_name": None}))
        self.assertIsNone(names.of(SID))

    def test_a_bad_name_or_an_extra_key_is_400_by_name(self):
        for body, word in (({"session_id": SID, "name": "a;b"}, "1-40 characters"),
                           ({"session_id": SID, "name": "x" * 41}, "1-40 characters"),
                           ({"session_id": SID, "name": "ok", "instance": "cc9"}, "instance")):
            status, out = self.post(body)
            self.assertEqual(status, 400, body)
            self.assertIn(word, out["detail"])
        self.assertIsNone(names.of(SID))

    def test_an_unknown_session_is_404(self):
        status, out = self.post({"session_id": "not-a-session", "name": "x"})
        self.assertEqual(status, 404)
        self.assertIn("not-a-session", out["detail"])

    # P28-7: a room chair's name is kept per chair, so a handoff's new session keeps it.
    def shown(self, chair, sid, origin="room"):
        row = {"origin": origin, "chair": chair, "vendor": "claude", "state": "idle", "session_id": sid, "arc": None,
               "last_event_age_s": 5}
        return seats.annotate([row], SeatStore([]), CFG, {}, NOW)[0]["display_name"]

    def roster(self, sid, origin="room"):
        self.store.set_roster([{"origin": origin, "chair": "cc5", "instance": "cc5", "session_id": sid}])

    def test_a_room_chairs_name_follows_it_to_the_next_session(self):
        self.roster(SID)
        self.assertEqual(self.post({"session_id": SID, "name": "Desk review"})[0], 200)
        self.assertEqual(self.shown("cc5", SID2), "Desk review")        # the handoff's new session
        self.assertIsNone(self.shown("cc6", SID2))                       # another chair is its own
        self.assertIsNone(names.of(SID))                                 # not left behind under the old session

    def test_a_name_saved_per_session_before_this_is_promoted_while_that_session_is_current(self):
        names.set_name(SID, "Old name")                                  # the legacy shape: session-keyed
        self.assertEqual(self.shown("cc5", SID), "Old name")             # promoted here, before any handoff
        self.assertIsNone(names.of(SID))
        self.assertEqual(self.shown("cc5", SID2), "Old name")

    def test_a_cleared_name_does_not_come_back_from_a_stale_session_key(self):
        names.set_name(SID, "Stale")
        self.roster(SID)
        self.assertEqual(self.post({"session_id": SID, "name": ""}), (200, {"session_id": SID, "display_name": None}))
        self.assertIsNone(self.shown("cc5", SID))
        self.assertIsNone(self.shown("cc5", SID2))
        self.post({"session_id": SID, "name": "Again"})
        self.roster(SID2)
        self.assertEqual(self.post({"session_id": SID2, "name": ""})[0], 200)       # cleared from the next session too
        self.assertIsNone(self.shown("cc5", SID))
        self.assertIsNone(self.shown("cc5", SID2))

    def test_a_row_that_is_not_a_room_chair_stays_per_session(self):
        self.roster(SID, origin=None)
        self.assertEqual(self.post({"session_id": SID, "name": "Relay one"})[0], 200)
        self.assertEqual(names.of(SID), "Relay one")
        self.assertEqual(self.shown("cc5", SID, origin=None), "Relay one")
        self.assertIsNone(self.shown("cc5", SID2, origin=None))

    def test_a_promotion_that_cannot_write_still_shows_the_name_and_stays_legacy(self):
        names.set_name(SID, "Old name")
        with mock.patch.object(jsonstore, "write_atomic", side_effect=OSError("disk")):
            self.assertEqual(self.shown("cc5", SID), "Old name")
        self.assertEqual(names.of(SID), "Old name")                      # still the session's, retried on the next read
        self.assertEqual(self.shown("cc5", SID), "Old name")
        self.assertIsNone(names.of(SID))                                 # and the retry promoted it


if __name__ == "__main__":
    unittest.main()
