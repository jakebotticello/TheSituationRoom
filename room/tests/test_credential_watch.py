"""P21-60 S2: the credential-readiness watcher. Each arm_* builds a settle/finish pair for one finite thread; these tests capture that pair
and drive `run` by hand on a fake clock, so no thread, sleep or network is involved except where a test says so."""
import itertools
import unittest
from unittest import mock

from room import credential_watch as watch

OP = "0123456789abcdef0123456789abcdef"


class Store:
    """fleet_blockers answers from `blockers`, one entry per call (the last repeats); ensure_fleet records its calls."""

    def __init__(self, *blockers, hook=None):
        self.blockers = list(blockers) or [[]]
        self.issued = []
        self.hook = hook                  # runs where a real pass would be waiting for the fleet lock

    def fleet_blockers(self, rows):
        return ["alpha"], (self.blockers.pop(0) if len(self.blockers) > 1 else self.blockers[0])

    def ensure_fleet(self, rows, proceed=None):
        if self.hook:
            self.hook()
        if proceed is not None and not proceed():
            return None
        self.issued.append(rows() if callable(rows) else rows)
        return ["credentials alpha: outbound issued, delivery issued"]


class Clock:
    """A monotonic clock that `sleep` advances, so a window ends after exactly window/tick polls."""

    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Driver(unittest.TestCase):
    def capture(self, arm, *args):
        """Run `arm` with the thread stubbed out -> (key, label, settle, finish, window_s, tick_s)."""
        seen = []
        with mock.patch.object(watch, "_arm", lambda *a: seen.append(a)):
            arm(*args)
        return seen[0][:6]

    def drive(self, armed, current=lambda: True):
        _, _, settle, finish, window, tick = armed
        said, clock = [], Clock()
        watch.run(settle, finish, said.append, window_s=window, tick_s=tick, current=current, sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(len(said), 1, said)               # exactly one terminal line, always
        return said[0], clock.now


class Start(Driver):
    def test_ready_when_the_room_answers_as_itself_and_the_fleet_gate_is_clear_then_one_issue(self):
        store = Store([])
        armed = self.capture(watch.arm_start, "alpha", 8791, store, lambda: ["rows"])
        answers = iter([None, None, {"room_id": "alpha", "boot_id": "b1"}])
        with mock.patch.object(watch.local_http, "identity", lambda port, timeout: next(answers)):
            said, elapsed = self.drive(armed)
        self.assertEqual(said, "alpha: outbound issued, delivery issued")
        self.assertEqual((store.issued, elapsed), ([["rows"]], 2))

    def test_a_port_that_answers_as_another_room_never_counts(self):
        store = Store([])
        armed = self.capture(watch.arm_start, "alpha", 8791, store, lambda: [])
        with mock.patch.object(watch.local_http, "identity", lambda port, timeout: {"room_id": "other"}):
            said, elapsed = self.drive(armed)
        self.assertEqual(said, "timeout 90 s; last: the room has not answered yet")
        self.assertEqual((store.issued, elapsed), ([], 90))

    def test_a_probe_that_raises_is_not_yet_and_the_window_ends_it(self):
        store = Store([])
        armed = self.capture(watch.arm_start, "alpha", 8791, store, lambda: [])
        with mock.patch.object(watch.local_http, "identity", side_effect=OSError("hang")):
            said, _ = self.drive(armed)
        self.assertEqual(said, "timeout 90 s; last: the room has not answered yet")
        self.assertEqual(store.issued, [])

    def test_a_room_up_while_a_peer_is_still_unfenced_waits_and_the_timeout_names_the_peer(self):
        store = Store(["kestrel does not report the secret fence"])
        armed = self.capture(watch.arm_start, "alpha", 8791, store, lambda: [])
        with mock.patch.object(watch.local_http, "identity", lambda port, timeout: {"room_id": "alpha"}):
            said, _ = self.drive(armed)
        self.assertEqual(said, "timeout 90 s; last: kestrel does not report the secret fence")
        self.assertEqual(store.issued, [])

    def test_a_peer_that_gets_fenced_inside_the_window_is_issued_once(self):
        store = Store(["kestrel does not report the secret fence"] * 1, [])
        armed = self.capture(watch.arm_start, "alpha", 8791, store, lambda: [])
        with mock.patch.object(watch.local_http, "identity", lambda port, timeout: {"room_id": "alpha"}):
            said, elapsed = self.drive(armed)
        self.assertEqual(said, "alpha: outbound issued, delivery issued")
        self.assertEqual((len(store.issued), elapsed), (1, 1))


class Restart(Driver):
    def receipt(self, **fields):
        return {"op_id": OP, "room_id": "alpha", **fields}

    def go(self, receipts, identities, store=None, before="old"):
        store = store or Store([])
        armed = self.capture(watch.arm_restart, "alpha", 8791, OP, before, store, lambda: ["rows"])
        with mock.patch.object(watch.room_tasks, "read_receipt", side_effect=receipts), \
                mock.patch.object(watch.local_http, "identity", side_effect=identities):
            said, elapsed = self.drive(armed)
        return said, elapsed, store

    def test_the_old_boot_answering_after_the_202_never_counts_then_the_new_boot_issues_once(self):
        running = self.receipt(state="running")
        done = self.receipt(state="ok", boot_id="new", old_boot_id="old")
        old, new = {"room_id": "alpha", "boot_id": "old"}, {"room_id": "alpha", "boot_id": "new"}
        said, elapsed, store = self.go([running, running, done, done, done], [old, new])
        # polls 1-2: receipt still running (no identity read); poll 3: receipt ok but the old daemon still answers; poll 4: the new boot
        self.assertEqual(said, "alpha: outbound issued, delivery issued")
        self.assertEqual((len(store.issued), elapsed), (1, 3))

    def test_an_ok_receipt_whose_boot_is_the_old_boot_is_not_a_new_boot(self):
        same = self.receipt(state="ok", boot_id="old", old_boot_id="old")
        said, _, store = self.go([same] * 200, [{"room_id": "alpha", "boot_id": "old"}] * 200)
        self.assertTrue(said.startswith("timeout 90 s; last: restart 01234567 is ok"), said)
        self.assertEqual(store.issued, [])

    def test_a_boot_the_room_was_already_on_before_the_restart_is_not_new(self):
        done = self.receipt(state="ok", boot_id="b1", old_boot_id=None)
        said, _, store = self.go([done] * 200, [{"room_id": "alpha", "boot_id": "b1"}] * 200, before="b1")
        self.assertTrue(said.startswith("timeout 90 s"), said)
        self.assertEqual(store.issued, [])

    def test_a_receipt_ok_with_a_live_boot_that_is_not_the_receipts_waits_and_times_out(self):
        done = self.receipt(state="ok", boot_id="new", old_boot_id="old")
        said, _, store = self.go([done] * 200, [{"room_id": "alpha", "boot_id": "other"}] * 200)
        self.assertEqual(said, "timeout 90 s; last: the new boot has not answered yet")
        self.assertEqual(store.issued, [])

    def test_a_failed_restart_ends_at_once_naming_the_phase_and_issues_nothing(self):
        said, elapsed, store = self.go([self.receipt(state="failed", phase="stopped")], [])
        self.assertEqual(said, "restart 01234567 failed (phase stopped); nothing issued")
        self.assertEqual((store.issued, elapsed), ([], 0))

    def test_another_operations_receipt_ends_it_as_superseded_and_issues_nothing(self):
        said, elapsed, store = self.go([dict(self.receipt(state="ok", boot_id="n"), op_id="f" * 32)], [])
        self.assertIn("superseded: the restart receipt is another operation's", said)
        self.assertEqual((store.issued, elapsed), ([], 0))

    def test_no_receipt_yet_is_a_wait_not_an_error(self):
        said, _, store = self.go([None] * 200, [])
        self.assertEqual(said, "timeout 90 s; last: no restart receipt yet")
        self.assertEqual(store.issued, [])


class Boot(Driver):
    def test_blocked_then_ready_issues_exactly_once_and_stops(self):
        store = Store(["tsar does not report the secret fence"], ["kestrel is not up"], [])
        armed = self.capture(watch.arm_boot, store, lambda: ["rows"])
        self.assertEqual((armed[0], armed[4], armed[5]), ("*", 600, 5))
        said, elapsed = self.drive(armed)
        self.assertEqual(said, "alpha: outbound issued, delivery issued")
        self.assertEqual((len(store.issued), elapsed), (1, 10))

    def test_a_peer_that_stays_unfenced_expires_with_no_write_and_names_the_latest_blocker(self):
        store = Store(["kestrel does not report the secret fence"])
        armed = self.capture(watch.arm_boot, store, lambda: [])
        said, elapsed = self.drive(armed)
        self.assertEqual(said, "timeout 600 s; last: kestrel does not report the secret fence")
        self.assertEqual((store.issued, elapsed), ([], 600))

    def test_every_attempt_runs_the_full_fresh_fleet_gate(self):
        probes = []
        store = Store(["x"], ["x"], [])
        armed = self.capture(watch.arm_boot, store, lambda: probes.append(1) or [])
        self.drive(armed)
        self.assertEqual(len(probes), 4)           # three gate checks and the ensure_fleet probe, each a fresh read of the rooms


class Terminal(Driver):
    def test_a_superseded_arm_never_settles_issues_or_reports_success(self):
        calls = []
        said, clock = [], Clock()
        watch.run(lambda: calls.append("settle") or ("ready", ""), lambda proceed: calls.append("finish") or "issued", said.append,
                  window_s=90, tick_s=1, current=lambda: False, sleep=clock.sleep, clock=clock.clock)
        self.assertEqual((calls, said), ([], ["superseded by a newer arm; this one issued nothing"]))

    def test_superseded_between_ready_and_the_issue_does_not_issue(self):
        calls, said, clock = [], [], Clock()
        flips = itertools.chain([True], itertools.repeat(False))
        watch.run(lambda: ("ready", ""), lambda proceed: calls.append("finish") or ("issued" if proceed() else None), said.append,
                  window_s=90, tick_s=1, current=lambda: next(flips), sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(said, ["superseded by a newer arm; this one issued nothing"])

    def test_supersession_while_the_pass_waits_for_the_fleet_lock_issues_nothing(self):
        alive = {"now": True}
        store = Store([], hook=lambda: alive.update(now=False))
        said, clock = [], Clock()
        watch.run(lambda: ("ready", ""), lambda proceed: watch._lines(store, lambda: [], proceed), said.append,
                  window_s=90, tick_s=1, current=lambda: alive["now"], sleep=clock.sleep, clock=clock.clock)
        self.assertEqual((said, store.issued), (["superseded by a newer arm; this one issued nothing"], []))

    def test_a_ready_that_arrives_after_the_window_ended_does_not_issue(self):
        store, said, clock = Store([]), [], Clock()

        def settle():
            clock.now = 91                       # the probe itself ran past the 90 s window
            return "ready", ""
        watch.run(settle, lambda proceed: watch._lines(store, lambda: [], proceed), said.append,
                  window_s=90, tick_s=1, current=lambda: True, sleep=clock.sleep, clock=clock.clock)
        self.assertEqual((said, store.issued), (["timeout 90 s; the window ended before it issued"], []))

    def test_an_issue_that_raises_is_one_error_line_with_the_class_only(self):
        def finish(proceed):
            raise OSError("C:/secret/path")
        said, clock = [], Clock()
        watch.run(lambda: ("ready", ""), finish, said.append, window_s=90, tick_s=1, current=lambda: True,
                  sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(said, ["error: issuance failed (OSError)"])

    def test_a_settle_that_raises_waits_and_the_window_names_the_class(self):
        def settle():
            raise RuntimeError("C:/secret/path")
        said, clock = [], Clock()
        watch.run(settle, lambda proceed: "issued", said.append, window_s=3, tick_s=1, current=lambda: True,
                  sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(said, ["timeout 3 s; last: probe failed (RuntimeError)"])

    def test_a_stop_verdict_says_its_reason_and_ends(self):
        said, clock = [], Clock()
        watch.run(lambda: ("stop", "why"), lambda proceed: "issued", said.append, window_s=90, tick_s=1, current=lambda: True,
                  sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(said, ["why"])


class Arming(unittest.TestCase):
    def tearDown(self):
        watch._GENERATION.clear()

    def test_the_thread_says_one_line_with_its_label_and_ends(self):
        said = []
        thread = watch._arm("alpha", "start alpha", lambda: ("ready", ""), lambda proceed: "alpha: issued", 90, 1, said.append)
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(thread.daemon)
        self.assertEqual(said, ["credentials after start alpha: alpha: issued"])

    def test_a_newer_arm_for_the_same_key_supersedes_the_older_and_a_different_key_does_not(self):
        currents = {}

        class Held:
            def __init__(self, target, args, kwargs, name, daemon):
                currents[name] = currents.get(name, []) + [kwargs["current"]]

            def start(self):
                pass
        with mock.patch.object(watch.threading, "Thread", Held):
            for key in ("alpha", "alpha", "beta", watch.BOOT_KEY):
                watch._arm(key, "x", None, None, 90, 1, None)
        first, second = currents["credential-watch-alpha"]
        self.assertEqual((first(), second()), (False, True))
        self.assertTrue(currents["credential-watch-beta"][0]())
        self.assertTrue(currents["credential-watch-*"][0]())


if __name__ == "__main__":
    unittest.main()
