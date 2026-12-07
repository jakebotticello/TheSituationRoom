"""T3 S2c1 (contract §3): the room's POST /api/letters/deliver records a delivered letter once, behind its own delivery token.

    python -m unittest room.tests.test_letters_in
"""
import http.client
import json
import pathlib
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from room import config, db, huddle_cross, jsonstore, letters_in, registry, roomconfig, server, switchboard_creds as creds
from room.store import Store

TOKEN = "d" * 40
ID = "0123456789abcdef0123456789abcdef"
LETTER = {"delivery_id": ID, "source_room": "alpha", "from": "revw", "dest_room": "beta", "to": "oc", "body": "hello",
          "created": "2026-10-19T01:00:00Z"}
ROWS = {"alpha": {"id": "alpha", "arc": "ARC_ONE"}, "beta": {"id": "beta", "arc": "ARC_TWO"}}


class LettersIn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        verifier = self.tmp.joinpath(*creds.DELIVER_COPY)
        verifier.parent.mkdir(parents=True)
        verifier.write_text(TOKEN, encoding="ascii")
        self.rows = dict(ROWS)
        for patch in (mock.patch.object(config, "LETTERS_IN", True), mock.patch.object(config, "ROOM_HOME", self.tmp),
                      mock.patch.object(config, "PROJECT", "beta"), mock.patch.object(config, "ROOM_ARC", "ARC_TWO"),
                      mock.patch.object(registry, "load", lambda *a, **k: self.rows),
                      mock.patch.object(roomconfig, "current", lambda: types.SimpleNamespace(chairs={"oc": 1, "eng": 1})),
                      mock.patch.object(roomconfig, "resolve_address", lambda address: address),
                      mock.patch.object(huddle_cross, "PATH", self.tmp / "huddle_rooms.json")):
            patch.start()
            self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)                    # after the temp folder's cleanup was registered, so it runs before it
        self.srv = server.make_server(self.store, "tok", port=0, room=types.SimpleNamespace(log=self.log, store=self.store))
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, letter=LETTER, token=TOKEN, extra=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}), **(extra or {})}
        conn.request("POST", "/api/letters/deliver", raw if raw is not None else json.dumps(letter), headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def said(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("via") == "switchboard"]

    def test_a_delivered_letter_is_one_say_from_the_named_sender_at_the_source_tag_and_the_answer_follows_the_commit(self):
        code, out = self.post()
        self.assertEqual((code, out), (200, {"delivery_id": ID, "stored": True, "duplicate": False}))
        [event] = self.said()
        self.assertEqual((event["from"], event["to"], event["kind"], event["body"], event["arc"]),
                         ("revw@arc_one", ["oc"], "say", "hello", "ARC_TWO"))
        self.assertEqual((event["meta"]["source_room"], event["meta"]["delivery_id"]), ("alpha", ID))

    def test_a_letter_from_the_builtin_steward_names_its_descriptor_tag(self):
        """orch#135(a): the Steward has no registry row, so its letters took the 404 'not registered here'."""
        with mock.patch.object(letters_in.service, "lookup", return_value={"id": "steward", "arc": "steward"}) as lookup:
            code, out = self.post({**LETTER, "source_room": "steward"})
        self.assertEqual((code, out["stored"]), (200, True))
        lookup.assert_called_once_with("steward")
        [event] = self.said()
        self.assertEqual(event["from"], "revw@steward")

    def send_record(self, age=60, hid="h-0123456789ab", reply="oc", address="revw@arc_one"):
        """A cross-room send this room recorded `age` seconds ago, whose recorded OC is `address` and whose reply chair is `reply`."""
        table = jsonstore.load(huddle_cross.PATH)
        table.setdefault("sends", {})[hid] = {"id": hid, "created": time.time() - age, "reply": reply,
                                              "rooms": [{"room": "alpha", "address": address}]}
        jsonstore.write_atomic(huddle_cross.PATH, table)

    def turn_of(self, letter):
        self.post(letter)
        return self.said()[-1]["meta"]

    def test_a_marked_or_unmarked_reply_from_the_recorded_oc_to_the_reply_chair_is_a_huddle_turn_keeping_its_sender(self):
        self.send_record()
        marked = "[huddle h-0123456789ab | jake, oc, revw@arc_one | reply to oc@steward]\nmarked ack"
        for n, body in enumerate(("unmarked ack", marked)):
            meta = self.turn_of({**LETTER, "delivery_id": f"{n}" * 32, "body": body})
            with self.subTest(body=body[:8]):
                self.assertEqual((meta["huddle"], meta["huddle_cross"], meta["via"]), (True, "h-0123456789ab", "switchboard"))
        self.assertEqual({e["from"] for e in self.said()}, {"revw@arc_one"})

    def test_any_other_letter_stays_ordinary_mail(self):
        cases = {"another chair of that room": ({**LETTER, "from": "eng"}, {}), "not to the reply chair": ({**LETTER, "to": "eng"}, {}),
                 "an unrecorded sender address": (LETTER, {"address": "oc@elsewhere"}), "a different reply chair": (LETTER, {"reply": "eng"}),
                 "a send past the open window": (LETTER, {"age": huddle_cross.OPEN_S + 1})}
        for n, (name, (letter, record)) in enumerate(cases.items()):
            self.send_record(**record)
            with self.subTest(name):
                self.assertNotIn("huddle", self.turn_of({**letter, "delivery_id": f"{n + 1}" * 32}))
            jsonstore.write_atomic(huddle_cross.PATH, {})
        self.assertNotIn("huddle", self.turn_of({**LETTER, "delivery_id": "9" * 32}))          # no record at all: every other room's case

    def test_the_newest_open_send_that_qualifies_takes_an_unmarked_reply(self):
        self.send_record(age=900, hid="h-aaaaaaaaaaaa")
        self.send_record(age=300, hid="h-bbbbbbbbbbbb")
        self.send_record(age=60, hid="h-cccccccccccc", address="oc@elsewhere")              # newest, but another OC's address
        self.assertEqual(self.turn_of(LETTER)["huddle_cross"], "h-bbbbbbbbbbbb")

    def test_a_redelivery_is_stored_true_duplicate_true_and_records_nothing(self):
        self.post()
        code, out = self.post()
        self.assertEqual((code, out), (200, {"delivery_id": ID, "stored": True, "duplicate": True}))
        self.assertEqual(len(self.said()), 1)

    def test_the_same_id_from_another_room_is_a_different_letter(self):
        self.post()
        self.post({**LETTER, "source_room": "beta"})
        self.assertEqual(len(self.said()), 2)

    def test_only_the_delivery_token_opens_it_not_the_browser_token_or_a_wrong_or_missing_one(self):
        for token, extra in (("z" * 40, None), (None, {"X-Room-Token": "tok"}), ("tok", {"X-Room-Token": "tok"}), ("", None)):
            code, out = self.post(token=token, extra=extra)
            self.assertEqual(code, 403, token)
        self.assertEqual(self.said(), [])
        self.tmp.joinpath(*creds.DELIVER_COPY).unlink()
        self.assertEqual(self.post()[0], 403)                                          # no verifier: closed

    def test_the_route_is_a_404_when_the_flag_is_off(self):
        with mock.patch.object(config, "LETTERS_IN", False):
            self.assertEqual(self.post()[0], 404)
        self.assertEqual(self.said(), [])

    def test_a_malformed_letter_is_refused_by_name_and_records_nothing(self):
        cases = ({"extra": 1}, {"from": "a b"}, {"from": ""}, {"delivery_id": "short"}, {"source_room": "../x"}, {"body": " "},
                 {"body": "x" * 2001}, {"dest_room": "alpha"}, {"to": "nobody"}, {"to": "jake"}, {"to": "room"}, {"to": 5},
                 {"source_room": "ghost"})
        for change in cases:
            code, out = self.post({**LETTER, **change})
            self.assertGreaterEqual(code, 400, change)
            self.assertIn("error", out)
        for key in LETTER:
            self.assertEqual(self.post({k: v for k, v in LETTER.items() if k != key})[0], 400, key)
        self.assertEqual(self.post(raw=b"not json")[0], 400)
        self.assertEqual(self.said(), [])

    def test_an_unreadable_registry_is_a_503_and_nothing_is_recorded(self):
        def unreadable(*a, **k):
            raise registry.RegistryError("gone")
        with mock.patch.object(registry, "load", unreadable):
            self.assertEqual(self.post()[0], 503)
        self.assertEqual(self.said(), [])


if __name__ == "__main__":
    unittest.main()
