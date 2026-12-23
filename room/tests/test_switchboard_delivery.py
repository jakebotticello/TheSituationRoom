"""T3 S2c2 (contract §3): the switchboard delivers spooled letters, writes the receipt before it removes the envelope, and keeps
whatever it could not deliver, named."""
import io
import json
import pathlib
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from room import attest, flags as flag_file, registry, switchboard, switchboard_delivery as delivery, switchboard_letters as letters

LETTER = {"delivery_id": "0123456789abcdef0123456789abcdef", "source_room": "alpha", "from": "revw", "dest_room": "beta",
          "to": "oc", "body": "hello", "created": "2026-10-19T01:00:00Z"}
ROWS = {"alpha": {"id": "alpha", "arc": "ARC_ONE", "port": 9001}, "beta": {"id": "beta", "arc": "ARC_TWO", "port": 9002}}
UP = {"error": None, "up": True}
OK = (200, json.dumps({"delivery_id": LETTER["delivery_id"], "stored": True, "duplicate": False}).encode())


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.rows, self.calls, self.token, self.reply, self.clock = dict(ROWS), [], "t" * 40, OK, 1000.0
        self.probe_row = UP
        for patch in (mock.patch.object(letters, "spool_root", lambda: self.root / "spool" / "letters"),
                      mock.patch.object(registry, "load", lambda *a, **k: self.rows)):
            patch.start()
            self.addCleanup(patch.stop)
        self.store = types.SimpleNamespace(deliver=lambda dest: self.token)
        self.envelope = self.spool(LETTER)

    def spool(self, letter):
        path = letters.spool_root() / letter["dest_room"] / f"{letter['source_room']}.{letter['delivery_id']}.json"
        letters._write_once(path, letter)
        return path

    def send(self, port, token, letter):
        self.calls.append((port, token, letter))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def probe(self, entry):
        return self.probe_row(entry) if callable(self.probe_row) else self.probe_row

    def run_pass(self):
        return delivery.run_pass(self.store, self.probe, self.send, lambda: self.clock)

    def tries(self):
        return json.loads(self.envelope.with_suffix(".try").read_text(encoding="utf-8"))

    def receipt(self):
        return letters.receipts_root() / "beta" / self.envelope.name

    def test_a_confirmed_letter_gets_its_receipt_while_the_envelope_still_exists(self):
        seen = []
        real = letters._write_once
        def spy(final, document):
            seen.append(self.envelope.exists())
            return real(final, document)
        with mock.patch.object(letters, "_write_once", spy):
            self.assertEqual(self.run_pass(), 1)
        self.assertEqual(seen, [True])
        self.assertFalse(self.envelope.exists())

    def test_delivery_posts_the_whole_envelope_with_the_destinations_token_and_leaves_a_receipt_with_the_content_hash(self):
        self.assertEqual(self.run_pass(), 1)
        [(port, token, sent)] = self.calls
        self.assertEqual((port, token, sent), (9002, self.token, LETTER))
        self.assertFalse(self.envelope.exists() or self.envelope.with_suffix(".try").exists())
        receipt = json.loads(self.receipt().read_text(encoding="utf-8"))
        self.assertEqual((receipt["hash"], receipt["created"]), (letters.content_hash(LETTER), LETTER["created"]))
        self.assertNotIn("body", receipt)
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(len(self.calls), 1)

    def test_a_letter_for_the_builtin_steward_goes_to_its_descriptor_port(self):
        """orch#135(a): the Steward has no registry row, so its entry is the descriptor's."""
        letter = {**LETTER, "dest_room": "steward"}
        envelope = self.spool(letter)
        self.envelope.unlink()                  # only the Steward's letter is in the spool
        with mock.patch.object(delivery.service, "lookup", return_value={"id": "steward", "arc": "steward", "port": 8781}) as lookup:
            self.assertEqual(self.run_pass(), 1)
        lookup.assert_called_once_with("steward")
        [(port, token, sent)] = self.calls
        self.assertEqual((port, token, sent), (8781, self.token, letter))
        self.assertFalse(envelope.exists())

    def test_the_steward_descriptor_is_used_only_for_the_steward(self):
        letter = {**LETTER, "dest_room": "ghost"}
        self.spool(letter)
        self.envelope.unlink()
        with mock.patch.object(delivery.service, "lookup") as lookup:
            self.assertEqual(self.run_pass(), 0)
        lookup.assert_not_called()
        self.assertIn("no longer registered", json.loads(letters.spool_root().joinpath("ghost", f"alpha.{letter['delivery_id']}.try").read_text())["last_error"])

    def test_a_refusal_keeps_the_envelope_names_the_reason_and_waits_out_the_backoff(self):
        self.reply = (422, json.dumps({"error": "refused", "detail": "no chair here is named 'oc'"}).encode())
        self.assertEqual(self.run_pass(), 0)
        state = self.tries()
        self.assertEqual((state["attempts"], state["failed"], state["next_at"]), (1, False, 1000.0 + delivery.BACKOFF_S))
        self.assertEqual(state["last_error"], "HTTP 422: no chair here is named 'oc'")
        self.assertTrue(self.envelope.exists())
        self.run_pass()
        self.assertEqual(len(self.calls), 1)                                         # inside the back-off: not tried again
        self.clock = state["next_at"]
        self.reply = OK
        self.assertEqual(self.run_pass(), 1)
        self.assertEqual(len(self.calls), 2)

    def test_the_backoff_doubles_up_to_its_cap(self):
        self.reply = (503, b"{}")
        waits = []
        for _ in range(12):
            self.run_pass()
            waits.append(self.tries()["next_at"] - self.clock)
            self.clock = self.tries()["next_at"]
        self.assertEqual(waits[:3], [2, 4, 8])
        self.assertEqual(waits[-1], delivery.BACKOFF_CAP_S)
        self.assertTrue(all(wait <= delivery.BACKOFF_CAP_S for wait in waits))

    def test_an_answer_that_does_not_confirm_storage_is_not_a_delivery(self):
        for reply in ((200, b'{"delivery_id": "other", "stored": true}'), (200, json.dumps({"delivery_id": LETTER["delivery_id"], "stored": False}).encode()),
                      (200, b"not json"), (200, b"[]"), (204, b"")):
            self.reply = reply
            self.clock += 1000
            self.assertEqual(self.run_pass(), 0, reply)
            self.assertIn("storage was not confirmed", self.tries()["last_error"])
            self.assertTrue(self.envelope.exists())
            self.assertFalse(self.receipt().exists())

    def test_a_room_that_does_not_answer_as_itself_never_gets_the_token(self):
        for row in ({"error": "port 9002 reports room_id 'other', expected 'beta'", "up": False}, {"error": None, "up": False}):
            self.probe_row = row
            self.clock += 1000
            self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.calls, [])
        self.assertIn("not running", self.tries()["last_error"])

    def test_no_issued_delivery_credential_is_named_and_nothing_is_sent(self):
        self.token = None
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.tries()["last_error"], "no delivery credential is issued for room beta")

    def test_a_connection_failure_names_its_class_and_no_token_is_ever_recorded(self):
        self.reply = ConnectionResetError("boom")
        self.run_pass()
        text = self.envelope.with_suffix(".try").read_text(encoding="utf-8")
        self.assertIn("ConnectionResetError", text)
        self.assertNotIn(self.token, text)

    def fail_at(self, offset):
        self.clock = 1000.0 + offset
        self.run_pass()
        return self.tries()

    def test_a_failure_inside_the_window_keeps_the_letter_and_first_at_stays_fixed(self):
        self.reply = (500, b"{}")
        first = self.fail_at(0)
        self.assertEqual((first["first_at"], first["failed"]), (1000.0, False))
        for offset in (400, 1500, delivery.WINDOW_S - 1):                    # just before the window: still queued
            state = self.fail_at(offset)
            self.assertEqual((state["first_at"], state["failed"]), (1000.0, False), offset)
        self.assertGreater(state["attempts"], 3)

    def test_a_room_down_ten_minutes_keeps_the_letter_and_delivers_it_with_its_receipt_when_it_returns(self):
        self.probe_row = {"error": None, "up": False}
        for offset in range(0, 600, 120):
            self.fail_at(offset)
        self.assertFalse(self.tries()["failed"])
        self.probe_row, self.reply, self.clock = UP, OK, self.tries()["next_at"]
        self.assertEqual(self.run_pass(), 1)
        self.assertTrue(self.receipt().exists())
        self.assertFalse(self.envelope.exists() or self.envelope.with_suffix(".try").exists())

    def test_the_first_failure_at_or_after_the_window_is_failed_kept_named_and_not_retried(self):
        self.reply = (500, b"{}")
        self.fail_at(0)
        err = io.StringIO()
        with mock.patch.object(delivery.sys, "stderr", err):
            state = self.fail_at(delivery.WINDOW_S)                          # exactly at the window
        self.assertTrue(state["failed"])
        self.assertIn("FAILED", err.getvalue())
        self.assertIn("over 60 min", err.getvalue())
        sent = len(self.calls)
        self.clock += 10 ** 6
        self.reply = OK
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual((len(self.calls), self.envelope.exists()), (sent, True))

    def test_a_due_attempt_after_the_window_still_delivers_when_the_room_answers(self):
        self.reply = (500, b"{}")
        self.fail_at(0)
        self.reply, self.clock = OK, 1000.0 + delivery.WINDOW_S + 5000       # past the horizon: a success still counts
        self.assertEqual(self.run_pass(), 1)
        self.assertTrue(self.receipt().exists())

    def test_a_retry_record_without_first_at_starts_its_window_now_and_a_failed_one_stays_skipped(self):
        self.envelope.with_suffix(".try").write_text(json.dumps({"attempts": 7, "last_error": "old", "failed": False, "next_at": 0}),
                                                     encoding="utf-8")
        self.reply = (500, b"{}")
        state = self.fail_at(50)
        self.assertEqual((state["first_at"], state["failed"], state["attempts"]), (1050.0, False, 8))
        self.envelope.with_suffix(".try").write_text(json.dumps({"attempts": 8, "last_error": "old", "failed": True, "next_at": 0}),
                                                     encoding="utf-8")
        sent = len(self.calls)
        self.reply, self.clock = OK, self.clock + 10 ** 6
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(len(self.calls), sent)
        self.assertTrue(self.envelope.exists())

    def test_a_receipt_that_cannot_be_written_keeps_the_envelope_for_the_next_pass(self):
        with mock.patch.object(letters, "_write_once", side_effect=PermissionError("no")):
            self.assertEqual(self.run_pass(), 0)
        self.assertTrue(self.envelope.exists())
        self.assertIn("receipt was not written", self.tries()["last_error"])
        self.clock += 1000
        self.assertEqual(self.run_pass(), 1)
        self.assertEqual(len(self.calls), 2)                                          # the room dedups the repeat

    def test_an_unreadable_envelope_an_unregistered_room_and_an_unreadable_registry_are_named_not_raised(self):
        self.envelope.write_text("{", encoding="utf-8")
        self.run_pass()
        self.assertIn("unreadable or incomplete", self.tries()["last_error"])
        self.envelope.write_text(json.dumps(LETTER), encoding="utf-8")
        del self.rows["beta"]
        self.clock += 1000
        self.run_pass()
        self.assertIn("no longer registered", self.tries()["last_error"])
        def unreadable(*a, **k):
            raise registry.RegistryError("gone")
        self.clock += 1000
        with mock.patch.object(registry, "load", unreadable):
            self.run_pass()
        self.assertIn("will not read", self.tries()["last_error"])
        self.assertEqual(self.calls, [])

    def test_a_pass_walks_every_destination_and_skips_retry_records_and_temp_files(self):
        other = self.spool({**LETTER, "dest_room": "alpha", "source_room": "beta"})
        self.envelope.with_suffix(".try").write_text("{}", encoding="utf-8")
        (self.envelope.parent / ".stray.tmp").write_text("x", encoding="utf-8")
        self.assertEqual(self.run_pass(), 2)
        self.assertFalse(other.exists())

    # ---- P55-9: a parked destination is paused, and its lock serializes a delivery with a reset ---------------------------------
    def park(self, **over):
        """beta gets a room home; with no `over` it holds a valid marker, and `over` changes or (value None) drops one of its keys."""
        home = self.root / "home"
        home.mkdir(exist_ok=True)
        self.rows["beta"] = {**ROWS["beta"], "room_home": str(home)}
        doc = {"v": 1, "room": "beta", "parked_at": 900.0, "by": "jake", "receipt": "r" * 32, "proof": "task Disabled; port refuses",
               "mode": "dormant", "seated": [{"chair": "oc", "roles": ["OC"], "generation": 3}]}
        doc = {k: v for k, v in {**doc, **over}.items() if v is not None}
        (home / "parked.json").write_text(json.dumps(doc), encoding="utf-8")

    def down(self, hung=False):
        """beta's port refuses (or, hung, gives no answer in time). The row is the real room_row's, so the marker reaches delivery as it does live."""
        answer = {"side_effect": TimeoutError("timed out")} if hung else {"return_value": None}
        def row(entry):
            with mock.patch.object(switchboard.local_http, "identity", **answer):
                return switchboard.room_row(entry)
        self.probe_row = row

    def test_a_port_with_no_answer_in_time_is_paused_by_a_valid_marker_and_fails_by_name_without_one(self):
        self.down(hung=True)
        self.run_pass()
        self.assertEqual(self.tries()["last_error"], "port 9002 gave no answer within 1 s")
        self.park(extra=1)
        self.clock += 1000
        self.run_pass()
        self.assertIn("gave no answer within 1 s; its park marker is not used: parked.json", self.tries()["last_error"])
        self.park()
        self.clock += 1000
        self.assertEqual(self.run_pass(), 0)
        self.assertFalse(self.envelope.with_suffix(".try").exists())
        self.assertTrue(self.envelope.exists())
        self.assertEqual(self.calls, [])

    def test_a_valid_marker_on_a_room_that_is_cleanly_down_pauses_with_no_retry_record_over_any_span(self):
        self.park()
        self.down()
        for offset in (0, 10, 400, delivery.WINDOW_S + 1, delivery.WINDOW_S * 40):
            self.clock = 1000.0 + offset
            self.assertEqual(self.run_pass(), 0)
        self.assertFalse(self.envelope.with_suffix(".try").exists())
        self.assertTrue(self.envelope.exists())
        self.assertEqual(self.calls, [])

    def test_a_paused_letter_delivers_with_its_receipt_the_pass_after_the_room_answers_whatever_its_marker_says(self):
        self.park()
        self.down()
        self.run_pass()
        self.probe_row = UP                                       # a stale marker beside a live room never holds a letter
        self.assertEqual(self.run_pass(), 1)
        self.assertTrue(self.receipt().exists())
        self.assertFalse(self.envelope.exists() or self.envelope.with_suffix(".try").exists())

    def test_a_port_that_answers_as_another_room_keeps_todays_failure_even_with_a_valid_marker(self):
        self.park()
        self.probe_row = {"error": "port 9002 reports room_id 'other', expected 'beta'", "up": False}
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.tries()["last_error"], "port 9002 reports room_id 'other', expected 'beta'")

    def test_an_invalid_marker_is_named_in_the_failure_and_changes_nothing_else(self):
        self.down()
        for over in ({"extra": 1}, {"room": "gamma"}, {"parked_at": None}, {"v": True}):
            self.park(**over)
            self.clock += 1000
            self.assertEqual(self.run_pass(), 0)
            error = self.tries()["last_error"]
            self.assertIn("room beta is not running; its park marker is not used: parked.json", error, over)
        (self.root / "home" / "parked.json").write_text("{", encoding="utf-8")
        self.clock += 1000
        self.run_pass()
        self.assertIn("will not read", self.tries()["last_error"])
        self.assertEqual(self.calls, [])

    def test_no_marker_keeps_the_failure_text_and_a_room_with_no_home_reads_as_no_marker(self):
        self.down()
        self.run_pass()
        self.assertEqual(self.tries()["last_error"], "room beta is not running")

    def test_an_envelope_that_names_another_room_than_its_folder_fails_by_name_and_sends_nothing(self):
        stray = letters.spool_root() / "gamma" / self.envelope.name
        letters._write_once(stray, LETTER)                         # dest_room beta, sitting in gamma's folder
        self.envelope.unlink()
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.calls, [])
        self.assertIn("names room beta but sits in room gamma's spool folder", json.loads(stray.with_suffix(".try").read_text())["last_error"])

    def test_a_delivery_in_flight_finishes_before_a_reset_and_the_reset_then_removes_what_it_wrote(self):
        self.down()                                                # no marker: this delivery fails and writes a .try
        inside, release = threading.Event(), threading.Event()
        def probe(entry):
            inside.set()
            self.assertTrue(release.wait(5))
            return self.probe(entry)
        passes = threading.Thread(target=lambda: delivery.run_pass(self.store, probe, self.send, lambda: self.clock))
        passes.start()
        self.assertTrue(inside.wait(5))
        done = threading.Event()
        result = []
        resetter = threading.Thread(target=lambda: (result.append(letters.reset_tries("beta", wait=5)), done.set()))
        resetter.start()
        self.assertFalse(done.wait(0.3))                           # the reset waits for the delivery's lock
        self.assertFalse(self.envelope.with_suffix(".try").exists())
        release.set()
        passes.join(5)
        self.assertTrue(done.wait(5))
        resetter.join(5)
        self.assertEqual(result, [{"removed": [self.envelope.with_suffix(".try").name], "failed": []}])
        self.assertFalse(self.envelope.with_suffix(".try").exists())
        self.assertTrue(self.envelope.exists())

    def test_a_waiting_delivery_resumes_after_a_reset_on_fresh_state_and_writes_no_stale_retry(self):
        """A failed .try the reset removes must not survive in a delivery that was already waiting on the lock: it re-reads after the lock
        (so it is not skipped as failed) and, with a valid marker on a cleanly down room, writes nothing."""
        self.park()
        self.down()
        self.envelope.with_suffix(".try").write_text(json.dumps({"attempts": 9, "last_error": "old", "failed": True, "first_at": 1.0,
                                                                 "next_at": 10 ** 9}), encoding="utf-8")
        passes = threading.Thread(target=self.run_pass)
        with mock.patch.object(switchboard.parked, "read", wraps=switchboard.parked.read) as read:
            with letters.dest_lock("beta"):
                passes.start()
                threading.Event().wait(0.3)                        # the delivery is now blocked on the lock
                self.assertEqual(read.call_count, 0)
                self.assertEqual(letters.reset_tries_locked("beta")["removed"], [self.envelope.with_suffix(".try").name])
            passes.join(5)
        self.assertEqual(read.call_count, 1)                       # it ran past the failed-state check a stale snapshot would have stopped at
        self.assertFalse(self.envelope.with_suffix(".try").exists())
        self.assertEqual(self.calls, [])

    def test_a_waiting_delivery_to_a_room_that_is_up_after_the_reset_delivers_on_the_fresh_state(self):
        self.envelope.with_suffix(".try").write_text(json.dumps({"attempts": 9, "last_error": "old", "failed": True, "first_at": 1.0,
                                                                 "next_at": 0}), encoding="utf-8")
        results = []
        passes = threading.Thread(target=lambda: results.append(self.run_pass()))
        with letters.dest_lock("beta"):
            passes.start()
            threading.Event().wait(0.3)
            letters.reset_tries_locked("beta")
        passes.join(5)
        self.assertEqual(results, [1])
        self.assertTrue(self.receipt().exists())

    def test_the_clock_is_read_after_the_lock_not_before_it(self):
        reads = []
        def clock():
            reads.append(letters._DEST["beta"].locked())
            return self.clock
        self.assertEqual(delivery.run_pass(self.store, lambda entry: UP, self.send, clock), 1)
        self.assertEqual(reads, [True])

    def test_a_busy_lock_leaves_the_letter_named_on_stderr_and_writes_no_retry_state_and_sends_nothing(self):
        self.down()
        err = io.StringIO()
        with mock.patch.object(letters, "DEST_WAIT_S", 0.05), mock.patch.object(delivery.sys, "stderr", err), letters.dest_lock("beta"):
            self.assertEqual(self.run_pass(), 0)
        self.assertIn("left for the next pass", err.getvalue())
        self.assertIn("beta", err.getvalue())
        self.assertFalse(self.envelope.with_suffix(".try").exists())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.run_pass(), 0)                       # free again: this is the ordinary down-room failure
        self.assertEqual(self.tries()["attempts"], 1)

    # ---- P55-9 S2: QCA's takes (room:1472004) and REV's failed-record case (room:1473987 C) ---------------------------------------------
    def test_a_pause_removes_that_envelopes_own_retry_record_so_an_old_first_at_never_ages_through_it(self):
        self.park()
        self.down()
        self.envelope.with_suffix(".try").write_text(json.dumps({"attempts": 2, "last_error": "old", "failed": False, "first_at": 1.0,
                                                                 "next_at": 0}), encoding="utf-8")
        self.assertEqual(self.run_pass(), 0)
        self.assertFalse(self.envelope.with_suffix(".try").exists())
        (self.root / "home" / "parked.json").unlink()              # woken but still not answering: today's failure, on a FRESH window
        self.clock = 1000.0 + delivery.WINDOW_S * 3
        self.run_pass()
        state = self.tries()
        self.assertEqual((state["attempts"], state["first_at"], state["failed"]), (1, self.clock, False))

    def test_a_failed_or_future_retry_record_is_left_by_the_pause_and_a_reset_then_gives_the_first_failure_a_fresh_window(self):
        self.park()
        self.down()
        tries = self.envelope.with_suffix(".try")
        tries.write_text(json.dumps({"attempts": 9, "last_error": "old", "failed": True, "first_at": 1.0, "next_at": 10 ** 9}), encoding="utf-8")
        self.assertEqual(self.run_pass(), 0)
        self.assertTrue(tries.exists())                            # the failed state returns before the marker is looked at (what a partial park reset leaves)
        self.assertEqual(self.calls, [])
        self.assertEqual(letters.reset_tries("beta")["failed"], [])   # Wake's reset
        (self.root / "home" / "parked.json").unlink()
        self.clock = 5000.0
        self.run_pass()
        state = self.tries()
        self.assertEqual((state["attempts"], state["first_at"], state["failed"]), (1, 5000.0, False))

    def test_ordinary_unparked_failures_malformed_envelopes_and_folder_mismatches_still_fail_exactly_as_before(self):
        self.down()
        self.run_pass()
        self.assertEqual((self.tries()["attempts"], self.tries()["last_error"]), (1, "room beta is not running"))
        self.envelope.write_text("{", encoding="utf-8")
        self.clock += 1000
        self.run_pass()
        self.assertIn("unreadable or incomplete", self.tries()["last_error"])

    def test_a_busy_room_costs_one_wait_and_one_line_per_pass_not_one_per_letter(self):
        self.spool({**LETTER, "delivery_id": "f" * 32})
        err = io.StringIO()
        with mock.patch.object(letters, "DEST_WAIT_S", 0.05), mock.patch.object(delivery.sys, "stderr", err), letters.dest_lock("beta"):
            self.assertEqual(self.run_pass(), 0)
        self.assertEqual(err.getvalue().count("left for the next pass"), 1)
        self.assertEqual(self.calls, [])
        self.run_pass()
        self.assertEqual(len(self.calls), 2)                       # free again: both are tried (the room's reply echoes one id only)

    def test_a_busy_room_does_not_hold_up_another_rooms_letters_in_the_same_pass(self):
        other = self.spool({**LETTER, "dest_room": "alpha", "source_room": "beta"})
        with mock.patch.object(letters, "DEST_WAIT_S", 0.05), mock.patch.object(delivery.sys, "stderr", io.StringIO()), letters.dest_lock("alpha"):
            self.assertEqual(self.run_pass(), 1)                   # beta's goes, alpha's waits
        self.assertTrue(other.exists())
        self.assertFalse(self.envelope.exists())

    def test_a_spool_folder_that_is_not_a_room_id_is_skipped_by_name_and_the_pass_goes_on(self):
        stray = letters.spool_root() / "Not-A-Room" / self.envelope.name
        letters._write_once(stray, LETTER)
        err = io.StringIO()
        with mock.patch.object(delivery.sys, "stderr", err):
            self.assertEqual(self.run_pass(), 1)                   # beta still delivers
        self.assertIn("'Not-A-Room' is skipped", err.getvalue())
        self.assertTrue(stray.exists())
        self.assertFalse(stray.with_suffix(".try").exists())

    def test_the_thread_runs_passes_until_stopped_and_survives_a_failing_pass(self):
        stop, passes = threading.Event(), []
        def one_pass():
            passes.append(1)
            if len(passes) == 1:
                raise RuntimeError("boom")
            if len(passes) == 3:
                stop.set()
        with mock.patch.object(delivery, "PASS_EVERY_S", 0.01), mock.patch.object(delivery, "run_pass", one_pass), \
                mock.patch.object(delivery.sys, "stderr", io.StringIO()) as err:
            delivery.start(stop).join(5)
        self.assertEqual(len(passes), 3)
        self.assertIn("RuntimeError", err.getvalue())

    def test_main_starts_the_thread_only_when_the_letters_flag_is_on(self):
        for flag, started in (("1", 1), ("", 0)):
            with mock.patch.dict("os.environ", {"SWITCHBOARD_LETTERS": flag}):
                flags = flag_file.load(pathlib.Path("no-such-flags.json"), flag_file.SWITCHBOARD_KEYS)      # the env override alone
            fake = types.SimpleNamespace(serve_forever=lambda: None, server_close=lambda: None, flags=flags, credentials=None,
                                         fleet_rows=lambda: [], push_client=lambda: None)
            with mock.patch.object(switchboard, "Switchboard", lambda: fake), mock.patch.object(switchboard, "issue_credentials"), \
                    mock.patch("room.push_step.bind_accounts"), mock.patch.object(delivery, "start") as start:
                switchboard.main()
            self.assertEqual(start.call_count, started, flag)


class Transport(unittest.TestCase):
    """post() against a real loopback listener: the port proves it holds the delivery token first (R21, schema C), then the path, the
    bearer and the body arrive on that connection; a 4xx comes back as a status."""

    def setUp(self):
        seen = self.seen = []
        holds = self.holds = ["good"]            # the token this listener's room holds as its delivery verifier
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                doc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/letters/prove":
                    proof = attest.mac(holds[0], attest.LETTER_DELIVERY, "switchboard", "beta", srv.srv.server_address[1], doc["nonce"])
                    body = json.dumps({"proof": proof}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                seen.append((self.path, self.headers.get("Authorization"), doc))
                code = 422 if self.headers.get("Authorization") == "Bearer bad" else 200
                body = json.dumps({"detail": "no chair"} if code == 422 else {"stored": True}).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def test_post_sends_the_bearer_and_the_envelope_to_the_deliver_route_and_returns_any_status(self):
        port = self.srv.server_address[1]
        self.assertEqual(delivery.post(port, "good", LETTER)[0], 200)
        self.holds[0] = "bad"
        status, body = delivery.post(port, "bad", LETTER)
        self.assertEqual((status, json.loads(body)["detail"]), (422, "no chair"))
        self.assertEqual(self.seen[0], ("/api/letters/deliver", "Bearer good", LETTER))

    def test_a_port_that_does_not_hold_the_token_gets_no_letter_and_no_bearer(self):
        port = self.srv.server_address[1]
        with self.assertRaises(delivery.NotProven):
            delivery.post(port, "not-the-room's-token", LETTER)
        self.assertEqual(self.seen, [])

    def test_a_closed_port_raises_oserror(self):
        port = self.srv.server_address[1]
        self.srv.shutdown()
        self.srv.server_close()
        with self.assertRaises(OSError):
            delivery.post(port, "good", LETTER)


if __name__ == "__main__":
    unittest.main()
