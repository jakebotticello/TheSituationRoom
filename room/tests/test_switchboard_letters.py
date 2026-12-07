"""T3 S2b (contract §3): POST /api/letters spools a room's letter for another room, durably, before it answers "queued"."""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import registry, switchboard, switchboard_creds as creds, switchboard_letters as letters
from room.tests.switchboard_flags import flags_with

ALPHA = "a" * 40
BETA = "b" * 40
ROWS = {"alpha": {"id": "alpha", "arc": "ARC_ONE"}, "beta": {"id": "beta", "arc": "ARC_TWO"},
        "twin_a": {"id": "twin_a", "arc": "ARC_TWIN"}, "twin_b": {"id": "twin_b", "arc": "ARC_TWIN"}}
ID = "0123456789abcdef0123456789abcdef"
LETTER = {"delivery_id": ID, "dest_tag": "arc_two", "from": "revw", "to": "oc", "body": "hello beta"}


class Letters(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.rows = dict(ROWS)
        for patch in (mock.patch.dict("os.environ", {"SWITCHBOARD_LETTERS": "1"}),
                      mock.patch.object(letters, "spool_root", lambda: self.root / "spool"),
                      mock.patch.object(registry, "load", lambda *a, **k: self.rows)):
            patch.start()
            self.addCleanup(patch.stop)
        store = creds.Store(self.root / "secret", registered=lambda: {"alpha", "beta"})
        (self.root / "secret" / "room").mkdir(parents=True)
        (self.root / "secret" / "room" / "alpha.token").write_text(ALPHA, encoding="ascii")
        (self.root / "secret" / "room" / "beta.token").write_text(BETA, encoding="ascii")
        self.srv = switchboard.Switchboard(port=0, credentials=store, flags=flags_with(letters=True))
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/letters"

    def post(self, body, token=ALPHA, raw=None):
        data = raw if raw is not None else json.dumps(body).encode()
        req = urllib.request.Request(self.url, data=data, method="POST",
                                     headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def status(self, query, token=ALPHA):
        req = urllib.request.Request(f"{self.url}?{query}", headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def spooled(self):
        return sorted((self.root / "spool").glob("*/*.json"))

    def test_a_letter_is_spooled_whole_before_queued_and_names_the_authenticated_sender(self):
        code, out = self.post(LETTER)
        self.assertEqual((code, out["state"], out["dest_room"], out["delivery_id"]), (200, "queued", "beta", ID))
        self.assertNotIn("delivered", json.dumps(out))
        [path] = self.spooled()
        self.assertEqual(path, self.root / "spool" / "beta" / f"alpha.{ID}.json")
        held = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual({k: held[k] for k in ("delivery_id", "source_room", "from", "dest_room", "to", "body")},
                         {"delivery_id": ID, "source_room": "alpha", "from": "revw", "dest_room": "beta", "to": "oc",
                          "body": "hello beta"})
        self.assertEqual(held["created"], out["created"])
        self.assertEqual(list((self.root / "spool" / "beta").glob(".*")), [])         # no temp file left behind

    def test_source_room_is_never_a_body_field_and_follows_the_credential(self):
        code, out = self.post({**LETTER, "source_room": "beta"})
        self.assertEqual(code, 400)
        self.assertIn("source_room", out["error"])
        self.assertEqual(self.spooled(), [])
        code, out = self.post({**LETTER, "dest_tag": "arc_one"}, token=BETA)
        self.assertEqual((code, out["dest_room"]), (200, "alpha"))
        self.assertEqual(json.loads(self.spooled()[0].read_text(encoding="utf-8"))["source_room"], "beta")

    def test_the_same_letter_again_is_the_same_queued_answer_and_one_file(self):
        first = self.post(LETTER)
        again = self.post(LETTER)
        self.assertEqual(first, again)
        self.assertEqual(len(self.spooled()), 1)

    def test_a_changed_letter_under_the_same_id_is_refused_by_name_and_the_first_stands(self):
        self.post(LETTER)
        for change in ({"body": "changed"}, {"to": "revw"}, {"from": "qc_a"}):
            code, out = self.post({**LETTER, **change})
            self.assertEqual(code, 409, change)
            self.assertIn("already queued with different content", out["error"])
        held = json.loads(self.spooled()[0].read_text(encoding="utf-8"))
        self.assertEqual((held["body"], held["to"], held["dest_room"]), ("hello beta", "oc", "beta"))

    def test_the_room_attested_sender_name_is_required_and_a_missing_or_odd_one_is_refused_by_name(self):
        no_from = {k: v for k, v in LETTER.items() if k != "from"}
        code, out = self.post(no_from)
        self.assertEqual(code, 400)
        self.assertIn("from is required", out["error"])
        for bad in ("", "   ", 5, None, "a b", "oc@arc_one", "x" * 65, "a\nb"):
            code, out = self.post({**LETTER, "from": bad})
            self.assertEqual(code, 400, bad)
            self.assertIn("from ", out["error"])
        self.assertEqual(self.spooled(), [])

    def test_after_delivery_the_same_letter_answers_delivered_from_its_receipt_and_changed_content_is_refused(self):
        queued = self.post(LETTER)[1]
        [path] = self.spooled()
        letters.mark_delivered(path, json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(self.spooled(), [])
        code, again = self.post(LETTER)
        self.assertEqual((code, again["state"], again["created"]), (200, "delivered", queued["created"]))
        self.assertEqual(self.spooled(), [])                                      # no second envelope
        for change in ({"body": "changed"}, {"to": "revw"}, {"from": "qc_a"}):
            code, out = self.post({**LETTER, **change})
            self.assertEqual(code, 409, change)
            self.assertIn("already delivered with different content", out["error"])
        self.assertEqual(self.spooled(), [])

    def test_status_follows_the_letter_queued_then_failed_then_delivered_for_its_own_sender_only(self):
        query = f"delivery_id={ID}&dest_tag=arc_two"
        self.post(LETTER)
        code, out = self.status(query)
        self.assertEqual((code, out["state"], out["attempts"], out["last_error"]), (200, "queued", 0, None))
        [path] = self.spooled()
        path.with_suffix(".try").write_text(json.dumps({"attempts": 8, "failed": True, "last_error": "HTTP 422: no chair"}), encoding="utf-8")
        code, out = self.status(query)
        self.assertEqual((code, out["state"], out["attempts"], out["last_error"]), (200, "failed", 8, "HTTP 422: no chair"))
        letters.mark_delivered(path, json.loads(path.read_text(encoding="utf-8")))
        code, out = self.status(query)
        self.assertEqual((code, out["state"]), (200, "delivered"))
        self.assertIn("delivered", out)
        code, out = self.status(query, token=BETA)                                  # another room's letter does not exist for it
        self.assertEqual(code, 404)
        self.assertIn("holds no record", out["error"])

    def test_status_of_an_unknown_letter_a_bad_query_a_missing_credential_and_an_unreadable_registry_are_named(self):
        self.assertEqual(self.status(f"delivery_id={ID}&dest_tag=arc_two")[0], 404)
        for query in ("", f"delivery_id={ID}", "dest_tag=arc_two", f"delivery_id=short&dest_tag=arc_two", f"delivery_id={ID}&dest_tag=%20",
                      f"delivery_id={ID}&dest_tag=arc_two&extra=1"):
            code, out = self.status(query)
            self.assertEqual(code, 400, query)
            self.assertTrue(out["error"].startswith(("/api/letters takes", "delivery_id must be")), out)
        self.assertEqual(self.status(f"delivery_id={ID}&dest_tag=arc_two", token=None)[0], 401)
        self.assertEqual(self.status(f"delivery_id={ID}&dest_tag=arc_two", token="z" * 40)[0], 401)
        self.assertEqual(self.status(f"delivery_id={ID}&dest_tag=arc_twin")[0], 409)
        def unreadable(*a, **k):
            raise registry.RegistryError("gone")
        with mock.patch.object(registry, "load", unreadable):
            self.assertEqual(self.status(f"delivery_id={ID}&dest_tag=arc_two")[0], 503)

    def test_a_letter_whose_destination_was_unregistered_while_it_waited_is_failed_and_says_why(self):
        self.post(LETTER)
        del self.rows["beta"]
        code, out = self.status(f"delivery_id={ID}&dest_tag=arc_two")
        self.assertEqual((code, out["state"]), (200, "failed"))
        self.assertIn("destination room beta is no longer registered", out["last_error"])
        self.assertEqual(self.status(f"delivery_id={'f' * 32}&dest_tag=arc_two")[0], 404)       # a letter never held is still a 404
        [path] = self.spooled()
        letters.mark_delivered(path, json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(self.status(f"delivery_id={ID}&dest_tag=arc_two")[1]["state"], "delivered")

    def test_a_status_for_another_tag_is_a_plain_404_and_never_names_a_live_destination_gone(self):
        self.post(LETTER)
        [path] = self.spooled()
        for tag in ("nobody", "arc_one"):                                          # unknown; a registered room that was never sent this id
            code, out = self.status(f"delivery_id={ID}&dest_tag={tag}")
            self.assertEqual(code, 404, tag)
            self.assertRegex(out["error"], "holds no record|no registered room has the address tag")     # never "no longer registered"
        self.assertEqual(self.spooled(), [path])                                   # the live letter is untouched
        self.assertEqual(self.status(f"delivery_id={ID}&dest_tag=arc_two")[1]["state"], "queued")

    def test_one_id_to_two_destinations_has_two_statuses_and_only_the_unregistered_one_is_gone(self):
        self.post(LETTER)
        self.post({**LETTER, "dest_tag": "arc_one"}, token=BETA)                  # beta -> alpha under the same id: another sender
        self.post({**LETTER, "dest_tag": "arc_one"})                              # alpha -> alpha: the same id to a second destination
        del self.rows["beta"]
        code, out = self.status(f"delivery_id={ID}&dest_tag=arc_two")
        self.assertEqual((code, out["state"]), (200, "failed"))
        self.assertIn("destination room beta is no longer registered", out["last_error"])
        code, out = self.status(f"delivery_id={ID}&dest_tag=arc_one")
        self.assertEqual((code, out["state"]), (200, "queued"))                   # still registered: not gone

    def test_a_receipt_that_cannot_be_written_keeps_the_envelope(self):
        self.post(LETTER)
        [path] = self.spooled()
        with mock.patch.object(letters, "_write_once", side_effect=PermissionError("no")):
            with self.assertRaises(PermissionError):
                letters.mark_delivered(path, json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(self.spooled(), [path])
        self.assertEqual(self.post(LETTER)[1]["state"], "queued")

    def test_the_same_id_to_another_destination_is_a_separate_letter(self):
        self.post(LETTER)
        code, out = self.post({**LETTER, "dest_tag": "arc_one"})                  # each room dedups in its own store
        self.assertEqual((code, out["dest_room"]), (200, "alpha"))
        self.assertEqual(len(self.spooled()), 2)

    def test_two_senders_may_use_the_same_id_without_touching_each_other(self):
        self.post(LETTER)
        code, out = self.post({**LETTER, "dest_tag": "arc_two", "body": "from beta"}, token=BETA)
        self.assertEqual(code, 200)
        self.assertEqual(sorted(p.name for p in self.spooled()), [f"alpha.{ID}.json", f"beta.{ID}.json"])

    def test_bad_requests_are_named_and_spool_nothing(self):
        cases = ({"delivery_id": "short"}, {"delivery_id": "../" + "x" * 20}, {"delivery_id": 7}, {"to": ""}, {"body": "  "},
                 {"to": "x" * 65}, {"to": "a\nb"}, {"dest_tag": 5})
        for change in cases:
            code, out = self.post({**LETTER, **change})
            self.assertEqual(code, 400, change)
            self.assertIn("error", out)
        for raw in (b"not json", b"[]", json.dumps({k: v for k, v in LETTER.items() if k != "body"}).encode()):
            self.assertEqual(self.post(None, raw=raw)[0], 400)
        self.assertEqual(self.spooled(), [])

    def test_an_unknown_or_shared_tag_and_an_unreadable_registry_are_refused_by_name(self):
        code, out = self.post({**LETTER, "dest_tag": "nobody"})
        self.assertEqual(code, 404)
        code, out = self.post({**LETTER, "dest_tag": "arc_twin"})
        self.assertEqual(code, 409)
        self.assertIn("twin_a", out["error"])
        def unreadable(*a, **k):
            raise registry.RegistryError("gone")
        with mock.patch.object(registry, "load", unreadable):
            self.assertEqual(self.post(LETTER)[0], 503)
        self.assertEqual(self.spooled(), [])

    def test_the_builtin_steward_has_no_row_yet_its_tag_reaches_it(self):
        """orch#135(a): a letter to oc@steward is spooled for the Steward room, whose descriptor has no registry row."""
        code, out = self.post({**LETTER, "dest_tag": "steward"})
        self.assertEqual((code, out["state"], out["dest_room"]), (200, "queued", "steward"))
        [path] = self.spooled()
        self.assertEqual(path, self.root / "spool" / "steward" / f"alpha.{ID}.json")
        self.assertEqual(self.status(f"delivery_id={ID}&dest_tag=steward")[1]["state"], "queued")

    def test_the_steward_fallback_runs_after_the_registry_checks_and_only_when_no_row_claims_the_tag(self):
        self.rows["twin_c"] = {"id": "twin_c", "arc": "STEWARD"}
        self.rows["twin_d"] = {"id": "twin_d", "arc": "steward"}
        code, out = self.post({**LETTER, "dest_tag": "steward"})
        self.assertEqual(code, 409)                                    # two rows claim it: ambiguous, never the builtin
        self.assertIn("twin_c", out["error"])
        del self.rows["twin_d"]
        code, out = self.post({**LETTER, "dest_tag": "steward"})
        self.assertEqual((code, out["dest_room"]), (200, "twin_c"))       # one row claims it: that row, not the builtin
        def unreadable(*a, **k):
            raise registry.RegistryError("gone")
        with mock.patch.object(registry, "load", unreadable):
            self.assertEqual(self.post({**LETTER, "dest_tag": "steward"})[0], 503)
        self.assertEqual([p.parent.name for p in self.spooled()], ["twin_c"])

    def test_a_wrong_or_machine_credential_is_refused_and_the_route_is_absent_when_the_flag_is_off(self):
        self.assertEqual(self.post(LETTER, token="z" * 40)[0], 401)
        self.assertEqual(self.post(LETTER, token=None)[0], 401)
        self.assertEqual(self.spooled(), [])
        self.assertEqual(letters.post_letter(None, switchboard.Machine())[0], 401)           # the handler alone refuses a non-room caller
        with mock.patch.dict("os.environ", {"SWITCHBOARD_LETTERS": ""}):
            router = switchboard.Router()
            letters.add_routes(router.register)
        self.assertEqual(router.routes, {})

    def test_a_failed_write_is_a_named_500_and_leaves_no_letter_or_temp_file(self):
        with mock.patch.object(letters.os, "link", side_effect=PermissionError("no")):
            code, out = self.post(LETTER)
        self.assertEqual(code, 500)
        self.assertIn("PermissionError", out["error"])
        self.assertEqual(self.spooled(), [])
        self.assertEqual(list((self.root / "spool" / "beta").glob(".*")), [])
        self.assertEqual(self.post(LETTER)[0], 200)                                         # the retry then queues it


if __name__ == "__main__":
    unittest.main()
