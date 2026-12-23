"""P36-26 2b: the Steward's model-free pull of each paired room's push read (room/steward_pushpull.py). A real store and log over a temp root, an injected
clock, lease and link call; no network, no model, no Steward OC session anywhere in the path.

    python -m unittest room.tests.test_steward_pushpull
"""
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from room import db, registry, steward_link, steward_pushpull as pp, steward_topbar as tb
from room.store import Store

ARC = "S_arc"
KEYS = {"event", "room", "kind", "receipt_id", "outcome", "timing"}


def pushrow(n=1):
    return {"id": f"room:{n}", "ts": "2026-11-24T22:00:00Z", "event": "push_broker", "status": "accepted"}


def control(age=4.0):
    return {"state": "observed", "reason": None, "age_s": age, "asks": {},
            "data": {"broker_now": 1000.0, "grant": None, "pending_omitted": 0,
                     "pending": [{"request_id": "a" * 32, "destination": "o/r", "commit_oid": "a" * 40, "expires_utc": 2000.0}]}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.t, self.seen, self.stop = [0.0], [0.0], False            # the clock, the page lease's stamp, the stop flag
        self.rooms, self.pairs, self.replies, self.cost, self.calls = ["alpha", "beta"], {"alpha", "beta"}, {}, {}, []
        self.pull = pp.PushPull(self.log, self.store, ARC, lambda: self.seen[0], lambda: self.stop, clock=lambda: self.t[0],
                                wall=lambda: 5000 + self.t[0], rooms=lambda: list(self.rooms), paired=lambda r: r in self.pairs, call=self.call)

    def answer(self, receipt, **data):
        return {"receipt": {"id": receipt, "logged": True}, "data": {"arc": "x", "rows": [pushrow()], "more": 0, "problems": [], "control": control(), **data}}

    def call(self, room, endpoint, body=None, receipt_id=None, stamps=None):
        self.calls.append((room, endpoint, body, receipt_id))
        self.t[0] += self.cost.get(room, 0.0)
        reply = self.replies.get(room)
        if isinstance(reply, BaseException):
            raise reply
        return reply(receipt_id) if callable(reply) else (200, self.answer(receipt_id), receipt_id)

    def run_pass(self, advance=0.0):
        self.t[0] += advance
        self.seen[0] = self.t[0]                                      # a page just read the log
        self.pull.pass_()

    def events(self, name):
        return [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == name]

    def samples(self, room=None):
        return [e for e in self.events(tb.EVENT) if room in (None, e["meta"]["room"])]

    def controls(self):
        return {c["room"]: c for c in tb.pushlog_view(self.store)["control"]}


class Lease(Base):
    def test_no_page_read_or_an_expired_lease_pulls_nothing_and_a_fresh_one_pulls_every_paired_room(self):
        self.seen[0] = None
        self.pull.pass_()
        self.seen[0], self.t[0] = 0.0, pp.LEASE_S + 1
        self.pull.pass_()
        self.assertEqual(self.calls, [])
        self.seen[0] = self.t[0] - pp.LEASE_S + 1
        self.pull.pass_()
        self.assertEqual([c[0] for c in self.calls], ["alpha", "beta"])

    def test_the_lease_is_checked_before_every_room_not_only_at_the_start(self):
        self.replies["alpha"] = lambda receipt: (self.seen.__setitem__(0, -1000.0), (200, self.answer(receipt), receipt))[1]
        self.run_pass()
        self.assertEqual([c[0] for c in self.calls], ["alpha"])

    def test_stop_is_checked_before_every_room(self):
        self.replies["alpha"] = lambda receipt: (setattr(self, "stop", True), (200, self.answer(receipt), receipt))[1]
        self.run_pass()
        self.assertEqual([c[0] for c in self.calls], ["alpha"])


class Pull(Base):
    def test_a_verified_read_is_one_sample_with_its_control_and_read_time_and_one_summary_and_needs_no_oc_session(self):
        self.cost["alpha"] = 0.4
        self.run_pass()
        (room, endpoint, body, receipt) = self.calls[0]
        self.assertEqual((endpoint, body, len(receipt)), ("read", {"kind": "push", "params": {"limit": tb.PUSH_ROWS_MAX}}, 32))
        got = self.controls()
        self.assertEqual((got["alpha"]["read_s"], got["alpha"]["sampled_at"], got["alpha"]["state"]), (0.4, 5000, "observed"))
        self.assertEqual(len(self.samples("alpha")), 1)
        self.assertEqual(len(self.samples("beta")), 1)
        (rec, _) = self.events("steward_call")
        self.assertEqual((set(rec["meta"]), rec["meta"]["kind"], rec["meta"]["outcome"], rec["meta"]["room"]), (KEYS - {"timing"}, "read:push", "served", "alpha"))

    def test_every_verified_read_persists_a_sample_so_the_last_persisted_age_survives_a_restart(self):
        self.run_pass()
        self.run_pass(advance=pp.CADENCE_S)
        self.assertEqual([len(self.samples(r)) for r in ("alpha", "beta")], [2, 2])
        self.assertEqual(self.controls()["alpha"]["sampled_at"], 5000 + pp.CADENCE_S)
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(tb.pushlog_view(fresh)["control"], tb.pushlog_view(self.store)["control"])        # nothing in memory owns the age

    def test_an_unpaired_room_and_a_link_state_that_will_not_read_are_skipped_with_no_record(self):
        def paired(room):
            if room == "alpha":
                raise OSError("registry")
            return False
        self.pull.paired = paired
        self.run_pass()
        self.assertEqual((self.calls, self.events("steward_call"), self.events("steward_pushpull")), ([], [], []))

    def test_the_default_room_list_is_empty_on_a_machine_with_no_registry_file_and_raises_on_a_corrupt_one(self):
        """P56-11: a fresh machine has no rooms.json, which is no rooms to pull; a file that is there and will not read still raises."""
        default = pp.PushPull(self.log, self.store, ARC, lambda: 0.0, lambda: False)
        with tempfile.TemporaryDirectory() as tmp:
            absent, bad = pathlib.Path(tmp) / "none" / "rooms.json", pathlib.Path(tmp) / "rooms.json"
            bad.write_text("{not json", encoding="utf-8")
            with mock.patch.object(registry, "PATH", absent):
                self.assertEqual(default.rooms(), [])
            with mock.patch.object(registry, "PATH", bad), self.assertRaises(registry.RegistryError):
                default.rooms()


class Failure(Base):
    def next_pass(self):
        """The poller's next tick: starts CADENCE_S after the previous pass STARTED, whatever its calls cost."""
        self.run_pass(advance=pp.CADENCE_S - sum(self.cost.values()))

    def test_a_down_room_keeps_its_last_sample_is_read_again_on_the_next_scheduled_pass_and_logs_one_outage_per_episode(self):
        self.rooms = ["alpha", "beta", "gamma"]
        self.pairs = set(self.rooms)
        self.cost = {"alpha": 0.5, "beta": 0.5, "gamma": 2.0}        # the failing room is LAST and its failed call takes time
        self.run_pass()
        before = self.controls()["gamma"]["sampled_at"]
        self.replies["gamma"] = steward_link.StewardLinkError("unreachable", "room gamma is not running")
        self.next_pass()
        self.next_pass()                                              # no retry state: the next scheduled pass reads gamma again, 1 s into its pass
        self.assertEqual([c[0] for c in self.calls].count("gamma"), 3)
        (down,) = self.events("steward_pushpull")                     # fails again, no second outage event
        self.assertEqual((down["meta"]["room"], down["meta"]["state"], down["meta"]["reason"]), ("gamma", "down", "failed: unreachable"))
        outcomes = [e["meta"]["outcome"] for e in self.events("steward_call") if e["meta"]["room"] == "gamma"]
        self.assertEqual(outcomes, ["served", "failed: unreachable", "failed: unreachable"])          # every attempt has its summary
        self.assertEqual(self.controls()["gamma"]["sampled_at"], before)                              # never renewed by a failure
        del self.replies["gamma"]
        self.next_pass()
        self.assertEqual([e["meta"]["state"] for e in self.events("steward_pushpull")], ["down", "recovered"])
        self.assertGreater(self.controls()["gamma"]["sampled_at"], before)

    def test_an_ingest_that_raises_is_that_rooms_failed_episode_keeps_its_old_sample_and_the_later_rooms_still_read(self):
        self.rooms = ["alpha", "beta", "gamma"]
        self.pairs = set(self.rooms)
        self.run_pass()
        before = self.controls()["alpha"]["sampled_at"]
        real = tb.ingest_push

        def ingest(log, store, arc, room, *args, **kw):
            if room == "alpha":
                raise ValueError("append")
            return real(log, store, arc, room, *args, **kw)
        with mock.patch.object(tb, "ingest_push", ingest):
            self.run_pass(advance=pp.CADENCE_S)
        self.assertEqual([len(self.samples(r)) for r in ("alpha", "beta", "gamma")], [1, 2, 2])
        self.assertEqual(self.controls()["alpha"]["sampled_at"], before)
        self.assertEqual([c[0] for c in self.calls][-3:], ["alpha", "beta", "gamma"])
        self.assertEqual([e["meta"]["outcome"] for e in self.events("steward_call") if e["meta"]["room"] == "alpha"], ["served", "failed: ValueError"])
        (down,) = self.events("steward_pushpull")
        self.assertEqual((down["meta"]["room"], down["meta"]["state"], down["meta"]["reason"]), ("alpha", "down", "failed: ValueError"))

    def test_no_failure_of_any_kind_renews_a_sample_and_each_is_named_in_its_summary(self):
        cases = {"answered 503": lambda r: (503, {"detail": "no"}, r),
                 "unverified reply": lambda r: (200, {"receipt": {"id": "b" * 32, "logged": True}, "data": {}}, r),
                 "failed: RuntimeError": RuntimeError("boom"),
                 "failed: timeout": steward_link.StewardLinkError("timeout", "no answer")}
        for outcome, reply in cases.items():
            with self.subTest(outcome=outcome):
                self.setUp()
                self.run_pass()
                before = self.controls()["alpha"]["sampled_at"]
                self.replies["alpha"] = reply
                self.run_pass(advance=pp.CADENCE_S)
                self.assertEqual(self.controls()["alpha"]["sampled_at"], before)
                self.assertEqual([e["meta"]["outcome"] for e in self.events("steward_call") if e["meta"]["room"] == "alpha"][-1], outcome)
                self.assertEqual(len(self.samples("beta")), 2)                                      # the other room's pass went on

    def test_a_reply_without_the_logged_bool_or_the_data_is_not_a_verified_read(self):
        for broken in ({"receipt": {"id": "X"}, "data": {}}, {"receipt": {"id": "X", "logged": True}}):
            with self.subTest(broken=broken):
                self.setUp()
                self.replies["alpha"] = lambda r, b=broken: (200, {**b, "receipt": {**b["receipt"], "id": r}}, r)
                self.run_pass()
                self.assertEqual(self.samples("alpha"), [])


class Budget(Base):
    def test_the_budget_is_a_between_call_cutoff_and_the_next_pass_resumes_where_this_one_stopped(self):
        self.rooms = ["alpha", "beta", "gamma"]
        self.pairs = set(self.rooms)
        self.cost = {r: 25.0 for r in self.rooms}
        self.run_pass()
        self.assertEqual([c[0] for c in self.calls], ["alpha", "beta"])          # gamma is not started: 50 s in, past the 40 s budget
        self.calls.clear()
        self.run_pass(advance=pp.CADENCE_S)
        self.assertEqual([c[0] for c in self.calls][0], "gamma")                  # resumed, so the slow rooms cannot starve it


class Start(unittest.TestCase):
    def test_start_runs_the_pass_on_its_own_poller_thread_with_the_stop_event_and_a_page_lease_that_starts_empty(self):
        seen, done, stop = {}, threading.Event(), threading.Event()

        def poller(name, interval, fn, store, stop_event, done_cb=None):
            seen.update(name=name, interval=interval, fn=fn, store=store, stop=stop_event, thread=threading.current_thread())
            done.set()
        store = Store()
        pull = pp.start(None, store, ARC, lambda: None, stop, poller)
        self.assertTrue(done.wait(5))
        self.assertEqual((seen["name"], seen["interval"], seen["store"], seen["stop"]), ("steward_pushpull", pp.CADENCE_S, store, stop))
        self.assertEqual((seen["fn"], seen["thread"].daemon, pull.stopped()), (pull.pass_, True, False))
        stop.set()
        self.assertTrue(pull.stopped())


if __name__ == "__main__":
    unittest.main()
