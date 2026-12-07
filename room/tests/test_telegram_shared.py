"""oc#289 12a: one owner, one phone, one pairing. Every room sends through the machine's pairing file
(%LOCALAPPDATA%\\TSaR\\telegram_secret\\pairing.json); no room has a pairing of its own and none reads another room's folder.
The old per-room telegram.json is migrated in once by the daemon, never by a chair, and never over a conflict.

    python -m unittest room.tests.test_telegram_shared
"""
import http.server
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from room import db, registry, resolve, telegram
from room.store import Store
from room.tests.test_telegram import ARC, TOKEN, UID, FakeApi

OTHER = "987654321:" + "B" * 30


class Shared(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.log = db.Log(self.tmp / "room.db")
        self.store = Store()
        self.pairing = self.tmp / "secret" / "pairing.json"
        self.homes = {}                                          # {room: its old state folder}
        self.api = FakeApi()

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def room(self, room_id="kestrel"):
        return telegram.Telegram(self.store, self.log, ARC, lambda: ["oc"], path=self.pairing, api=self.api, room_id=room_id,
                                 shared=self.tmp / "spool", rooms=lambda: ["tsar", "kestrel"], legacy=lambda: self.homes,
                                 probe=lambda r: True)

    def pair(self, path, token=TOKEN, uid=UID):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"token": token, "user_id": uid}), encoding="utf-8")

    def old(self, room_id, token=TOKEN, uid=UID):
        self.homes[room_id] = self.tmp / room_id
        self.pair(self.homes[room_id] / "telegram.json", token, uid)

    def events(self, event):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == event]

    def everything(self):
        return json.dumps(list(self.store.events.values())) + (self.pairing.parent / "pairing.lock").name

    # ---- the one pairing -------------------------------------------------------------------------------------------
    def test_any_room_sends_through_the_machines_pairing_with_its_prefix(self):
        self.pair(self.pairing)
        with mock.patch.object(registry, "load", return_value={"tsar": {}, "kestrel": {}}):
            self.room().send("hi", "room:1")
        self.assertEqual((self.api.sent(), self.api.calls[0][0]), (["[kestrel] hi"], TOKEN))

    def test_the_default_pairing_file_is_the_fenced_product_folder(self):
        self.assertEqual(telegram.pairing_path(), resolve.pairing_dir() / "pairing.json")
        self.assertIn(resolve.real(str(resolve.pairing_dir())), resolve.secret_roots())

    def test_the_runtime_ignores_ROOM_TELEGRAM_and_a_rooms_own_old_file(self):
        env = self.tmp / "env.json"
        self.pair(env, OTHER, 9)
        self.old("kestrel", OTHER, 7)
        self.pair(self.pairing)
        with mock.patch.dict("os.environ", {"ROOM_TELEGRAM": str(env)}):
            self.assertEqual(self.room()._read()["user_id"], UID)

    def test_a_malformed_pairing_is_named_in_the_send_refusal_and_sends_nothing(self):
        self.pairing.parent.mkdir(parents=True)
        self.pairing.write_text('{"token": "nope"', encoding="utf-8")
        self.old("tsar")                                         # an old file never fills in for a bad pairing
        with self.assertRaises(telegram.TelegramError) as caught:
            self.room().send("x", "room:1")
        self.assertIn("malformed", str(caught.exception))
        self.assertEqual(self.api.calls, [])

    def test_no_pairing_is_a_named_error(self):
        with self.assertRaises(telegram.TelegramError) as caught:
            self.room().send("b", "room:2")
        self.assertIn("no Telegram pairing", str(caught.exception))

    def test_the_prefix_goes_on_before_the_cap_and_only_with_several_rooms(self):
        self.pair(self.pairing)
        with mock.patch.object(registry, "load", return_value={"tsar": {}, "kestrel": {}}):
            self.room().send("x" * (telegram.MESSAGE_MAX + 50), "room:9")
        text = self.api.sent()[0]
        self.assertEqual((text.startswith("[kestrel] x"), len(text), text.endswith("room:9]")), (True, telegram.MESSAGE_MAX, True))
        with mock.patch.object(registry, "load", return_value={"tsar": {}}):
            self.assertEqual(telegram.room_prefix("tsar"), "")
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("bad")):
            self.assertEqual(telegram.room_prefix("tsar"), "")

    # ---- the migration ---------------------------------------------------------------------------------------------
    def test_identical_old_files_migrate_once_the_sources_stay_and_the_token_is_in_no_event(self):
        self.old("tsar")
        self.old("kestrel")
        t = self.room()
        self.assertTrue(t.migrate())
        self.assertEqual(telegram.read_config(self.pairing), {"token": TOKEN, "user_id": UID})
        (ev,) = self.events("telegram_migrated")
        self.assertIn("bot 123456789", ev["body"])
        self.assertNotIn("AAEhBP0av28", self.everything())
        self.assertTrue((self.homes["tsar"] / "telegram.json").exists())          # nothing deletes the owner's secret
        self.assertFalse(t.migrate())                                            # present now: never touched again
        self.assertEqual(len(self.events("telegram_migrated")), 1)

    def test_different_old_pairings_are_refused_naming_only_the_rooms(self):
        for other, name in (((OTHER, UID), "another bot"), ((TOKEN.split(":")[0] + ":" + "Z" * 30, UID), "same bot, other token"),
                            ((TOKEN, UID + 1), "same bot, other user")):
            with self.subTest(case=name):
                self.homes.clear()
                self.old("tsar")
                self.old("kestrel", *other)
                self.assertFalse(self.room().migrate())
                self.assertFalse(self.pairing.exists())
        refusal = self.events("telegram_migrate_refused")[-1]
        self.assertIn("kestrel, tsar", refusal["body"])
        for secret in (TOKEN, OTHER, "AAEhBP0av28", "BBBBBBBB"):
            self.assertNotIn(secret, self.everything())

    def test_an_unreadable_old_file_blocks_the_migration_by_room_name(self):
        self.old("tsar")
        self.homes["kestrel"] = self.tmp / "kestrel"
        (self.homes["kestrel"]).mkdir()
        (self.homes["kestrel"] / "telegram.json").write_text('{"token": "nope"', encoding="utf-8")
        self.assertFalse(self.room().migrate())
        self.assertFalse(self.pairing.exists())
        self.assertIn("kestrel", self.events("telegram_migrate_refused")[0]["body"])

    def test_an_existing_pairing_even_a_malformed_one_is_never_replaced(self):
        self.old("tsar")
        self.pairing.parent.mkdir(parents=True)
        self.pairing.write_text('{"token": "nope"', encoding="utf-8")
        self.assertFalse(self.room().migrate())
        self.assertEqual(self.pairing.read_text(encoding="utf-8"), '{"token": "nope"')
        self.pair(self.pairing, OTHER, 5)
        self.assertFalse(self.room().migrate())
        self.assertEqual(telegram.read_config(self.pairing)["user_id"], 5)

    def test_no_old_file_anywhere_writes_nothing(self):
        self.homes["tsar"] = self.tmp / "tsar"
        self.assertFalse(self.room().migrate())
        self.assertFalse(self.pairing.exists())

    def test_two_daemons_booting_together_write_one_pairing_and_one_event_each_reads_it_back(self):
        self.old("tsar")
        self.old("kestrel")
        results, rooms = [], [self.room("tsar"), self.room("kestrel")]
        gate = threading.Barrier(2)

        def boot(t):
            gate.wait()
            results.append(t.migrate())

        threads = [threading.Thread(target=boot, args=(t,)) for t in rooms]
        for th in threads:
            th.start()
        for th in threads:
            th.join(20)
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(len(self.events("telegram_migrated")), 1)
        self.assertEqual(telegram.read_config(self.pairing), {"token": TOKEN, "user_id": UID})


class Identity(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"room_id": self.server.answers}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Alive(unittest.TestCase):
    """12b liveness is identity: the registered port answers /api/identity as that room."""

    def serve(self, answers):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Identity)
        srv.answers = answers
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def test_a_peer_is_running_only_when_its_port_answers_as_itself(self):
        port = self.serve("kestrel")
        with mock.patch.object(registry, "get", return_value={"port": port}):
            self.assertTrue(telegram.alive("kestrel"))
            self.assertFalse(telegram.alive("tsar"))                 # something answers there, but not as tsar
        with mock.patch.object(registry, "get", return_value={"port": 1}):
            self.assertFalse(telegram.alive("kestrel"))                # nothing listening
        with mock.patch.object(registry, "get", side_effect=registry.RegistryError("unknown room")):
            self.assertFalse(telegram.alive("ghost"))
        with mock.patch.object(registry, "get", return_value={}):
            self.assertFalse(telegram.alive("kestrel"))                # a row with no port


if __name__ == "__main__":
    unittest.main()
