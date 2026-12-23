"""P23-267 (orch#498, revw3 PLAN YES 1419238): POST /api/steward/mode on an ordinary room. The Steward's link bearer, the exact body, and the room
writing its OWN mode through Mode.set: the file, the `mode` event and the SSE a local change has. The wire to the Steward and the tool are
tested in test_steward_link, test_steward_room_route and test_steward_lifecycle_tool.

    python -m unittest room.tests.test_steward_mode
"""
import http.client
import json
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import config, db, mode, server, steward, steward_link as link
from room.seating import Seating
from room.store import Store

TOKEN = "a" * 40
ID = "0123456789abcdef0123456789abcdef"


class Route(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        (self.tmp / "state").mkdir()
        self.tmp.joinpath(*link.ROOM_IN).write_text(TOKEN, encoding="ascii")
        for patch in (mock.patch.object(config, "ROOM_HOME", self.tmp), mock.patch.object(config, "STATE", self.tmp / "state"),
                      mock.patch.object(config, "PROJECT", "alpha"), mock.patch.object(config, "ROOM_ARC", "ALPHA"),
                      mock.patch.object(steward, "is_steward_room", return_value=False)):
            patch.start()
            self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.path = self.tmp / "state" / "mode.json"
        self.mode = mode.Mode(self.store, self.log, "ALPHA", path=self.path)
        self.start(self.mode)

    def start(self, modes):
        room = types.SimpleNamespace(log=self.log, store=self.store, arc="ALPHA", mode=modes, phase_ledger=None, seats=None)
        seating = Seating(self.tmp / "seating.json", chairs=())
        self.srv = server.make_server(self.store, "tok", port=0, room=room, seating=seating)
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def send(self, body=None, token=TOKEN, raw=None, receipt=ID):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}),
                   **({"X-Steward-Receipt": receipt} if receipt else {})}
        conn.request("POST", "/api/steward/mode", raw if raw is not None else json.dumps({"mode": "dormant"} if body is None else body), headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def events(self):
        return [e["meta"] for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "mode"]

    def test_a_bad_bearer_gets_the_one_fixed_body_before_the_body_or_state_is_read(self):
        for token in (None, "", "z" * 40, "tok", TOKEN[:-1]):
            with self.subTest(token=token):
                self.assertEqual(self.send(raw="{not json", token=token), (403, {"error": "refused", "detail": link.REFUSED}))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.events(), [])

    def test_the_room_sets_its_own_mode_and_the_answer_is_the_stored_read_back_with_the_receipt_and_one_mode_event(self):
        code, out = self.send({"mode": "dormant"})
        self.assertEqual((code, out["receipt"], out["mode"]["mode"], out["mode"]["source"], out["mode"]["by"]), (200, {"id": ID}, "dormant", "state", "steward"))
        self.assertEqual(mode._read(self.path)["mode"], "dormant")      # the file says it, not just the answer
        [event] = self.events()
        self.assertEqual((event["mode"], event["was"], event["by"]), ("dormant", "live", "steward"))

    def test_an_unchanged_mode_writes_and_records_nothing_and_a_change_back_is_recorded(self):
        self.send({"mode": "away"})
        before = (self.path.stat().st_mtime_ns, len(self.events()))
        code, out = self.send({"mode": "away"})
        self.assertEqual((code, out["mode"]["mode"], out["mode"]["source"]), (200, "away", "state"))
        self.assertEqual((self.path.stat().st_mtime_ns, len(self.events())), before)
        self.send({"mode": "live"})
        self.assertEqual([e["mode"] for e in self.events()], ["away", "live"])

    def test_the_body_is_exactly_mode_an_unknown_key_or_value_is_refused_by_name_and_nothing_is_written(self):
        for body, said in (({"mode": "sleepy"}, "one of ['live', 'away', 'dormant']"), ({"mode": None}, "one of"), ({"mode": ["live"]}, "one of"),
                           ({"mode": "DORMANT"}, "one of"), ({}, "exactly {mode"), ({"mode": "live", "room": "beta"}, "room"),
                           ({"mode": "live", "by": "owner"}, "by"), ([1], "exactly {mode"), ("x", "exactly {mode")):
            with self.subTest(body=body):
                code, out = self.send(body)
                self.assertEqual(code, 400)
                self.assertIn(said, out["detail"])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.events(), [])

    def test_a_missing_or_malformed_receipt_is_refused_and_nothing_is_written(self):
        for receipt in (None, "", "short", ID.upper(), ID + "0"):
            with self.subTest(receipt=receipt):
                self.assertEqual(self.send(receipt=receipt)[0], 400)
        self.assertFalse(self.path.exists())

    def test_a_room_with_no_mode_service_answers_503_by_name(self):
        self.mode = None
        self.srv.shutdown()
        self.start(None)
        code, out = self.send()
        self.assertEqual(code, 503)
        self.assertIn("mode is not running", out["detail"])

    def test_a_failure_is_a_500_that_does_not_claim_nothing_was_saved_before_the_write_the_mode_stays(self):
        with mock.patch.object(mode.jsonstore, "write_atomic", side_effect=OSError("disk full")):
            code, out = self.send({"mode": "away"})
        self.assertEqual(code, 500)
        self.assertIn("may or may not have changed", out["detail"])
        self.assertNotIn("not saved", out["detail"])
        self.assertEqual(self.mode.name(), "live")

    def test_a_failure_after_the_file_was_written_is_the_same_500_and_the_file_says_the_new_mode(self):
        with mock.patch.object(mode.db, "record", side_effect=OSError("log full")):
            code, out = self.send({"mode": "away"})
        self.assertEqual(code, 500)
        self.assertIn("may or may not have changed", out["detail"])
        self.assertEqual(mode._read(self.path)["mode"], "away")      # the write landed before the event failed: the 500 must not read as "nothing changed"
        self.assertEqual(self.mode.name(), "away")
