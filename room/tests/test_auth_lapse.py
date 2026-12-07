"""room/auth_lapse.py: the Remote Control lapse alert (G15 Fix A r2)."""
import json
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from room import auth_lapse, db, telegram
from room.store import Store

ARC, OC, SID = "T_arc", "oc", "sess-1"
NOW = datetime(2026, 10, 21, 10, 0, 0, tzinfo=timezone.utc)
LAPSE = "Remote Control disconnected — OAuth token unavailable — run /login to restore Remote Control"


def stamp(minutes_ago=0, seconds=0):
    return (NOW - timedelta(minutes=minutes_ago, seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def record(ts, content=LAPSE, **kw):
    return {"type": "system", "subtype": "informational", "content": content, "timestamp": ts, **kw}


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.path = self.dir / f"{SID}.jsonl"
        self.path.write_text("", encoding="utf-8")
        self.sent, self.send_raises, self.mode_name = [], None, "away"
        self.detector = self.new_detector()

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def send(self, text, ref):
        self.sent.append((text, ref))
        if self.send_raises is not None:
            raise self.send_raises

    def new_detector(self):
        return auth_lapse.Detector(self.log, self.store, ARC, lambda: ["oc"], lambda: self.mode_name, self.send,
                                   now=lambda: NOW.timestamp())

    def write(self, *records, raw=""):
        with open(self.path, "a", encoding="utf-8") as fh:
            for r in records:
                fh.write(json.dumps(r) + "\n")
            fh.write(raw)

    def run_pass(self, detector=None, chair=OC):
        (detector or self.detector).pass_([(chair, SID, str(self.path))])

    def events(self, name):
        return [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == name]


class TheAlert(Rig):
    def test_a_fresh_lapse_files_one_room_event_to_the_owner_and_the_oc_and_sends_one_phone_line_in_away(self):
        self.write(record(stamp(2)))
        self.run_pass()
        (ev,) = self.events(auth_lapse.EVENT)
        self.assertEqual(ev["to"], ["jake", "oc"])
        self.assertEqual(ev["body"], "Claude login lapsed on oc (Remote Control): run /login in its pane")
        self.assertEqual(self.sent, [(ev["body"], ev["id"])])
        (phone,) = self.events(auth_lapse.PHONE_EVENT)
        self.assertEqual(phone["meta"]["outcome"], "sent")

    def test_a_later_assistant_line_never_suppresses_a_fresh_lapse(self):
        self.write(record(stamp(2)), {"type": "assistant", "timestamp": stamp(1), "message": {"content": []}})
        self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 1)

    def test_a_lapse_older_than_the_age_cutoff_is_ignored(self):
        self.write(record(stamp(16)))
        self.run_pass()
        self.assertEqual(self.events(auth_lapse.EVENT), [])
        self.assertEqual(self.sent, [])

    def test_a_rescan_and_a_restart_file_nothing_and_a_second_distinct_lapse_alerts_again(self):
        self.write(record(stamp(3)))
        self.run_pass()
        self.run_pass()
        self.run_pass(self.new_detector())                 # a restart: the file is read again from its tail
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 1)
        self.write(record(stamp(1)))
        self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 2)
        self.assertEqual(len(self.sent), 2)

    def test_a_session_the_room_never_typed_into_is_read(self):
        self.write(record(stamp(1)))                       # no inject exists anywhere in this store
        self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 1)

    def test_other_system_lines_and_partial_lines_are_ignored_until_whole(self):
        self.write(record(stamp(1), content="Remote Control connected"), record(stamp(1), content="OAuth token unavailable"),
                   {"type": "user", "content": LAPSE, "timestamp": stamp(1)}, raw='{"type": "system", "subtype": "info')
        self.run_pass()
        self.assertEqual(self.events(auth_lapse.EVENT), [])

    def test_a_lapse_in_the_tail_of_a_large_transcript_is_found_and_a_cut_first_line_is_dropped(self):
        filler = json.dumps({"type": "assistant", "pad": "x" * 1000})
        with open(self.path, "a", encoding="utf-8") as fh:
            for _ in range(400):                           # about 400 KB, past FIRST_TAIL
                fh.write(filler + "\n")
        self.write(record(stamp(1)))
        self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 1)


class TheReplay(Rig):
    def failing_record(self, *fail_on):
        """db.record as the detector sees it, raising on the numbered calls (1-based) and passing every other through."""
        real, calls = db.record, []

        def record(*a, **kw):
            calls.append(1)
            if len(calls) in fail_on:
                raise OSError("database is locked")
            return real(*a, **kw)
        return mock.patch.object(db, "record", record)

    def test_an_append_that_fails_once_is_filed_exactly_once_by_the_next_ordinary_pass(self):
        self.write(record(stamp(2)))
        with self.failing_record(1):
            with self.assertRaises(OSError):
                self.run_pass()
            self.assertEqual(self.events(auth_lapse.EVENT), [])
            self.run_pass()
            self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 1)
        self.assertEqual(len(self.sent), 1)

    def test_a_replayed_batch_does_not_refile_or_resend_its_already_successful_prefix(self):
        self.write(record(stamp(3)), record(stamp(2)))
        with self.failing_record(3):                       # A's event and A's phone outcome pass; B's event raises
            with self.assertRaises(OSError):
                self.run_pass()
            self.assertEqual(len(self.sent), 1)
            self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 2)
        self.assertEqual(len(self.events(auth_lapse.PHONE_EVENT)), 2)
        self.assertEqual(len(self.sent), 2)                # one phone line per lapse, never two for the same one

    def test_a_failed_first_look_restores_its_drop_flag_with_its_offset(self):
        filler = json.dumps({"type": "assistant", "pad": "x" * 1000})
        with open(self.path, "a", encoding="utf-8") as fh:
            for _ in range(400):
                fh.write(filler + "\n")
        self.write(record(stamp(1)))
        with self.failing_record(1):
            with self.assertRaises(OSError):
                self.run_pass()
            self.assertTrue(self.detector._seen[(OC, SID, str(self.path))]["drop"])
            self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 1)

    def test_a_failure_that_never_clears_stays_loud_on_every_pass_and_loses_nothing_while_it_lasts(self):
        self.write(record(stamp(2)))
        with self.failing_record(*range(1, 50)):
            for _ in range(3):
                with self.assertRaises(OSError):
                    self.run_pass()
        self.assertEqual(self.events(auth_lapse.EVENT), [])
        self.run_pass()                                    # the failure cleared: the same record is still there to read
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 1)

    def test_a_replaced_file_restores_nothing_of_the_old_one(self):
        self.write(record(stamp(2)))
        with self.failing_record(1):
            with self.assertRaises(OSError):
                self.run_pass()
        self.path.unlink()
        self.path.write_text("", encoding="utf-8")         # a new file: another inode, another cursor
        self.write(record(stamp(1)))
        self.run_pass()
        (ev,) = self.events(auth_lapse.EVENT)
        self.assertIn(stamp(1), ev["meta"]["key"])


class TheTimestamp(Rig):
    def test_a_naive_stamp_is_read_as_utc_like_the_rest_of_the_room(self):
        self.write(record(stamp(1).rstrip("Z")))
        self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 1)

    def test_a_junk_stamp_is_ignored(self):
        self.write(record("not a time"), record(None))
        self.run_pass()
        self.assertEqual(self.events(auth_lapse.EVENT), [])


class ThePhone(Rig):
    def test_only_away_sends_and_every_other_mode_still_files_the_room_event(self):
        for n, mode in enumerate(("live", "dormant")):
            self.mode_name = mode
            self.write(record(stamp(0, 10 - n)))
            self.run_pass()
        self.assertEqual(len(self.events(auth_lapse.EVENT)), 2)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.events(auth_lapse.PHONE_EVENT), [])

    def outcome(self, exc):
        self.send_raises = exc
        self.write(record(stamp(1)))
        self.run_pass()
        (phone,) = self.events(auth_lapse.PHONE_EVENT)
        self.assertEqual(len(self.sent), 1, "never retried")
        return phone

    def test_unpaired(self):
        phone = self.outcome(telegram.TelegramUnpaired("no Telegram pairing is configured"))
        self.assertEqual(phone["meta"]["outcome"], "unpaired")

    def test_failed_names_why_and_never_asserts_the_line_was_not_delivered(self):
        phone = self.outcome(telegram.TelegramError("the switchboard is not running, so nothing was sent to Telegram"))
        self.assertEqual(phone["meta"]["outcome"], "failed")
        self.assertIn("switchboard is not running", phone["body"])      # a definitive refusal keeps its own explanation
        self.assertIn("not confirmed either way", phone["body"])
        self.assertNotIn("NOT sent", phone["body"])

    def test_a_direct_path_timeout_wrapped_as_a_telegram_error_is_not_called_undelivered(self):
        phone = self.outcome(telegram.TelegramError("sendMessage: TimeoutError: timed out"))
        self.assertEqual(phone["meta"]["outcome"], "failed")
        self.assertIn("not confirmed either way", phone["body"])
        self.assertNotIn("NOT sent", phone["body"])
        self.assertNotIn("not reached", phone["body"])

    def test_an_unexpected_error_is_failed_and_does_not_escape(self):
        phone = self.outcome(OSError("disk"))
        self.assertEqual(phone["meta"]["outcome"], "failed")

    def test_unconfirmed_says_it_may_have_been_sent_and_never_not_reached(self):
        phone = self.outcome(telegram.TelegramUnconfirmed("the switchboard did not answer; it may have been sent"))
        self.assertEqual(phone["meta"]["outcome"], "unconfirmed")
        self.assertIn("UNCONFIRMED", phone["body"])
        self.assertIn("may have been sent", phone["body"])
        self.assertNotIn("not reached", phone["body"])
        self.assertNotIn("NOT sent", phone["body"])

    def test_the_failed_outcome_scrubs_a_bot_token(self):
        phone = self.outcome(telegram.TelegramError("sendMessage: 12345678:AAAAAAAAAAAAAAAAAAAAAAAAAAAA"))
        self.assertNotIn("AAAAAAAAAAAAAAAAAAAA", phone["body"])


if __name__ == "__main__":
    unittest.main()
