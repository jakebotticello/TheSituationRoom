"""T3 S2c3b (contract §3): a chair's say to name@<another room's tag> is recorded, kept in the outbox and handed to the switchboard.

    python -m unittest room.tests.test_letters_out
"""
import json
import pathlib
import tempfile
import time
import unittest
from unittest import mock

from room import attest, bridge, config, db, letters_out, mcp, roomconfig, switchboard_creds as creds
from room.store import Store

TOKEN = "t" * 40
TAG = "other_room"
TIMED_OUT = attest.MaybeSent(TimeoutError())              # the POST had begun to leave
REFUSED = attest.NotSent(ConnectionRefusedError())        # nothing listens: nothing was written
NOT_PROVEN = attest.ProofRefused("port 8780 did not prove it is switchboard")


class Rig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.token = self.tmp.joinpath(*creds.ROOM_COPY)
        self.token.parent.mkdir(parents=True)
        self.token.write_text(TOKEN, encoding="ascii")
        cfg = roomconfig.RoomConfig(chairs={name: roomconfig.Chair("codex", roles=(role,), arc="T_arc")
                                           for name, role in (("c1", "ENG"), ("oc", "OC"))})
        old = roomconfig.freeze(cfg)
        self.addCleanup(roomconfig.freeze, old)
        for patch in (mock.patch.object(config, "LETTERS_OUT", True), mock.patch.object(config, "ROOM_HOME", self.tmp),
                      mock.patch.object(config, "STATE", self.tmp / "state"), mock.patch.object(mcp.hidden_seats, "load", return_value=set())):
            patch.start()
            self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        self.room.chairs = mcp.Chairs(self.tmp / "chair_tokens.json")
        self.room.chairs.mint("c1")

    def say(self, to="oc@" + TAG, **extra):
        reply = mcp.handle(self.room, "c1", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": "say", "arguments": {"to": to, "body": "hello", **extra}}})["result"]
        return reply["isError"], reply["structuredContent"] if not reply["isError"] else reply["content"][0]["text"]

    def outbox(self):
        return sorted((self.tmp / "state" / "letters_out").glob("*.json"))

    def notices(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "letter_not_queued"]

    def ok(self, delivery_id_from):
        return 200, json.dumps({"delivery_id": delivery_id_from["delivery_id"], "state": "queued"}).encode()

    def pass_(self, answer, age, post=TIMED_OUT):
        """One watch_pass at `age` seconds from now; every resend gets `post` (an exception to raise, or an answer)."""
        with mock.patch.object(letters_out, "_get", side_effect=[answer] if not isinstance(answer, list) else answer) as get, \
                mock.patch.object(letters_out, "_post", side_effect=[post] * 20) as sent:
            done = letters_out.watch_pass(self.log, self.store, now=lambda: time.time() + age)
        self.sent = sent
        return done, get

    def entry(self):
        [path] = self.outbox()
        return json.loads(path.read_text(encoding="utf-8"))

    def legacy(self):
        """Make the one outbox file an entry from before resends: no body, no count."""
        [path] = self.outbox()
        entry = {k: v for k, v in self.entry().items() if k not in ("body", "tries", "last_post")}
        path.write_text(json.dumps(entry), encoding="utf-8")


class Send(Rig):
    def test_a_queued_letter_is_one_say_one_file_and_one_post_that_says_queued(self):
        with mock.patch.object(letters_out, "_post", side_effect=lambda t, letter: self.ok(letter)) as post:
            error, out = self.say()
        self.assertFalse(error)
        (token, letter), _ = post.call_args
        self.assertEqual((token, letter["from"], letter["to"], letter["dest_tag"], letter["body"]), (TOKEN, "c1", "oc", TAG, "hello"))
        self.assertEqual((out["letter"]["state"], out["letter"]["delivery_id"], out["relayed"]), ("queued", letter["delivery_id"], []))
        [path] = self.outbox()
        entry = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((entry["say_ref"], entry["sender"], path.stem), (out["id"], "c1", letter["delivery_id"]))
        self.assertEqual(self.store.events[out["id"]]["to"], ["oc@" + TAG])

    def test_each_say_mints_a_new_id(self):
        with mock.patch.object(letters_out, "_post", side_effect=lambda t, letter: self.ok(letter)):
            first, second = self.say()[1], self.say()[1]
        self.assertNotEqual(first["letter"]["delivery_id"], second["letter"]["delivery_id"])
        self.assertEqual(len(self.outbox()), 2)

    def test_unknown_outcomes_keep_the_file_and_never_say_not_queued(self):
        for name, effect in (("timeout", TIMED_OUT), ("reset", attest.MaybeSent(ConnectionResetError())),
                             ("slow proof", attest.NotSent(TimeoutError())), ("5xx", (503, b"{}")),
                             ("malformed 200", (200, b"not json")), ("wrong id", (200, b'{"delivery_id":"x","state":"queued"}')),
                             ("odd state", (200, json.dumps({"state": "weird"}).encode())), ("429", (429, b"{}")), ("408", (408, b"{}"))):
            with self.subTest(name), mock.patch.object(letters_out, "_post", side_effect=[effect]):
                error, out = self.say()
            self.assertEqual((error, out["letter"]["state"]), (False, "unconfirmed"), name)
            self.assertEqual(out["letter"]["error"], letters_out.UNCONFIRMED, name)
        self.assertEqual((len(self.outbox()), self.notices()), (9, []))

    def test_a_definite_refusal_records_the_notice_before_the_file_goes(self):
        seen = []
        real = letters_out._settle

        def settle(log, store, path, entry, why):
            seen.append(path.exists())                     # the file is still there when the notice is about to be recorded
            real(log, store, path, entry, why)
        for name, effect in (("404", (404, b'{"error":"no registered room has the address tag"}')), ("401", (401, b"{}")),
                             ("409", (409, b"{}")), ("refused", REFUSED), ("not the switchboard", NOT_PROVEN)):
            with self.subTest(name), mock.patch.object(letters_out, "_post", side_effect=[effect]), \
                    mock.patch.object(letters_out, "_settle", settle):
                error, out = self.say()
            self.assertEqual((error, out["letter"]["state"]), (False, "not queued"), name)
        self.assertEqual((seen, self.outbox(), len(self.notices())), ([True] * 5, [], 5))
        notice = self.notices()[0]
        self.assertEqual((notice["from"], notice["to"], notice["kind"]), ("room", ["c1"], "say"))
        self.assertIn("NOT queued to oc@" + TAG, notice["body"])
        unread = {e["id"] for e in bridge.unread(self.store, "c1", bridge.NO_CUTOFF)}      # the sender's inbox and wake read this
        ids = {n["id"] for n in self.notices()}
        self.assertEqual((len(ids), ids <= unread), (5, True))

    def test_a_missing_token_refuses_before_anything_is_recorded(self):
        self.token.unlink()
        with mock.patch.object(letters_out, "_post") as post:
            error, text = self.say()
        self.assertTrue(error)
        self.assertIn("no switchboard credential", text)
        post.assert_not_called()
        self.assertEqual((self.log.since(0), self.outbox()), ([], []))

    def test_the_refusals_by_name(self):
        for args, why in ((dict(to=["oc@" + TAG, "oc"]), "alone"), (dict(to=["oc@" + TAG, "c1@" + TAG]), "alone"),
                          (dict(kind="report"), "plain say"), (dict(command_id="x"), "command_id")):
            with self.subTest(args), mock.patch.object(letters_out, "_post") as post:
                error, text = self.say(**args)
            self.assertTrue(error)
            self.assertIn(why, text)
            post.assert_not_called()
        self.assertEqual((self.log.since(0), self.outbox()), ([], []))

    def test_flag_off_a_foreign_tag_is_the_old_refusal_and_this_room_s_tag_is_untouched(self):
        with mock.patch.object(config, "LETTERS_OUT", False), mock.patch.object(letters_out, "_post") as post:
            error, text = self.say()
        self.assertTrue(error)
        post.assert_not_called()
        self.assertIsNone(letters_out.target("oc@" + config.ROOM_TAG))

    def test_an_outbox_that_cannot_be_written_says_not_queued_and_posts_nothing(self):
        with mock.patch.object(letters_out, "_write", side_effect=OSError), mock.patch.object(letters_out, "_post") as post:
            error, out = self.say()
        self.assertEqual((error, out["letter"]["state"], len(self.notices())), (False, "not queued", 1))
        post.assert_not_called()


class Watch(Rig):
    def unknown(self):
        with mock.patch.object(letters_out, "_post", side_effect=[TIMED_OUT]):
            return self.say()[1]


    def test_a_file_younger_than_the_post_timeout_plus_margin_is_not_asked_about(self):
        self.unknown()
        done, get = self.pass_((200, b"{}"), letters_out.SETTLE_S - 1)
        self.assertEqual((done, len(self.outbox())), (0, 1))
        get.assert_not_called()

    def test_delivered_removes_the_file_with_no_notice(self):
        out = self.unknown()
        reply = json.dumps({"delivery_id": out["letter"]["delivery_id"], "state": "delivered"}).encode()
        (done, _) = self.pass_((200, reply), 999)
        self.assertEqual((done, self.outbox(), self.notices()), (1, [], []))

    def test_queued_a_get_error_and_a_malformed_reply_keep_the_file(self):
        out = self.unknown()
        for answer in ((200, json.dumps({"delivery_id": out["letter"]["delivery_id"], "state": "queued"}).encode()), (500, b"{}"),
                       (401, b"{}"), (200, b"not json"), TIMED_OUT, REFUSED, NOT_PROVEN):
            with self.subTest(answer=answer):
                self.assertEqual(self.pass_(answer, 999)[0], 0)
        self.assertEqual((len(self.outbox()), self.notices()), (1, []))

    def test_failed_and_404_record_a_notice_citing_the_say_then_remove_the_file(self):
        for answer in ((200, None), (404, b'{"error":"the switchboard holds no record"}')):
            out = self.unknown()
            self.legacy()
            if answer[1] is None:
                answer = (200, json.dumps({"delivery_id": out["letter"]["delivery_id"], "state": "failed",
                                           "last_error": "destination room beta is no longer registered; the letter is kept"}).encode())
            with self.subTest(answer[0]):
                self.assertEqual(self.pass_(answer, 999)[0], 1)
                notice = self.notices()[-1]
                self.assertEqual((notice["refs"], notice["to"]), ([out["id"]], ["c1"]))
        self.assertEqual(self.outbox(), [])
        self.assertIn("no longer registered", self.notices()[0]["body"])

    def test_a_notice_that_cannot_be_recorded_keeps_the_file(self):
        self.unknown()
        self.legacy()
        with mock.patch.object(letters_out.db, "record", side_effect=OSError):
            with self.assertRaises(OSError):
                self.pass_((404, b"{}"), 999)
        self.assertEqual(len(self.outbox()), 1)

    def test_an_unreadable_file_is_kept_and_does_not_stop_the_pass(self):
        out = self.unknown()
        bad = self.tmp / "state" / "letters_out" / ("0" * 32 + ".json")
        bad.write_text("{", encoding="utf-8")
        reply = json.dumps({"delivery_id": out["letter"]["delivery_id"], "state": "delivered"}).encode()
        done, _ = self.pass_((200, reply), 999)
        self.assertEqual((done, bad.exists()), (1, True))


class Resend(Rig):
    NOT_FOUND = (404, b'{"error":"the switchboard holds no record of letter"}')

    def first_post(self):
        with mock.patch.object(letters_out, "_post", side_effect=[TIMED_OUT]) as post:
            out = self.say()[1]
        return out, post.call_args[0][1]

    def reply(self, out, state):
        return 200, json.dumps({"delivery_id": out["letter"]["delivery_id"], "state": state}).encode()

    def test_a_404_posts_the_same_letter_again_and_writes_the_count_first(self):
        out, first = self.first_post()
        before = self.entry()
        self.assertEqual((before["tries"], before["last_post"], before["body"]), (0, before["created"], "hello"))
        self.assertEqual(self.pass_(self.NOT_FOUND, 100, post=self.reply(out, "queued"))[0], 0)
        self.assertEqual(self.sent.call_args[0][1], first)                       # same id, from, to, dest_tag and body, no new say
        after = self.entry()
        self.assertEqual((after["tries"], after["last_post"] > before["created"] + 99, self.notices()), (1, True, []))
        self.assertEqual(len([e for e in self.store.events.values() if e["kind"] == "say" and e["from"] == "c1"]), 1)

    def test_a_failed_count_write_sends_nothing(self):
        self.first_post()
        with mock.patch.object(letters_out, "_write", side_effect=OSError):
            self.pass_(self.NOT_FOUND, 100)
        self.sent.assert_not_called()
        self.assertEqual((self.entry()["tries"], self.notices()), (0, []))

    def test_each_resend_waits_a_settle_margin_after_the_latest_post(self):
        self.first_post()
        self.pass_(self.NOT_FOUND, 100)
        stamp = self.entry()["last_post"]
        _, get = self.pass_(self.NOT_FOUND, stamp - time.time() + letters_out.SETTLE_S - 1)
        get.assert_not_called()
        self.sent.assert_not_called()
        self.pass_(self.NOT_FOUND, stamp - time.time() + letters_out.SETTLE_S + 1)
        self.assertEqual((self.sent.call_count, self.entry()["tries"]), (1, 2))

    def test_after_the_last_resend_a_404_records_the_notice_and_removes_the_file(self):
        out, _ = self.first_post()
        age = 100
        for _ in range(letters_out.MAX_RESENDS):
            self.assertEqual(self.pass_(self.NOT_FOUND, age)[0], 0)
            self.assertEqual(self.sent.call_count, 1)
            age += letters_out.SETTLE_S + 1
        self.assertEqual((self.entry()["tries"], self.notices()), (letters_out.MAX_RESENDS, []))
        self.assertEqual(self.pass_(self.NOT_FOUND, age)[0], 1)
        self.sent.assert_not_called()
        [notice] = self.notices()
        self.assertEqual((self.outbox(), notice["refs"], notice["to"]), ([], [out["id"]], ["c1"]))
        self.assertIn("no switchboard record after 7 attempts", notice["body"])

    def test_an_unavailable_get_after_the_last_resend_keeps_the_file(self):
        self.first_post()
        [path] = self.outbox()
        path.write_text(json.dumps({**self.entry(), "tries": letters_out.MAX_RESENDS}), encoding="utf-8")
        for answer in (TIMED_OUT, REFUSED, NOT_PROVEN, (503, b"{}"), (200, b"not json")):
            self.assertEqual(self.pass_(answer, 9999)[0], 0)
        self.assertEqual((len(self.outbox()), self.notices()), (1, []))

    def test_a_lost_final_response_is_settled_by_the_next_get_not_the_resend(self):
        out, _ = self.first_post()
        self.pass_(self.NOT_FOUND, 100, post=attest.MaybeSent(ConnectionResetError()))
        self.assertEqual((len(self.outbox()), self.notices()), (1, []))
        self.assertEqual(self.pass_(self.reply(out, "queued"), 999)[0], 0)
        self.assertEqual((self.pass_(self.reply(out, "delivered"), 999)[0], self.outbox(), self.notices()), (1, [], []))

    def test_a_resend_answer_alone_settles_nothing_except_a_definite_refusal(self):
        out, _ = self.first_post()
        for name, answer in (("malformed", (200, b"not json")), ("wrong id", (200, b'{"delivery_id":"x","state":"delivered"}')),
                             ("5xx", (503, b"{}")), ("429", (429, b"{}")), ("proof", NOT_PROVEN), ("refused", REFUSED)):
            with self.subTest(name):
                self.assertEqual(self.pass_(self.NOT_FOUND, 100, post=answer)[0], 0)
                self.assertEqual(self.sent.call_count, 1)
                [path] = self.outbox()
                path.write_text(json.dumps({**self.entry(), "tries": 0, "last_post": 0}), encoding="utf-8")
        self.assertEqual((len(self.outbox()), self.notices()), (1, []))
        self.assertEqual(self.pass_(self.NOT_FOUND, 100, post=(409, b'{"error":"changed content"}'))[0], 1)
        [notice] = self.notices()
        self.assertEqual((self.outbox(), notice["refs"]), ([], [out["id"]]))
        self.assertIn("HTTP 409", notice["body"])

    def test_an_entry_without_a_body_is_judged_as_it_was(self):
        self.first_post()
        self.legacy()
        self.assertEqual(self.pass_(self.NOT_FOUND, 100)[0], 1)
        self.sent.assert_not_called()
        self.assertIn("holds no record", self.notices()[0]["body"])


if __name__ == "__main__":
    unittest.main()
