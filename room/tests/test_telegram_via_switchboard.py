"""T3 S3c (design r2 §4-§5): with ROOM_TELEGRAM_VIA_SWITCHBOARD a room drains its inbox and sends through the switchboard, and holds no pairing.

    python -m unittest room.tests.test_telegram_via_switchboard
"""
import http.server
import json
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import attest, config, db, mcp, switchboard_creds as creds, switchboard_port, telegram
from room import telegram_route as route
from room.store import Store
from room.tests.test_telegram import ARC, TOKEN, UID, FakeApi

ROOM_TOKEN = "r" * 40
ACCT = route.account(TOKEN.split(":")[0], UID)


class Switchboard(http.server.BaseHTTPRequestHandler):
    """Records each POST (path, Authorization, JSON body) and answers what its server was told to. It proves itself first, as the real
    switchboard does (attest.py): the prove route answers the room's own token's MAC and is not recorded."""
    protocol_version = "HTTP/1.1"           # the proof and the send share one socket

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(raw)
        if self.path == switchboard_port.PROVE_PATH:
            status, answer = 200, attest.answer(ROOM_TOKEN, attest.SWITCHBOARD_CALL, body["caller"], "switchboard",
                                                self.server.server_address[1], attest.challenge(body, ("caller",)))
        else:
            self.server.seen.append((self.path, self.headers.get("Authorization"), body))
            status, answer = self.server.answer
        data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class Rig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        outbound = self.tmp.joinpath(*creds.ROOM_COPY)
        outbound.parent.mkdir(parents=True)
        outbound.write_text(ROOM_TOKEN, encoding="ascii")
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Switchboard)
        self.srv.seen, self.srv.answer = [], (200, {"sent": True})
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        for patch in (mock.patch.object(config, "TELEGRAM_VIA_SWITCHBOARD", True), mock.patch.object(config, "ROOM_HOME", self.tmp),
                      mock.patch.object(switchboard_port, "PORT", self.srv.server_address[1])):
            patch.start()
            self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.api, self.holders, self.spool = FakeApi(), ["oc"], self.tmp / "spool"
        self.pairing = self.tmp / "pairing-that-must-not-be-read"
        self.pairing.mkdir()                                            # reading it as a file would fail loudly
        self.t = telegram.Telegram(self.store, self.log, ARC, lambda: list(self.holders), path=self.pairing, api=self.api,
                                   room_id="kestrel", shared=self.spool, rooms=lambda: ["kestrel"], legacy=self.no_legacy)
        self.addCleanup(self.t._release)

    @staticmethod
    def no_legacy():
        raise AssertionError("the room looked for old per-room pairings")

    def spool_text(self, uid=5, text="hello"):
        route.put(self.spool, ACCT, "kestrel", uid, {"text": text, "how": "prefix"})

    def notes(self, event):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == event]


class Drain(Rig):
    def test_a_pass_only_drains_and_touches_no_pairing_lock_bot_or_switchboard(self):
        self.spool_text()
        with mock.patch.object(telegram, "read_config", side_effect=AssertionError("pairing read")):
            self.assertEqual(self.t.pass_(), 1)
        self.assertEqual((self.api.calls, self.srv.seen, self.t.pollock), ([], [], None))
        self.assertFalse(any(self.spool.glob("*/poll.lock")))
        [event] = [e for e in self.store.events.values() if (e.get("meta") or {}).get("via") == "telegram"]
        self.assertEqual((event["from"], event["to"], event["body"]), ("jake", ["oc"], telegram.VIA + "hello"))
        self.assertEqual(route.pending(self.spool, "kestrel"), [])

    def test_migrate_does_nothing(self):
        self.assertFalse(self.t.migrate())
        self.assertEqual(self.api.calls, [])


class Send(Rig):
    def test_say_to_phone_posts_the_text_and_ref_with_the_rooms_bearer_and_reads_no_pairing(self):
        with mock.patch.object(telegram, "read_config", side_effect=AssertionError("pairing read")):
            self.assertIsNone(self.t.send("hi", "room:7"))
        self.assertEqual(self.srv.seen, [("/api/telegram/send", f"Bearer {ROOM_TOKEN}", {"text": "hi", "reply": False, "ref": "room:7"})])
        self.assertEqual(self.api.calls, [])

    def test_the_outcome_classes(self):
        refused = (200, {"sent": True})
        for status, body, want in ((502, {"error": "sendMessage: TimeoutError: timed out"}, telegram.TelegramUnconfirmed),
                                   (500, {}, telegram.TelegramUnconfirmed), (504, {}, telegram.TelegramUnconfirmed),
                                   (429, {}, telegram.TelegramUnconfirmed), (408, {}, telegram.TelegramUnconfirmed),
                                   (200, b"not json", telegram.TelegramUnconfirmed), (200, {"sent": False}, telegram.TelegramUnconfirmed),
                                   (503, {"error": "no Telegram pairing is configured"}, telegram.TelegramError),
                                   (400, {"error": "a say to the phone takes a ref"}, telegram.TelegramError),
                                   (401, {}, telegram.TelegramError), (409, {}, telegram.TelegramError), (404, {}, telegram.TelegramError)):
            self.srv.answer = (status, body)
            with self.subTest(status=status, body=body), self.assertRaises(want) as caught:
                self.t.send("hi", "room:7")
            self.assertEqual(isinstance(caught.exception, telegram.TelegramUnconfirmed), want is telegram.TelegramUnconfirmed)
            self.assertNotIn(ROOM_TOKEN, str(caught.exception))
        self.srv.answer = refused

    def test_transport_failures(self):
        for effect, want in ((attest.MaybeSent(TimeoutError()), telegram.TelegramUnconfirmed),
                             (attest.MaybeSent(ConnectionResetError()), telegram.TelegramUnconfirmed),
                             (attest.NotSent(ConnectionRefusedError()), telegram.TelegramError),
                             (attest.NotSent(TimeoutError()), telegram.TelegramError),
                             (attest.ProofRefused("not the switchboard"), telegram.TelegramError)):
            with self.subTest(effect=repr(effect)), mock.patch.object(switchboard_port, "request", side_effect=effect), \
                    self.assertRaises(want) as caught:
                self.t.send("hi", "room:7")
            self.assertEqual(isinstance(caught.exception, telegram.TelegramUnconfirmed), want is telegram.TelegramUnconfirmed)
            self.assertNotIn(ROOM_TOKEN, str(caught.exception))

    def test_a_port_that_cannot_prove_the_rooms_token_is_sent_nothing(self):
        self.tmp.joinpath(*creds.ROOM_COPY).write_text("x" * 40, encoding="ascii")        # the room now holds a token the fake does not
        with self.assertRaises(telegram.TelegramError) as caught:
            self.t.send("hi", "room:7")
        self.assertNotIsInstance(caught.exception, telegram.TelegramUnconfirmed)
        self.assertEqual(self.srv.seen, [])

    def test_no_credential_is_a_definite_nothing_sent(self):
        self.tmp.joinpath(*creds.ROOM_COPY).unlink()
        with self.assertRaises(telegram.TelegramError) as caught:
            self.t.send("hi", "room:7")
        self.assertNotIsInstance(caught.exception, telegram.TelegramUnconfirmed)
        self.assertEqual(self.srv.seen, [])


class NoOcReply(Rig):
    def drain(self):
        self.holders.clear()
        self.spool_text(text="anyone?")
        self.t._drain()

    def test_the_reply_goes_for_the_spool_files_account_and_a_200_leaves_no_note(self):
        self.drain()
        self.assertEqual(self.srv.seen, [("/api/telegram/send", f"Bearer {ROOM_TOKEN}",
                                          {"text": "No OC is seated in kestrel, so that was not delivered.", "reply": True, "account": ACCT})])
        self.assertEqual((self.notes("telegram_undelivered"), route.pending(self.spool, "kestrel")), ([], []))

    def test_a_definite_refusal_records_the_text_as_not_delivered(self):
        self.srv.answer = (400, {"error": "x"})
        self.drain()
        [note] = self.notes("telegram_undelivered")
        self.assertIn("no reply could be sent; the owner's text, not delivered: anyone?", note["body"])
        self.assertEqual(len(self.notes("telegram_reply_failed")), 1)
        self.assertEqual(route.pending(self.spool, "kestrel"), [])

    def test_a_502_from_an_upstream_timeout_is_unconfirmed_and_the_text_is_retained(self):
        self.srv.answer = (502, {"error": "sendMessage: TimeoutError: timed out"})
        self.drain()
        [note] = self.notes("telegram_undelivered")
        self.assertIn("the reply is unconfirmed (it may have gone); the owner's text retained: anyone?", note["body"])
        self.assertNotIn("no reply could be sent", note["body"])
        self.assertEqual((len(self.notes("telegram_reply_unconfirmed")), route.pending(self.spool, "kestrel")), (1, []))


class PhoneNotice(Rig):
    def notice(self, error):
        room = mcp.Room(self.store, self.log, ARC)
        room.phone = types.SimpleNamespace(send=mock.Mock(side_effect=error))
        out = room._send_phone("c1", {"id": "room:41"}, "hello")
        [note] = [e for e in self.store.events.values() if e["from"] == "room" and e["refs"] == ["room:41"]]
        return out, note

    def test_an_unconfirmed_send_is_never_called_not_delivered(self):
        out, note = self.notice(telegram.TelegramUnconfirmed("the switchboard answered HTTP 502; it may have been sent"))
        self.assertEqual((out["delivered"], out["unconfirmed"], note["to"]), (False, True, ["c1"]))
        self.assertTrue(note["body"].startswith("DELIVERY UNCONFIRMED to phone (room:41)"))
        self.assertNotIn("NOT DELIVERED", note["body"])

    def test_a_definite_failure_keeps_not_delivered(self):
        out, note = self.notice(telegram.TelegramError("the switchboard answered HTTP 400"))
        self.assertEqual((out["delivered"], "unconfirmed" in out), (False, False))
        self.assertTrue(note["body"].startswith("NOT DELIVERED to phone (room:41)"))


class FlagOff(Rig):
    def test_flag_off_the_room_sends_itself_and_makes_no_switchboard_request(self):
        pairing = self.tmp / "pairing.json"
        pairing.write_text(json.dumps({"token": TOKEN, "user_id": UID}), encoding="utf-8")
        t = telegram.Telegram(self.store, self.log, ARC, lambda: ["oc"], path=pairing, api=self.api, room_id="kestrel", shared=self.spool,
                              rooms=lambda: ["kestrel"], legacy=lambda: {})
        with mock.patch.object(config, "TELEGRAM_VIA_SWITCHBOARD", False), mock.patch.object(telegram.registry, "load", return_value={"kestrel": {}}):
            t.send("hi", "room:7")                           # one registered room: no prefix, whatever this box's registry holds
        self.assertEqual((self.api.sent(), self.srv.seen), (["hi"], []))


if __name__ == "__main__":
    unittest.main()
