"""oc#201, the Telegram bridge (OC ruling room:159831, REV room:159817): The owner's private chat reaches the OC as a say, the OC
answers only by `say to=phone`, and the bot token is in no log line, event or exception. The Bot API is faked.

    python -m unittest room.tests.test_telegram
"""
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from room import bridge, db, mcp, registry, roomconfig, telegram
from room import telegram_route as route
from room.store import Store
from room.tests.registry_fixture import isolated_registry

ARC = "T_arc"
TOKEN = "123456789:AAEhBP0av28AAAAAAAAAAAAAAAAAAAAAAAA"
UID = 42


def update(n, text="hi", uid=UID, chat_id=UID, chat_type="private", **extra):
    msg = {"chat": {"id": chat_id, "type": chat_type}, "from": {"id": uid}}
    if text is not None:
        msg["text"] = text
    return {"update_id": n, "message": dict(msg, **extra)}


class FakeApi:
    """The Bot API: `batches` are served to getUpdates in turn; every call is kept; `fail` raises on the named method."""
    def __init__(self):
        self.batches, self.calls, self.fail = [], [], {}

    def __call__(self, token, method, params, timeout):
        self.calls.append((token, method, params))
        if method in self.fail:
            raise telegram.TelegramError(telegram.scrub(self.fail[method], token))
        return self.batches.pop(0) if method == "getUpdates" and self.batches else []

    def sent(self):
        return [p["text"] for _, m, p in self.calls if m == "sendMessage"]


class Telegram(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)    # registered first, so it runs last: after every lock a test took is released
        patch =mock.patch.object(registry, "PATH", self.tmp / "rooms.json")      # absent: the live registry names no other room
        patch.start()
        self.addCleanup(patch.stop)
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self.cfg_path = self.tmp / "telegram.json"
        self.api, self.t = FakeApi(), None
        self.clock = 1000.0
        self.holders = ["oc"]
        self.t = telegram.Telegram(self.store, self.log, ARC, lambda: list(self.holders), path=self.cfg_path,
                                   api=self.api, now=lambda: self.clock, shared=self.tmp / "spool",
                                   rooms=lambda: ["tsar"], legacy=lambda: {})

    def tearDown(self):
        self.t._release()                     # Windows will not delete a spool whose poll lock is still held
        self.log.close()

    def configure(self, **kw):
        self.cfg_path.write_text(json.dumps(dict({"token": TOKEN, "user_id": UID}, **kw)), encoding="utf-8")

    def events(self, event=None):
        evs = sorted(self.store.events.values(), key=lambda e: e["seq"])
        return [e for e in evs if event is None or (e.get("meta") or {}).get("event") == event]

    def says(self):
        return [e for e in self.events() if e["from"] == "jake"]

    # ---- config -------------------------------------------------------------------------------------------------
    def test_no_config_is_idle_and_quiet(self):
        self.assertEqual(self.t.pass_(), 0)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.events(), [])

    def test_malformed_config_keeps_the_last_good_one_and_logs_once(self):
        self.configure()
        self.api.batches = [[update(1, "one")]]
        self.assertEqual(self.t.pass_(), 1)
        self.cfg_path.write_text('{"token": "nope"', encoding="utf-8")
        self.api.batches = [[update(2, "two")]]
        self.assertEqual(self.t.pass_(), 1)                       # still polling on the last good config
        self.t.pass_()
        bad = self.events("telegram_config_bad")
        self.assertEqual(len(bad), 1)
        self.assertNotIn("nope", bad[0]["body"])

    def test_config_with_a_bad_field_is_malformed(self):
        for body in ({"token": TOKEN, "user_id": "4x2"}, {"token": TOKEN, "user_id": "-5"}, {"token": TOKEN, "user_id": ""},
                     {"token": TOKEN, "user_id": True}, {"token": "x", "user_id": 1}, {"user_id": 1}, [1]):
            self.cfg_path.write_text(json.dumps(body), encoding="utf-8")
            with self.assertRaises(ValueError):
                telegram.read_config(self.cfg_path)

    def test_a_user_id_pasted_as_a_digit_string_is_accepted(self):
        self.configure(user_id="42")
        self.assertEqual(telegram.read_config(self.cfg_path), {"token": TOKEN, "user_id": 42})

    def test_a_corrected_config_starts_clean_behind_no_old_backoff(self):
        self.configure()
        self.api.fail["getUpdates"] = "401"
        for _ in range(5):
            self.t.pass_()
            self.clock = self.t.retry_at + 1
        self.api.fail["getUpdates"] = "401"
        self.t.pass_()
        self.assertGreater(self.t.retry_at, self.clock)           # backing off now
        del self.api.fail["getUpdates"]
        self.configure(user_id=43)                                 # The owner fixes the file
        before = len(self.api.calls)
        self.t.pass_()
        self.assertEqual(len(self.api.calls), before + 1)          # polled at once, not 60 s later

    # ---- inbound ------------------------------------------------------------------------------------------------
    def test_a_paired_private_text_becomes_a_say_from_the_owner_to_the_oc(self):
        self.configure()
        self.api.batches = [[update(7, "ship it")]]
        self.assertEqual(self.t.pass_(), 1)
        (ev,) = self.says()
        self.assertEqual((ev["to"], ev["kind"], ev["body"], ev["meta"]["via"]),
                         (["oc"], "say", "[via telegram] ship it", "telegram"))

    def test_the_accept_check_needs_private_and_chat_id_and_from_id(self):
        self.configure()
        texts = ("SECRET-ONE", "SECRET-TWO", "SECRET-THREE", "SECRET-FOUR")
        self.api.batches = [[update(1, texts[0], chat_type="supergroup"), update(2, texts[1], chat_id=99),
                             update(3, texts[2], uid=99), update(4, texts[3], uid=99, chat_id=99)]]
        self.assertEqual(self.t.pass_(), 0)
        self.assertEqual(self.says(), [])
        self.assertEqual(self.api.sent(), [])                      # no reply to a stranger
        dropped = self.events("telegram_dropped")
        self.assertEqual(len(dropped), 4)
        for e in dropped:
            for text in texts:
                self.assertNotIn(text, e["body"])                  # the sender's id, never its text

    def test_a_non_text_message_from_the_owner_gets_a_text_only_reply(self):
        self.configure()
        self.api.batches = [[update(1, text=None, photo=[{}])]]
        self.assertEqual(self.t.pass_(), 0)
        self.assertEqual(self.api.sent(), [telegram.TEXT_ONLY])
        self.assertEqual(self.says(), [])

    def test_start_gets_the_setup_reply_and_is_not_mail(self):
        self.configure()
        self.api.batches = [[update(1, "/start")]]
        self.assertEqual(self.t.pass_(), 0)
        self.assertEqual(self.api.sent(), [telegram.START_REPLY])
        self.assertEqual(self.says(), [])

    def test_no_oc_seated_is_told_to_the_owner_and_not_silently_lost(self):
        self.configure()
        self.holders = []
        self.api.batches = [[update(1, "anyone?")]]
        self.assertEqual(self.t.pass_(), 0)
        self.assertEqual(len(self.api.sent()), 1)
        self.assertIn("No OC", self.api.sent()[0])

    # ---- the offset ---------------------------------------------------------------------------------------------
    def test_the_offset_advances_past_each_recorded_update_and_survives_a_new_instance(self):
        self.configure()
        self.api.batches = [[update(5, "a"), update(6, "b")]]
        self.t.pass_()
        self.assertEqual(route.offset(self.tmp / "spool", "123456789"), 7)      # shared, namespaced by bot id
        self.t._release()                                                      # a new daemon takes the poll lock over
        again = telegram.Telegram(self.store, self.log, ARC, lambda: ["oc"], path=self.cfg_path, api=self.api,
                                  now=lambda: self.clock, shared=self.tmp / "spool", rooms=lambda: ["tsar"], legacy=lambda: {})
        self.addCleanup(again._release)
        again.pass_()
        (_, _, last_params) = [c for c in self.api.calls if c[1] == "getUpdates"][-1]
        self.assertEqual(last_params["offset"], 7)

    def test_the_offset_does_not_advance_when_the_spool_write_fails(self):
        self.configure()
        self.api.batches = [[update(5, "a")]]
        with mock.patch.object(route, "put", side_effect=OSError("disk")):
            self.t.pass_()
        self.assertEqual(route.offset(self.tmp / "spool", "123456789"), 0)       # spooled first, offset second
        self.assertEqual(len(self.events("telegram_spool_failed")), 1)

    # ---- P45-7: the callback is always answered, a failed update holds the offset, and "not polling" has a reason -------------
    def tap(self, n, room="tsar"):
        return {"update_id": n, "callback_query": {"id": f"c{n}", "data": f"d:{room}:{'a' * 12}:a", "from": {"id": UID},
                                                   "message": {"chat": {"id": UID, "type": "private"}}}}

    def answers(self):
        return [(p["callback_query_id"], p["text"]) for _, m, p in self.api.calls if m == "answerCallbackQuery"]

    def test_a_failed_spool_answers_not_recorded_holds_the_offset_and_stops_the_batch(self):
        self.configure()
        self.api.batches = [[self.tap(5), update(6, "@tsar later")]]
        with mock.patch.object(route, "put", side_effect=OSError("disk")) as put:
            self.t.pass_()
        self.assertEqual(self.answers(), [("c5", "Not recorded")])               # never "Recorded" before the spool write succeeded
        self.assertEqual(route.offset(self.tmp / "spool", "123456789"), 0)
        put.assert_called_once()                                                 # update 6 was not tried behind the failed one
        self.assertEqual(self.t.status()["why"], "stuck on one update: spool failed")

    def test_any_handling_failure_still_answers_holds_the_offset_and_is_said_once(self):
        self.configure()
        self.t.rooms = mock.Mock(side_effect=RuntimeError("registry gone"))
        for _ in range(3):
            self.api.batches = [[self.tap(5)]]                                   # Telegram hands the same update again
            self.t.pass_()
        self.assertEqual(self.answers(), [("c5", "Not accepted")] * 3)
        self.assertEqual(route.offset(self.tmp / "spool", "123456789"), 0)
        self.assertEqual(len(self.events("telegram_handle_failed")), 1)
        self.t.rooms = lambda: ["tsar"]                                          # healed: the update goes through and the status clears
        self.api.batches = [[self.tap(5)]]
        self.t.pass_()
        self.assertEqual((self.answers()[-1], route.offset(self.tmp / "spool", "123456789"), self.t.status()["polling"]),
                         (("c5", "Recorded"), 6, True))

    def test_a_failed_spinner_answer_is_noted_not_silent(self):
        self.configure()
        self.api.batches = [[self.tap(5)]]
        self.api.fail["answerCallbackQuery"] = "query is too old"
        self.t.pass_()
        self.assertEqual(len(self.events("telegram_answer_failed")), 1)
        self.assertEqual(route.offset(self.tmp / "spool", "123456789"), 6)       # the tap itself was spooled

    def test_the_status_names_each_reason_for_not_polling_once_and_clears_when_polling(self):
        self.configure()
        self.assertEqual(self.t.status()["why"], "no poll yet")
        other = route.PollLock(self.tmp / "spool", "123456789")
        self.assertTrue(other.try_acquire())
        self.t.pass_()
        self.assertIn("poll lock is held by another process", self.t.status()["why"])
        self.t.pass_()
        self.assertEqual(len(self.events("telegram_not_polling")), 1)            # once per change, not per pass
        other.release()
        self.api.fail["getUpdates"] = f"HTTP 502 for {TOKEN}"
        self.t.pass_()
        self.assertEqual(self.t.status()["why"], "backing off after 1 failed polls")
        self.t.pass_()                                                           # still inside the backoff: no new line, no poll
        self.assertEqual(len([c for c in self.api.calls if c[1] == "getUpdates"]), 1)
        self.assertGreater(self.t.status()["retry_in_s"], 0)
        self.assertNotIn(TOKEN, json.dumps(self.t.status()) + json.dumps([e["body"] for e in self.events("telegram_not_polling")]))
        del self.api.fail["getUpdates"]
        self.clock += 120
        self.t.pass_()
        self.assertEqual(self.t.status()["polling"], True)

    def test_a_drain_that_cannot_record_keeps_the_file_for_the_next_pass(self):
        self.configure()
        self.api.batches = [[update(5, "a")]]
        self.t.oc_holders = lambda: (_ for _ in ()).throw(OSError("disk"))
        self.t.pass_()
        self.assertEqual(self.says(), [])
        self.t.oc_holders = lambda: ["oc"]
        self.assertEqual(self.t.pass_(), 1)
        self.assertEqual(len(self.says()), 1)

    def test_a_replayed_spool_file_is_delivered_once(self):
        self.configure()
        self.api.batches = [[update(5, "a")]]
        self.t.pass_()
        route.put(self.tmp / "spool", "123456789_42", "tsar", 5, {"text": "a", "how": "default"})    # the crash replay
        self.t.pass_()
        self.assertEqual(len(self.says()), 1)

    def test_a_crash_between_the_record_and_the_watermark_does_not_record_the_text_twice(self):
        self.configure()
        self.api.batches = [[update(5, "a")]]
        with mock.patch.object(route, "done", side_effect=OSError("disk")):
            self.t.pass_()                                         # recorded, then the watermark and unlink fail
        self.assertEqual(len(self.says()), 1)
        self.assertEqual(self.t.pass_(), 0)                        # the file is still there: redelivered, keyed, not recorded
        self.assertEqual(len(self.says()), 1)

    # ---- failures and the token ---------------------------------------------------------------------------------
    def test_a_poll_failure_logs_down_once_backs_off_to_the_cap_and_logs_up_on_recovery(self):
        self.configure()
        self.api.fail["getUpdates"] = f"boom https://api.telegram.org/bot{TOKEN}/getUpdates"
        gaps = []
        for _ in range(9):
            self.clock += 1000
            before = self.clock
            self.t.pass_()
            gaps.append(self.t.retry_at - before)
        self.assertEqual(len(self.events("telegram_down")), 1)
        self.assertEqual(gaps[:3], [2, 4, 8])
        self.assertEqual(gaps[-1], telegram.BACKOFF_MAX_S)
        n = len(self.api.calls)
        self.t.pass_()                                             # still inside the backoff: no call
        self.assertEqual(len(self.api.calls), n)
        del self.api.fail["getUpdates"]
        self.clock = self.t.retry_at + 1
        self.t.pass_()
        self.assertEqual(len(self.events("telegram_up")), 1)

    def test_stopping_the_poller_thread_frees_the_poll_lock_for_the_next_poller(self):
        """oc#274 S2 (OC 290702, REV 290734): the daemon's poller releases on its own thread after the loop exits."""
        isolated_registry(self)                                 # room.__main__ loads the registry on import
        from room.__main__ import poller
        self.configure()
        stop, passed = threading.Event(), threading.Event()
        def one_pass():
            self.t.pass_()
            passed.set()
        th = threading.Thread(target=poller, args=("telegram", 0.01, one_pass, self.store, stop, self.t._release))
        th.start()
        self.assertTrue(passed.wait(5))
        other = route.PollLock(self.tmp / "spool", "123456789")
        self.addCleanup(other.release)
        self.assertFalse(other.try_acquire())                   # the running poller holds it
        stop.set()
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertTrue(other.try_acquire())                    # stopped: a second poller takes it

    def test_the_token_is_in_no_event_body_or_meta(self):
        self.configure()
        self.api.fail["getUpdates"] = f"HTTPSConnectionPool: /bot{TOKEN}/getUpdates failed"
        self.t.pass_()
        for e in self.events():
            self.assertNotIn(TOKEN, json.dumps(e))
            self.assertNotIn("AAEhBP0av28", json.dumps(e))

    def test_a_bot_token_in_the_owners_text_is_scrubbed_from_the_recorded_say_and_the_undelivered_note(self):
        """P36-3 (2-c2cx-F2): scrub removes bot-token patterns only; ordinary words pass through unchanged."""
        self.configure()
        self.api.batches = [[update(1, f"paste {TOKEN} ok, plain words")]]
        self.assertEqual(self.t.pass_(), 1)
        body = self.says()[0]["body"]
        self.assertNotIn("AAEh", body)
        self.assertIn("paste <token> ok, plain words", body)
        self.assertEqual(telegram.scrub(telegram.scrub(f"x {TOKEN}")), "x <token>")      # idempotent
        self.holders = []
        self.api.batches = [[update(2, f"again {TOKEN}")]]
        self.api.fail["sendMessage"] = "down"
        self.t.pass_()
        undelivered = self.events("telegram_undelivered")
        self.assertEqual(len(undelivered), 1)
        self.assertNotIn("AAEh", undelivered[0]["body"])
        self.assertIn("again <token>", undelivered[0]["body"])

    def test_scrub_takes_the_token_and_anything_shaped_like_one(self):
        other = "987654321:ZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZ"
        out = telegram.scrub(f"{TOKEN} and {other} at /bot{TOKEN}/x", TOKEN)
        self.assertNotIn("AAEh", out)
        self.assertNotIn("ZZZZ", out)

    # ---- outbound -----------------------------------------------------------------------------------------------
    def test_send_goes_to_the_paired_chat(self):
        self.configure()
        self.t.pass_()
        self.t.send("on it", "room:1")
        self.assertEqual(self.api.calls[-1], (TOKEN, "sendMessage", {"chat_id": UID, "text": "on it"}))

    def test_send_cuts_a_long_body_with_a_pointer_to_its_room_id(self):
        self.configure()
        self.t.pass_()
        self.t.send("x" * 5000, "room:77")
        text = self.api.sent()[-1]
        self.assertEqual(len(text), telegram.MESSAGE_MAX)
        self.assertTrue(text.endswith("room:77]"))

    def test_send_reads_the_file_itself_before_any_poll_has_loaded_it(self):
        self.configure()
        self.t.send("first", "room:1")                             # no pass_ yet
        self.assertEqual(self.api.calls[-1], (TOKEN, "sendMessage", {"chat_id": UID, "text": "first"}))

    def test_send_falls_back_to_the_last_good_config_when_the_file_turns_malformed(self):
        self.configure()
        self.t.pass_()
        self.cfg_path.write_text("{oops", encoding="utf-8")
        self.t.send("still", "room:1")
        self.assertEqual(self.api.calls[-1][2]["chat_id"], UID)

    def test_send_with_no_config_fails_loud(self):
        with self.assertRaises(telegram.TelegramError):
            self.t.send("hello", "room:1")

    # ---- the say-target -----------------------------------------------------------------------------------------
    def test_phone_is_reserved_and_never_a_relay_address(self):
        self.assertIn("phone", roomconfig.RESERVED)
        self.assertEqual(bridge.relay_addresses(["phone", "room", "jake", "oc"], {"oc"}), ["jake"])

    def test_a_failed_send_is_a_say_back_to_the_sender_and_a_good_one_is_delivered(self):
        room = mcp.Room(self.store, self.log, ARC)
        room.phone = self.t
        self.configure()
        self.t.pass_()
        sent = db.record(self.log, self.store, frm="oc", to=["phone"], kind="say", arc=ARC, body="hello")
        self.assertEqual(room._send_phone("oc", sent, "hello"), {"delivered": True})
        self.api.fail["sendMessage"] = f"down at /bot{TOKEN}/sendMessage"
        out = room._send_phone("oc", sent, "again")
        self.assertFalse(out["delivered"])
        self.assertNotIn(TOKEN, out["phone_error"])
        (note,) = self.events("telegram_send_failed")
        self.assertEqual((note["from"], note["to"], note["kind"], note["refs"]), ("room", ["oc"], "say", [sent["id"]]))
        self.assertNotIn(TOKEN, note["body"])


if __name__ == "__main__":
    unittest.main()
