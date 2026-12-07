"""G28 S2: room.steward_emit, the one off-thread attempt that tells the Steward, with every effect injected.

    python -m unittest room.tests.test_steward_emit
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, steward, steward_emit, steward_link as link
from room.store import Store

FIELDS = {"quiet_min": 30, "unclaimed_items": 1, "claimed_items": 0}


class Emit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        armed = mock.patch.object(steward_emit, "_armed", True)
        armed.start()
        self.addCleanup(armed.stop)
        room = mock.patch.object(steward, "is_steward_room", return_value=False)
        room.start()
        self.addCleanup(room.stop)
        self.jobs = []

    def fire(self, kind="silence", fields=FIELDS):
        steward_emit.emit(self.log, self.store, "T_arc", kind, fields, now=1760000000, spawn=self.jobs.append)

    def rows(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "steward_emit"]

    def test_unarmed_and_the_steward_room_send_nothing_and_start_nothing(self):
        with mock.patch.object(steward_emit, "_armed", False), mock.patch.object(link, "send_event") as send:
            self.fire()
        self.assertEqual(self.jobs, [])
        with mock.patch.object(steward, "is_steward_room", return_value=True), mock.patch.object(link, "send_event") as send:
            self.fire()
        self.assertEqual(self.jobs, [])
        send.assert_not_called()

    def test_the_send_is_deferred_to_the_spawned_work_and_its_outcome_is_one_row(self):
        sent = link.SendResult("accepted", "e" * 32, "stored", "ab12")
        with mock.patch.object(link, "send_event", return_value=sent) as send:
            self.fire()
            send.assert_not_called()                                   # nothing ran on the caller's thread
            self.assertEqual(len(self.jobs), 1)
            self.jobs[0]()
        send.assert_called_once_with("silence", FIELDS, now=1760000000)
        (row,) = self.rows()
        self.assertEqual((row["kind"], row["to"], row["arc"]), ("system", ["room"], "T_arc"))
        self.assertEqual(row["meta"], {"event": "steward_emit", "kind": "silence", "state": "accepted", "event_id": "e" * 32,
                                       "detail": "stored", "link": "ab12"})

    def test_every_non_accepted_outcome_is_recorded_by_name_and_never_retried(self):
        for state in ("unknown", "refused", "not-linked"):
            with self.subTest(state=state), mock.patch.object(link, "send_event", return_value=link.SendResult(state, "e" * 32, "why", None)) as send:
                self.fire()
                self.jobs.pop()()
                send.assert_called_once()
        self.assertEqual([r["meta"]["state"] for r in self.rows()], ["unknown", "refused", "not-linked"])

    def test_a_bad_field_or_a_crash_is_recorded_and_never_raised(self):
        for error, state in ((ValueError("silence.quiet_min is not valid"), "invalid"), (OSError("secret path"), "unknown")):
            with self.subTest(state=state), mock.patch.object(link, "send_event", side_effect=error):
                self.fire()
                self.jobs.pop()()
        rows = self.rows()
        self.assertEqual([r["meta"]["state"] for r in rows], ["invalid", "unknown"])
        self.assertEqual(rows[0]["meta"]["detail"], "silence.quiet_min is not valid")
        self.assertNotIn("secret path", rows[1]["meta"]["detail"])        # only the exception's type is kept

    def test_a_log_that_will_not_take_the_row_does_not_raise(self):
        with mock.patch.object(link, "send_event", return_value=link.SendResult("accepted", "e" * 32, "stored", None)), \
                mock.patch.object(db, "record", side_effect=RuntimeError("full")):
            self.fire()
            self.jobs.pop()()

    def test_runtime_arms_the_emitter_before_the_timers(self):
        text = (pathlib.Path(__file__).resolve().parents[1] / "runtime.py").read_text(encoding="utf-8")
        self.assertIn("steward_emit.arm()", text)

    def test_fixed_episode_retries_one_envelope_and_accepted_log_survives_a_memory_reset(self):
        ident, now = "c" * 32, [100.0]

        def fire():
            steward_emit.emit(self.log, self.store, "T_arc", "silence", FIELDS, now=1760000000,
                              event_id=ident, spawn=self.jobs.append)

        with mock.patch.object(steward_emit.time, "monotonic", lambda: now[0]), mock.patch.object(link, "send_event") as send:
            send.return_value = link.SendResult("unknown", ident, "no answer", None)
            fire()
            fire()                                             # the worker is still in flight
            self.assertEqual(len(self.jobs), 1)
            self.jobs.pop()()
            first = send.call_args
            fire()                                             # throttled; it does not mean closed
            self.assertEqual(self.jobs, [])
            now[0] += steward_emit.RETRY_S + 1
            send.return_value = link.SendResult("accepted", ident, "stored", None)
            fire()
            self.jobs.pop()()
            self.assertEqual(send.call_args, first)
            self.assertTrue(steward_emit.accepted(self.store, ident))
            steward_emit._retry_at.clear()
            restored = Store()
            for ev in self.log.since(0):
                restored.upsert_event(ev)
            steward_emit.emit(self.log, restored, "T_arc", "silence", FIELDS, now=1760000000,
                              event_id=ident, spawn=self.jobs.append)
            self.assertEqual(self.jobs, [])
            self.assertEqual(send.call_count, 2)

    def test_fixed_episode_mismatched_echo_does_not_record_acceptance(self):
        with mock.patch.object(link, "send_event", return_value=link.SendResult("accepted", "e" * 32, "wrong echo", None)):
            steward_emit.emit(self.log, self.store, "T_arc", "silence", FIELDS, event_id="d" * 32,
                              now=1760000000, spawn=self.jobs.append)
            self.jobs.pop()()
        self.assertFalse(steward_emit.accepted(self.store, "d" * 32))


if __name__ == "__main__":
    unittest.main()
