"""P46-8 route A: the Steward adds or invites one guest of a room (room/steward_guest.py and POST /api/steward/guest).

    python -m unittest room.tests.test_steward_guest

The real receipt (steward_link.once / record_outcome) on a real room log, the real Guests on a temp folder, and the real server with the
link bearer check stood in for (its own pins are in test_steward_link): what is pinned here is the once-per-receipt add, the guest an add
never claims as its own, and that no answer carries a token.
"""
import functools
import http.client
import json
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import config, db, guests as guests_mod, jsonstore, roomconfig, server, steward_guest, steward_link
from room.roomconfig import Chair, RoomConfig
from room.seatreg import SeatError
from room.store import Store
from room.writes import RoomError

ID, OTHER = "a" * 32, "b" * 32


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        jsonstore._cache.clear()
        was = roomconfig.freeze(RoomConfig(chairs={"oc": Chair("claude", roles=("OC",), arc=config.ROOM_ARC)}))
        self.addCleanup(roomconfig.freeze, was)
        patch = mock.patch.object(guests_mod, "boot_tag", lambda: "tsar")
        patch.start()
        self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.guests = guests_mod.Guests(self.store, self.log, directory=self.dir / "guests")
        self.once = functools.partial(steward_link.once, self.log, self.store)
        self.record = functools.partial(steward_link.record_outcome, self.log, self.store)

    def add(self, name="cowork", receipt=ID, record=None):
        return steward_guest.add(self.guests, self.once, record or self.record, receipt, name)

    def events(self, kind):
        return [e["meta"] for e in self.store.all_events() if (e.get("meta") or {}).get("event") == kind]

    def token(self, name="cowork"):
        return (self.dir / "guests" / f"{name}.token").read_text(encoding="utf-8")

    def refused(self, status, word, *args, **kw):
        with self.assertRaises(SeatError) as cm:
            self.add(*args, **kw)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)
        self.assertIn(word, cm.exception.detail)


class Add(Base):
    def test_an_add_mints_one_guest_and_answers_metadata_and_the_prompt_never_the_token(self):
        out = self.add()
        self.assertEqual((out["outcome"], out["name"], out["receipt"]), ("added", "cowork", ID))
        self.assertRegex(out["fingerprint"], r"^[0-9a-f]{16}$")
        self.assertIn("guest `cowork`", out["prompt"])
        self.assertEqual(self.guests.names(), frozenset({"cowork"}))
        self.assertNotIn(self.token(), json.dumps(out))
        [event] = self.events("guest_added")
        self.assertEqual(event["by"], "steward:" + ID, "the add is bound to its receipt, so a reconcile can tell it from a preexisting guest")

    def test_a_repeat_answers_the_first_outcome_and_mints_nothing(self):
        first = self.add()
        token = self.token()
        again = self.add()
        self.assertEqual((again["repeat"], again["outcome"], again["fingerprint"]), (True, "added", first["fingerprint"]))
        self.assertIn("guest `cowork`", again["prompt"])
        self.assertEqual((self.token(), len(self.events("guest_added"))), (token, 1))

    def test_a_receipt_with_an_intent_and_no_outcome_is_pending_and_never_mints(self):
        self.once(ID, steward_guest.ACTION, steward_link.action_sha(steward_guest.ACTION, config.PROJECT, {"name": "cowork"}))
        self.refused(409, "pending")
        self.assertEqual(self.guests.names(), frozenset())

    def test_a_receipt_used_for_another_name_is_refused(self):
        self.add()
        self.refused(409, "another action", "other")
        self.assertEqual(self.guests.names(), frozenset({"cowork"}))

    def test_a_preexisting_guest_is_refused_untouched_and_the_refusal_is_recorded(self):
        pre = self.guests.add("cowork")
        token = self.token()
        self.refused(409, "already a guest")
        self.assertEqual((self.token(), self.events("guest_added")[0]["fingerprint"]), (token, pre["fingerprint"]))
        self.assertEqual(len(self.events("guest_added")), 1)
        self.refused(409, "refused (receipt", receipt=ID)        # the same receipt again: the recorded refusal, never a retry

    def test_a_bad_receipt_or_name_is_a_400_before_any_receipt_is_recorded(self):
        for name, receipt in (("cowork", "short"), ("Cowork", ID), ("c", ID), (7, ID), (None, ID), ("cowork" * 4, ID)):
            with self.subTest(name=name, receipt=receipt), mock.patch.object(self, "once") as once:
                self.refused(400, "", name, receipt)
                once.assert_not_called()
        self.assertEqual(self.guests.names(), frozenset())

    def test_a_name_the_room_refuses_is_a_recorded_409_and_a_new_receipt_may_try_again(self):
        self.refused(409, "reserved", "all")
        self.refused(409, "refused (receipt", "all")
        self.assertEqual(self.add("cowork", receipt=OTHER)["outcome"], "added")

    def test_a_room_that_cannot_name_a_boot_project_still_added_the_guest_and_says_so(self):
        with mock.patch.object(guests_mod, "boot_tag", side_effect=guests_mod.GuestError("the canon group list will not read")):
            out = self.add()
        self.assertEqual((out["outcome"], out["prompt"]), ("added", None))
        self.assertIn("will not read", out["prompt_error"])
        self.assertEqual(self.guests.names(), frozenset({"cowork"}))

    def test_an_outcome_that_cannot_be_recorded_is_named_and_the_guest_stands(self):
        out = self.add(record=mock.Mock(side_effect=OSError("disk")))
        self.assertEqual(out["outcome"], "added")
        self.assertIn("receipt outcome was not recorded", out["receipt_error"])
        self.refused(409, "pending")                              # a retry with no recorded outcome is refused, never re-minted
        self.assertEqual(len(self.events("guest_added")), 1)

    def test_a_room_refusal_reason_carries_its_own_prefix_once(self):
        why = self.guests.refuse_name("all")
        with self.assertRaises(SeatError) as cm:
            self.add("all")
        self.assertEqual(cm.exception.detail, f"guest not added: {why}")

    def test_a_write_failure_never_echoes_the_token_path_or_the_os_text_to_the_answer_or_the_receipt(self):
        fake = "X:\\fake\\guests\\cowork.token"
        with mock.patch.object(self.guests, "add", side_effect=OSError(13, "Permission denied", fake)):
            with self.assertRaises(SeatError) as cm:
                self.add()
        self.assertEqual(cm.exception.status, 409)
        with self.assertRaises(SeatError) as again:              # the same receipt: the recorded refusal
            self.add()
        for detail in (cm.exception.detail, again.exception.detail):
            self.assertIn("guest not added", detail)
            for leak in ("fake", ".token", "Errno", "Permission", "X:"):
                self.assertNotIn(leak, detail)

    def test_a_registry_that_will_not_read_never_echoes_its_path_to_the_answer_or_the_receipt(self):
        self.guests.path.parent.mkdir(parents=True, exist_ok=True)
        self.guests.path.write_text("[1]", encoding="utf-8")             # not a dict: the strict read names the file's full path
        jsonstore._cache.clear()
        with self.assertRaises(SeatError) as cm:
            self.add()
        with self.assertRaises(SeatError) as again:                      # the same receipt: the recorded refusal
            self.add()
        for detail in (cm.exception.detail, again.exception.detail):
            self.assertEqual(cm.exception.status, 409)
            self.assertIn("guest not added", detail)
            for leak in (str(self.dir), self.guests.path.name, "is not a dict"):
                self.assertNotIn(leak, detail)

    def test_a_refusal_that_cannot_be_recorded_says_so_keeps_its_reason_and_the_receipt_stays_pending(self):
        why = self.guests.refuse_name("all")
        with self.assertRaises(SeatError) as cm:
            self.add("all", record=mock.Mock(side_effect=OSError("disk")))
        self.assertEqual(cm.exception.status, 409)
        self.assertTrue(cm.exception.detail.startswith(f"guest not added: {why}"), cm.exception.detail)
        self.assertIn("not recorded on the receipt", cm.exception.detail)
        self.assertNotIn("disk", cm.exception.detail)
        self.refused(409, "pending", "all")

    def test_a_repeat_after_a_revoke_answers_the_historical_added_with_no_prompt_and_says_why(self):
        self.add()
        self.guests.revoke("cowork")
        again = self.add()
        self.assertEqual((again["outcome"], again["repeat"], again["prompt"]), ("added", True, None))
        self.assertIn("not a live guest", again["prompt_error"])



class Invite(Base):
    def test_an_invite_is_a_read_of_a_live_guests_prompt(self):
        self.guests.add("cowork")
        before = len(list(self.store.all_events()))
        out = steward_guest.invite(self.guests, "cowork")
        self.assertEqual((out["outcome"], out["name"]), ("invited", "cowork"))
        self.assertIn("guest `cowork`", out["prompt"])
        self.assertNotIn(self.token(), json.dumps(out))
        self.assertEqual(len(list(self.store.all_events())), before, "an invite records nothing")

    def test_an_unknown_or_revoked_guest_or_a_bad_name_is_refused_by_name(self):
        self.guests.add("cowork")
        self.guests.revoke("cowork")
        for name, status in (("cowork", 409), ("nobody", 409), ("Bad", 400), (3, 400)):
            with self.subTest(name=name), self.assertRaises(SeatError) as cm:
                steward_guest.invite(self.guests, name)
            self.assertEqual(cm.exception.status, status)


class Connector(Base):
    """P23-270: the connector entry of a live guest, again, for a re-paste. A read; the entry holds no token."""

    def installed(self, launcher=True):
        version = self.dir / "app" / ("b" * 40)
        version.mkdir(parents=True)
        (version / "INSTALLED_REF").write_text("b" * 40, encoding="ascii")
        if launcher:
            (self.dir / "app" / "guest_stdio.py").write_text("# launcher\n", encoding="utf-8")
        return mock.patch.object(config, "REPO", version)

    def test_a_connector_read_names_the_room_and_the_published_launcher_and_changes_nothing(self):
        self.guests.add("cowork")
        before, rows = len(list(self.store.all_events())), self.guests.rows()
        with self.installed():
            out = steward_guest.connector(self.guests, "cowork")
        self.assertEqual((out["outcome"], out["name"], out["room"]), ("connector", "cowork", config.PROJECT))
        self.assertEqual(out["connector"]["args"], [str(self.dir / "app" / "guest_stdio.py"), "cowork"])
        self.assertEqual(out["connector"]["env"], {"ROOM_ID": config.PROJECT})
        self.assertNotIn(self.token(), json.dumps(out))
        self.assertEqual((len(list(self.store.all_events())), self.guests.rows()), (before, rows), "a connector read records and mints nothing")

    def test_an_unknown_or_revoked_guest_a_bad_name_or_an_installed_room_with_no_launcher_is_refused_by_name(self):
        self.guests.add("cowork")
        self.guests.add("other")
        self.guests.revoke("other")
        with self.installed(launcher=False):
            cases = (("cowork", 409, "no published guest launcher"), ("other", 409, "not a live guest"), ("nobody", 409, "not a live guest"),
                     ("Bad", 400, "name is"), (3, 400, "name is"))
            for name, status, word in cases:
                with self.subTest(name=name), self.assertRaises(SeatError) as cm:
                    steward_guest.connector(self.guests, name)
                self.assertEqual(cm.exception.status, status)
                self.assertIn(word, cm.exception.detail)


class Route(Base):
    """POST /api/steward/guest through the real server; steward_link.require is the link bearer check, pinned in test_steward_link."""

    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.store, "tok", port=0, room=types.SimpleNamespace(log=self.log, store=self.store))
        self.srv.guests = self.guests
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.linked = mock.patch.object(steward_link, "require", lambda handler: None)
        self.linked.start()
        self.addCleanup(self.linked.stop)

    def post(self, body, receipt=ID, path="/api/steward/guest"):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json", "X-Steward-Receipt": receipt})
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_an_add_through_the_route_echoes_the_outcome_and_a_repeat_says_so(self):
        code, out = self.post({"op": "add", "name": "cowork"})
        self.assertEqual((code, out["outcome"], out["name"], out["receipt"]), (200, "added", "cowork", ID))
        self.assertNotIn(self.token(), json.dumps(out))
        code, again = self.post({"op": "add", "name": "cowork"})
        self.assertEqual((code, again["repeat"], again["fingerprint"]), (200, True, out["fingerprint"]))
        self.assertEqual(len(self.events("guest_added")), 1)

    def test_an_invite_through_the_route_needs_no_receipt_and_changes_nothing(self):
        self.guests.add("cowork")
        before = len(list(self.store.all_events()))
        code, out = self.post({"op": "invite", "name": "cowork"}, receipt="")
        self.assertEqual((code, out["outcome"]), (200, "invited"))
        self.assertEqual(len(list(self.store.all_events())), before)

    def test_a_connector_through_the_route_needs_no_receipt_echoes_the_entry_and_changes_nothing(self):
        self.guests.add("cowork")
        before = len(list(self.store.all_events()))
        version = self.dir / "app" / ("b" * 40)
        version.mkdir(parents=True)
        (version / "INSTALLED_REF").write_text("b" * 40, encoding="ascii")
        (self.dir / "app" / "guest_stdio.py").write_text("# launcher\n", encoding="utf-8")
        with mock.patch.object(config, "REPO", version):
            code, out = self.post({"op": "connector", "name": "cowork"}, receipt="")
        self.assertEqual((code, out["outcome"], out["room"], out["connector"]["args"][1]), (200, "connector", config.PROJECT, "cowork"))
        self.assertNotIn("PYTHONPATH", out["connector"]["env"])
        self.assertEqual(len(list(self.store.all_events())), before)

    def test_exact_keys_and_ops_other_keys_and_a_revoke_are_refused_by_name_and_change_nothing(self):
        before = len(list(self.store.all_events()))
        for body, word in (({"op": "add", "name": "cowork", "token": "x"}, "token"), ({"op": "add"}, "{op, name}"),
                           ({"op": "revoke", "name": "cowork"}, "revoke"), ({"op": 7, "name": "cowork"}, "op is one of"),
                           ({"op": "wake", "name": "cowork"}, "wake"), ([], "{op, name}")):
            with self.subTest(body=body):
                code, out = self.post(body)
                self.assertEqual(code, 400)
                self.assertIn(word, json.dumps(out))
        self.assertEqual((self.guests.names(), len(list(self.store.all_events()))), (frozenset(), before))

    def test_a_failed_link_check_refuses_before_the_body_is_read_and_changes_nothing(self):
        before = len(list(self.store.all_events()))
        with mock.patch.object(steward_link, "require", side_effect=RoomError(403, steward_link.REFUSED)):
            code, _ = self.post({"op": "add", "name": "cowork"})
        self.assertEqual((code, self.guests.names(), len(list(self.store.all_events()))), (403, frozenset(), before))

    def test_the_read_route_serves_the_guests_kind_from_this_rooms_registry_and_a_steward_add_is_visible_in_it(self):
        self.post({"op": "add", "name": "cowork"})
        code, out = self.post({"kind": "guests"}, receipt=OTHER, path="/api/steward/read")
        self.assertEqual(code, 200, out)
        [row] = out["data"]["guests"]
        self.assertEqual((row["name"], row["revoked"], row["wake"], row["joined"], row["added_by"]),
                         ("cowork", False, "self_armed", False, "steward:" + ID))
        self.assertIs(out["data"]["complete"], True)
        self.assertNotIn(self.token(), json.dumps(out))

    def test_a_room_with_no_guest_registry_is_a_503(self):
        self.srv.guests = None
        self.assertEqual(self.post({"op": "add", "name": "cowork"})[0], 503)


if __name__ == "__main__":
    unittest.main()
