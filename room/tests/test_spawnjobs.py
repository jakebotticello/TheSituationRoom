"""Seat spawn and recover as admitted jobs (oc#242, REV room:269940/270087): room/spawnjobs.py. No sleeps: every wait is on an
Event the stub work sets, and a poll for the one terminal event."""
import pathlib
import tempfile
import threading
import time
import unittest

from room import db, spawnjobs
from room.store import Store


def wait_for(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.jobs = spawnjobs.Jobs(self.store, self.log, lambda chair: "ARC")

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def events(self, name):
        return [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == name]

    def finished(self, n=1):
        return wait_for(lambda: len(self.events(spawnjobs.RESULT)) >= n and not self.jobs.report()["running"])


ECHO = {"chair": "c1", "action": "spawn", "pid": 42, "session_id": "s1", "at": "now", "argv": ["secret"], "files": {"x": 1}}


class Admission(Rig):
    def test_start_returns_at_once_while_the_work_is_still_running(self):
        gate = threading.Event()
        jid, running = self.jobs.start("c1", "spawn", lambda: gate.wait(10) and ECHO)
        self.assertFalse(running)
        latest = self.jobs.report()["latest"]["c1"]
        self.assertEqual((latest["id"], latest["state"]), (jid, "running"))
        self.assertEqual(self.events(spawnjobs.RESULT), [])
        gate.set()
        self.assertTrue(self.finished())

    def test_a_success_is_one_result_with_only_the_pages_fields(self):
        jid, _ = self.jobs.start("c1", "spawn", lambda: ECHO)
        self.assertTrue(self.finished())
        (acc,), (res,) = self.events(spawnjobs.ACCEPTED), self.events(spawnjobs.RESULT)
        self.assertEqual((acc["meta"]["id"], acc["meta"]["chair"], acc["meta"]["verb"]), (jid, "c1", "spawn"))
        self.assertEqual((res["meta"]["id"], res["meta"]["ok"]), (jid, True))
        self.assertEqual(res["meta"]["echo"], {"chair": "c1", "action": "spawn", "pid": 42, "session_id": "s1", "at": "now"})
        self.assertTrue(res["body"].startswith("seat-spawn result c1"))
        self.assertEqual((res["kind"], res["from"], res["arc"]), ("system", "room", "ARC"))

    def test_a_refusal_is_a_terminal_result_with_its_status_never_a_lost_job(self):
        def refuse():
            raise spawnjobs.JobFailed(409, "refused", "seat not proven dead", {"chair": "c1", "session_id": "s9"})
        self.jobs.start("c1", "fresh", refuse)
        self.assertTrue(self.finished())
        meta = self.events(spawnjobs.RESULT)[0]["meta"]
        self.assertEqual((meta["ok"], meta["status"], meta["error"], meta["detail"]), (False, 409, "refused", "seat not proven dead"))
        self.assertEqual(meta["echo"], {"chair": "c1", "session_id": "s9"})

    def test_an_unexpected_exception_is_a_500_result(self):
        def boom():
            raise RuntimeError("pipe closed")
        self.jobs.start("c1", "spawn", boom)
        self.assertTrue(self.finished())
        meta = self.events(spawnjobs.RESULT)[0]["meta"]
        self.assertEqual((meta["ok"], meta["status"], meta["error"], meta["detail"]), (False, 500, "RuntimeError", "pipe closed"))


class SingleFlight(Rig):
    def test_a_second_start_for_a_running_chair_returns_the_running_id_and_runs_nothing(self):
        gate, calls = threading.Event(), []

        def slow():
            calls.append(1)
            gate.wait(10)
            return ECHO
        first, _ = self.jobs.start("c1", "spawn", slow)
        second, running = self.jobs.start("c1", "spawn", lambda: calls.append(2) or ECHO)
        self.assertEqual((second, running), (first, True))
        self.assertEqual(len(self.events(spawnjobs.ACCEPTED)), 1)
        gate.set()
        self.assertTrue(self.finished())
        self.assertEqual(calls, [1])

    def test_another_chair_is_independent_and_a_finished_chair_can_start_again(self):
        gate = threading.Event()
        a, _ = self.jobs.start("c1", "spawn", lambda: gate.wait(10) and ECHO)
        b, running = self.jobs.start("c2", "spawn", lambda: ECHO)
        self.assertEqual((running, a != b), (False, True))
        gate.set()
        self.assertTrue(self.finished(2))
        c, running = self.jobs.start("c1", "resume", lambda: ECHO)
        self.assertEqual((running, c not in (a, b)), (False, True))
        self.assertTrue(self.finished(3))


class Report(Rig):
    def test_a_result_a_running_job_and_an_interrupted_one_read_differently(self):
        self.jobs.start("c1", "spawn", lambda: ECHO)
        self.assertTrue(self.finished())
        # A daemon restart mid-spawn: the log holds an accepted event, the new daemon has no job and no result for it.
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc="ARC", body="seat-spawn accepted c2: spawn Sdead",
                  meta={"event": spawnjobs.ACCEPTED, "id": "Sdead", "chair": "c2", "verb": "spawn"})
        gate = threading.Event()
        live, _ = self.jobs.start("c3", "spawn", lambda: gate.wait(10) and ECHO)
        latest = self.jobs.report()["latest"]
        self.assertEqual((latest["c1"]["state"], latest["c1"]["ok"]), ("done", True))
        self.assertEqual(latest["c1"]["echo"]["session_id"], "s1")
        self.assertEqual((latest["c2"]["state"], latest["c2"]["id"]), ("interrupted", "Sdead"))
        self.assertEqual((latest["c3"]["state"], latest["c3"]["id"]), ("running", live))
        self.assertEqual([j["chair"] for j in self.jobs.report()["running"]], ["c3"])
        gate.set()
        self.assertTrue(self.finished(2))

    def test_the_newest_accepted_job_wins_and_an_older_result_does_not_stand_in_for_it(self):
        self.jobs.start("c1", "spawn", lambda: ECHO)
        self.assertTrue(self.finished())
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc="ARC", body="seat-spawn accepted c1: resume Snew",
                  meta={"event": spawnjobs.ACCEPTED, "id": "Snew", "chair": "c1", "verb": "resume"})
        row = self.jobs.report()["latest"]["c1"]
        self.assertEqual((row["id"], row["state"]), ("Snew", "interrupted"))
        self.assertNotIn("ok", row)


if __name__ == "__main__":
    unittest.main()
