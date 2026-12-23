"""room/runner_poll.py: one allowlisted system event per nonce, deduped, with a timed no_result."""
import pathlib
import tempfile
import threading
import time
import unittest
from unittest import mock

from room import db, runner, runner_poll
from room.store import Store


class RunnerPoll(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.poll = runner_poll.RunnerPoll(self.log, self.store, "T_arc")

    def submit(self, nonce):
        """The real append path (the log is append-only; no backdating). -> its actual ts, as the epoch runner_poll uses."""
        ev = db.record(self.log, self.store, frm="oc1", to=["room"], kind="system", arc="T_arc",
                      body=f"runner submit service_query {nonce}",
                      meta={"event": "runner_submit", "verb": "service_query", "nonce": nonce})
        return runner_poll._epoch(ev["ts"])

    def result_events(self, kind="runner_result"):
        return self.log.by_kind(kind, arc="T_arc")

    def test_no_submission_means_nothing_to_poll(self):
        self.poll.pass_(now=time.time() + 1000)
        self.assertEqual(self.result_events(), [])
        self.assertEqual(self.result_events("runner_no_result"), [])

    def test_a_result_logs_one_event_with_its_fields(self):
        submitted = self.submit("a" * 32)
        fake = {"nonce": "a" * 32, "verb": "service_query", "ok": True, "ts": 1, "error_code": "none",
               "error_class": "none", "winerror": 0, "services": []}
        self.poll.pass_(now=submitted + 5, reader=lambda nonce: fake if nonce == "a" * 32 else None)
        events = self.result_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["meta"]["result"], fake)

    def test_a_reread_never_double_logs(self):
        submitted = self.submit("b" * 32)
        fake = {"nonce": "b" * 32, "verb": "service_query", "ok": True, "ts": 1, "error_code": "none",
               "error_class": "none", "winerror": 0, "services": []}
        reader = lambda nonce: fake
        self.poll.pass_(now=submitted + 5, reader=reader)
        self.poll.pass_(now=submitted + 15, reader=reader)
        self.assertEqual(len(self.result_events()), 1)

    def test_no_result_logs_once_after_the_window_and_then_stops_polling_it(self):
        submitted = self.submit("c" * 32)
        reader = lambda nonce: None
        self.poll.pass_(now=submitted + runner_poll.NO_RESULT_S - 1, reader=reader)
        self.assertEqual(self.result_events("runner_no_result"), [])
        self.poll.pass_(now=submitted + runner_poll.NO_RESULT_S + 1, reader=reader)
        self.assertEqual(len(self.result_events("runner_no_result")), 1)
        self.poll.pass_(now=submitted + runner_poll.NO_RESULT_S + 100, reader=reader)
        self.assertEqual(len(self.result_events("runner_no_result")), 1)

    def test_a_runner_error_sets_the_poll_error_and_does_not_log_a_result(self):
        submitted = self.submit("d" * 32)
        def boom(nonce):
            raise runner.RunnerError("outbox unreadable")
        self.poll.pass_(now=submitted + 5, reader=boom)
        self.assertEqual(self.result_events(), [])
        self.assertIn("outbox unreadable", self.store.errors.get("runner_poll", {}).get("detail", ""))
        self.assertEqual(self.result_events("runner_no_result"), [])

    def test_a_runner_error_past_the_window_logs_no_result_once_and_keeps_the_error(self):
        submitted = self.submit("e" * 32)
        def boom(nonce):
            raise runner.RunnerError("outbox unreadable")
        self.poll.pass_(now=submitted + runner_poll.NO_RESULT_S + 1, reader=boom)
        self.poll.pass_(now=submitted + runner_poll.NO_RESULT_S + 20, reader=boom)
        self.assertEqual(len(self.result_events("runner_no_result")), 1)
        self.assertEqual(self.result_events(), [])
        self.assertIn("outbox unreadable", self.store.errors.get("runner_poll", {}).get("detail", ""))


    def test_owed_is_a_copy_and_later_reads_fetch_only_new_events(self):
        self.submit("a")
        self.submit("b")
        self.log.append(frm="room", to=["room"], kind="system", arc="T_arc",
                        meta={"event": "runner_result", "nonce": "a"})
        self.log.append(frm="room", to=["room"], kind="system", arc="other",
                        meta={"event": "runner_submit", "nonce": "foreign"})
        owed = self.poll.owed()
        self.assertEqual(owed, ["b"])
        owed.clear()
        real, fetched = self.log.by_kind, []

        def read(kind, **kw):
            rows = real(kind, **kw)
            fetched.append(len(rows))
            return rows

        with mock.patch.object(self.log, "by_kind", side_effect=read):
            self.assertEqual(self.poll.owed(), ["b"])
            self.assertEqual(sum(fetched), 0)
            self.log.append(frm="room", to=["room"], kind="system", arc="T_arc",
                            meta={"event": "runner_no_result", "nonce": "b"})
            self.submit("c")
            self.assertEqual(self.poll.owed(), ["c"])
            self.assertEqual(sum(fetched), 2)
        self.assertEqual(runner_poll.RunnerPoll(self.log, self.store, "T_arc").owed(), ["c"])

    def test_failed_sync_retries_without_advancing_any_kind(self):
        self.submit("a")
        self.assertEqual(self.poll.owed(), ["a"])
        self.submit("b")
        self.log.append(frm="room", to=["room"], kind="system", arc="T_arc",
                        meta={"event": "runner_result", "nonce": "a"})
        real, failed, retried = self.log.by_kind, {}, {}

        def fail(kind, **kw):
            failed[kind] = kw.get("floor_rowid", 0)
            if kind == "runner_no_result":
                raise OSError("fixture read unavailable")
            return real(kind, **kw)

        def retry(kind, **kw):
            retried[kind] = kw.get("floor_rowid", 0)
            return real(kind, **kw)

        with mock.patch.object(self.log, "by_kind", side_effect=fail):
            with self.assertRaisesRegex(OSError, "fixture read unavailable"):
                self.poll.owed()
        with mock.patch.object(self.log, "by_kind", side_effect=retry):
            self.assertEqual(self.poll.owed(), ["b"])
        self.assertEqual(failed, retried)

    def test_a_close_before_a_later_submit_is_still_terminal(self):
        self.log.append(frm="room", to=["room"], kind="system", arc="T_arc",
                        meta={"event": "runner_result", "nonce": "a"})
        self.assertEqual(self.poll.owed(), [])
        self.submit("a")
        self.assertEqual(self.poll.owed(), [])

    def test_owed_waits_for_another_sync_on_the_same_instance(self):
        self.submit("a")
        entered, release, second_done = threading.Event(), threading.Event(), threading.Event()
        real, answers, errors = self.log.by_kind, [], []

        def read(kind, **kw):
            if threading.current_thread().name == "runner-first" and not entered.is_set():
                entered.set()
                if not release.wait(3):
                    raise RuntimeError("fixture release timed out")
            return real(kind, **kw)

        def worker(done=None):
            try:
                answers.append(self.poll.owed())
            except Exception as error:
                errors.append(error)
            finally:
                if done is not None:
                    done.set()

        first = threading.Thread(target=worker, name="runner-first")
        second = threading.Thread(target=worker, args=(second_done,))
        with mock.patch.object(self.log, "by_kind", side_effect=read):
            first.start()
            try:
                self.assertTrue(entered.wait(2))
                second.start()
                self.assertFalse(second_done.wait(0.2))
            finally:
                release.set()
                first.join(3)
                if second.ident is not None:
                    second.join(3)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(answers, [["a"], ["a"]])


if __name__ == "__main__":
    unittest.main()
