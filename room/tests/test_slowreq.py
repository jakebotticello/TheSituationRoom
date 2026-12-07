"""room/slowreq.py: the slow-request diagnostic, and its wiring on /mcp and /api/approve only."""
import contextlib
import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import db, server, slowreq
from room.store import Store


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def frames_of(ident):
    """A fake sys._current_frames: this very thread's frame, whatever ident asks."""
    return lambda: {ident: sys._getframe()}


class Rig(unittest.TestCase):
    def watch(self, **kw):
        self.clock, self.out = Clock(), []
        w = slowreq.SlowWatch(clock=self.clock, write=self.out.append, frames=frames_of(threading.get_ident()), **kw)
        self.addCleanup(w.close)
        return w


class Blocks(Rig):
    def test_a_request_under_the_limit_writes_nothing_and_one_over_it_writes_one_block_once(self):
        w = self.watch()
        with w.track("/mcp"):
            self.clock.t = 29.0
            w.tick()
            self.assertEqual(self.out, [])
            self.clock.t = 31.0
            w.tick()
            w.tick()
        self.assertEqual(len(self.out), 1)
        head = self.out[0].splitlines()[0]
        self.assertIn("slow diagnostic: route=/mcp age=31s", head)
        self.assertIn("stage=none", head)

    def test_the_block_holds_only_route_age_thread_stage_and_basename_function_line_frames(self):
        w = self.watch()
        secret = "do-not-print-this-local"
        with w.track("/api/approve"):
            self.clock.t = 40.0
            w.tick()
        del secret
        lines = self.out[0].splitlines()
        self.assertLessEqual(len(lines), 1 + slowreq.MAX_FRAMES)
        self.assertNotIn("do-not-print-this-local", self.out[0])
        for line in lines[1:]:
            self.assertRegex(line, r"^  at [^/\\ ]+:[A-Za-z_<>0-9]+:\d+$")

    def test_end_leaves_nothing_to_report_and_an_exception_still_removes_the_entry(self):
        w = self.watch()
        with self.assertRaises(ValueError), w.track("/mcp"):
            raise ValueError("a handler failed")
        self.assertEqual(w._live, {})
        self.clock.t = 99.0
        w.tick()
        self.assertEqual(self.out, [])

    def test_a_stage_hold_is_marked_expected_and_gets_one_later_block_only_past_the_hold_limit(self):
        w = self.watch(hold_s=240.0)
        with w.track("/api/approve"):
            slowreq.stage("hold")
            self.clock.t = 31.0
            w.tick()
            self.clock.t = 200.0
            w.tick()
            self.clock.t = 241.0
            w.tick()
            w.tick()
        self.assertEqual(len(self.out), 2)
        self.assertIn("hold (expected: waiting on an approval answer)", self.out[0])
        self.assertNotIn("outlasted", self.out[0])
        self.assertIn("outlasted its hold limit 240 s", self.out[1])

    def test_a_hold_limit_carried_by_the_stage_beats_the_module_default(self):
        w = self.watch(hold_s=240.0)
        with w.track("/api/approve"):
            slowreq.stage("hold", 120)
            self.clock.t = 31.0
            w.tick()
            self.clock.t = 121.0
            w.tick()
            w.tick()
        self.assertEqual(len(self.out), 2)
        self.assertIn("outlasted its hold limit 120 s", self.out[1])

    def test_a_failed_watcher_start_leaves_no_entry_and_the_next_call_may_try_again(self):
        w = self.watch()
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.assertIsNone(w.begin("/mcp"))
        self.assertEqual(w._live, {})
        self.assertIsNone(w._thread)
        token = w.begin("/mcp")
        self.assertIsNotNone(token)
        self.assertTrue(w._thread.is_alive())

    def test_concurrent_first_callers_start_one_watcher(self):
        w = slowreq.SlowWatch(tick_s=0.01, write=lambda text: None)
        self.addCleanup(w.close)
        starts = []
        real = threading.Thread.start

        def counting(thread):
            starts.append(thread)
            real(thread)
        gate = threading.Barrier(8)

        def first():
            gate.wait()
            w.beat()
        with mock.patch.object(threading.Thread, "start", counting):
            callers = [threading.Thread(target=first) for _ in range(8)]
            for c in callers:
                c.start()
            for c in callers:
                c.join()
        self.assertEqual(len([t for t in starts if t.name == "slow-request-watch"]), 1)

    def test_the_hold_clock_starts_when_the_hold_does_not_at_the_request(self):
        w = self.watch(hold_s=240.0)
        with w.track("/api/approve"):
            self.clock.t = 100.0
            slowreq.stage("hold")
            self.clock.t = 300.0
            w.tick()
            self.assertEqual(len(self.out), 1)          # the 30 s block only: the wait is 200 s old, not past 240
            self.clock.t = 341.0
            w.tick()
        self.assertEqual(len(self.out), 2)


class Heartbeat(Rig):
    def test_fresh_beats_write_nothing_and_a_stale_one_writes_one_metadata_only_block(self):
        w = self.watch()
        w.beat()
        self.clock.t = 14.0
        w.tick()
        self.assertEqual(self.out, [])
        self.clock.t = 16.0
        w.tick()
        w.tick()
        self.assertEqual(len(self.out), 1)
        lines = self.out[0].splitlines()
        self.assertEqual(lines[0], f"slow diagnostic: serve loop has not progressed for 16s thread={threading.get_ident()}")
        self.assertLessEqual(len(lines), 1 + slowreq.MAX_FRAMES)
        for line in lines[1:]:
            self.assertRegex(line, r"^  at [^/\\ ]+:[A-Za-z_<>0-9]+:\d+$")
        for cause in ("backlog", "10061", "refused"):
            self.assertNotIn(cause, self.out[0])

    def test_a_fresh_beat_rearms_so_a_later_stall_reports_again(self):
        w = self.watch()
        w.beat()
        self.clock.t = 20.0
        w.tick()
        self.clock.t = 21.0
        w.beat()
        w.tick()
        self.assertEqual(len(self.out), 1)
        self.clock.t = 40.0
        w.tick()
        self.assertEqual(len(self.out), 2)
        self.assertIn("for 19s", self.out[1])

    def test_no_beat_ever_and_a_beat_after_beat_end_write_nothing(self):
        w = self.watch()
        self.clock.t = 500.0
        w.tick()
        self.assertEqual(self.out, [])
        w.beat()
        w.beat_end()
        self.clock.t = 900.0
        w.tick()
        self.assertEqual(self.out, [])

    def test_the_stamp_and_the_serve_thread_identity_are_one_value(self):
        w = self.watch()
        w.beat()
        self.assertEqual(w._beat, (0.0, threading.get_ident()))

    def test_a_stale_beat_and_a_slow_hold_each_get_their_own_block_in_one_tick(self):
        w = self.watch(hold_s=240.0)
        w.beat()
        with w.track("/api/approve"):
            slowreq.stage("hold")
            self.clock.t = 31.0
            w.tick()
        self.assertEqual(len(self.out), 2)
        self.assertIn("serve loop has not progressed", self.out[0])
        self.assertIn("route=/api/approve", self.out[1])

    def test_beat_starts_the_watcher_thread_and_close_stops_it_and_a_broken_lock_never_escapes(self):
        w = slowreq.SlowWatch(tick_s=0.01, write=lambda text: None)
        w.beat()
        self.assertTrue(w._thread.is_alive())
        w.close()
        w._thread.join(timeout=2)
        self.assertFalse(w._thread.is_alive())
        w._lock = mock.MagicMock()
        w._lock.__enter__.side_effect = RuntimeError("lock broken")
        w.beat()
        w.beat_end()


class Failures(Rig):
    def test_a_failing_sink_or_frame_read_never_breaks_a_tracked_request_or_the_loop(self):
        w = slowreq.SlowWatch(clock=Clock(), write=mock.Mock(side_effect=OSError("stderr closed")),
                              frames=mock.Mock(side_effect=RuntimeError("no frames")))
        self.addCleanup(w.close)
        with w.track("/mcp"):
            w._clock.t = 50.0
            w.tick()
            result = "handler result"
        self.assertEqual(result, "handler result")

    def test_begin_end_and_stage_swallow_their_own_errors(self):
        w = self.watch()
        w._lock = mock.MagicMock()
        w._lock.__enter__.side_effect = RuntimeError("lock broken")
        self.assertIsNone(w.begin("/mcp"))
        w.end(1)
        w.set_stage(1, "hold")
        with w.track("/mcp"):
            slowreq.stage("hold")                     # no token: a no-op

    def test_stage_on_an_untracked_thread_is_a_no_op(self):
        got = []
        t = threading.Thread(target=lambda: got.append(slowreq.stage("hold")))
        t.start()
        t.join()
        self.assertEqual(got, [None])


class Lifecycle(Rig):
    def test_the_thread_starts_with_the_first_request_and_stops_on_close(self):
        w = slowreq.SlowWatch(tick_s=0.01, write=lambda text: None)
        self.assertIsNone(w._thread)
        with w.track("/mcp"):
            self.assertTrue(w._thread.is_alive())
        w.close()
        w._thread.join(timeout=2)
        self.assertFalse(w._thread.is_alive())
        w.begin("/mcp")
        self.assertFalse(w._thread.is_alive())        # closed: no new thread

    def test_stage_marks_the_watch_whose_track_is_running_and_not_another_server_s(self):
        a, b = self.watch(), slowreq.SlowWatch(clock=self.clock, write=lambda text: None)
        self.addCleanup(b.close)
        with a.track("/mcp"), b.track("/api/approve"):
            slowreq.stage("hold")                     # the innermost track on this thread: b
            self.assertEqual([e["stage"] for e in a._live.values()], [None])
            self.assertEqual([e["stage"] for e in b._live.values()], ["hold"])
        with a.track("/mcp"):
            with b.track("/api/approve"):
                pass
            slowreq.stage("hold")                     # restored to a once b's block ended
            (entry,) = a._live.values()
            self.assertEqual(entry["stage"], "hold")
            self.assertEqual(b._live, {})


class LockHolder(unittest.TestCase):
    """orch#134: a request blocked on Log._lock is shown the thread that holds it, read without taking the lock."""

    def setUp(self):
        self.lock, self.out = db.OwnedLock(), []
        self.release = threading.Event()
        self.w = slowreq.SlowWatch(slow_s=0.0, write=self.out.append)
        self.w.lock = self.lock
        self.addCleanup(self.w.close)
        self.addCleanup(self.release.set)

    def hold_it(self, held):
        with self.lock:
            held.set()
            self.release.wait(10)

    def start(self, target, *args):
        t = threading.Thread(target=target, args=args, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        return t

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(condition())

    def blocked_waiter(self):
        held = threading.Event()
        self.start(self.hold_it, held)
        self.assertTrue(held.wait(5))

        def wait_on_lock():
            with self.w.track("/api/approve"), self.lock:
                pass
        waiter = self.start(wait_on_lock)
        self.wait_for(lambda: waiter.ident in self.lock.waiting and self.w._live)
        return waiter

    def test_a_blocked_waiter_is_shown_the_holder_thread_age_and_frames(self):
        self.blocked_waiter()
        self.w.tick()
        self.assertEqual(len(self.out), 1)
        lines = self.out[0].splitlines()
        i = next(n for n, line in enumerate(lines) if line.startswith("  lock holder: Log._lock thread="))
        self.assertRegex(lines[i], r"thread=\d+ held=\d+s$")
        self.assertTrue(any(line.startswith("  at test_slowreq.py:hold_it:") for line in lines[i + 1:]))
        for line in lines[i + 1:]:
            self.assertRegex(line, r"^  at [^/\\ ]+:[A-Za-z_<>0-9]+:\d+$")

    def test_the_report_never_waits_on_the_lock_it_names(self):
        self.blocked_waiter()
        done = threading.Event()
        self.start(lambda: (self.w.tick(), done.set()))
        self.assertTrue(done.wait(5))                         # the lock is held throughout: a tick that took it would hang

    def test_a_request_not_waiting_on_the_lock_gets_no_holder_line(self):
        held = threading.Event()
        self.start(self.hold_it, held)
        self.assertTrue(held.wait(5))
        with self.w.track("/mcp"):
            self.w.tick()
        self.assertNotIn("lock holder", self.out[0])

    def test_a_waiter_that_sees_no_owner_says_so_and_a_broken_lock_never_escapes(self):
        self.lock.waiting[threading.get_ident()] = 0.0
        with self.w.track("/mcp"):
            self.w.tick()
        self.assertIn("  lock holder: none at the sample", self.out[0])
        self.w.lock = mock.Mock(waiting=mock.MagicMock(__contains__=mock.Mock(side_effect=RuntimeError("x"))))
        with self.w.track("/mcp"):
            self.w.tick()
        self.assertIn("lock holder unavailable: RuntimeError", self.out[1])

    def test_the_owner_is_set_after_the_acquire_and_cleared_on_every_exit_and_the_lock_stays_plain(self):
        self.assertIsNone(self.lock.owner)
        with self.lock:
            self.assertEqual(self.lock.owner[0], threading.get_ident())
            self.assertFalse(self.lock.acquire(blocking=False))        # non-reentrant, as threading.Lock
            self.assertEqual(self.lock.owner[0], threading.get_ident())
        self.assertIsNone(self.lock.owner)
        with self.assertRaises(ValueError), self.lock:
            raise ValueError("work failed")
        self.assertIsNone(self.lock.owner)
        self.assertFalse(self.lock.locked())
        self.assertEqual(self.lock.waiting, {})

    def test_a_timed_out_acquire_leaves_no_waiter_and_no_owner_of_the_loser(self):
        with self.lock:
            other = []
            self.start(lambda: other.append(self.lock.acquire(timeout=0.05)))
            self.wait_for(lambda: other)
        self.assertEqual(other, [False])
        self.assertEqual(self.lock.waiting, {})

    def test_the_server_hands_its_watch_the_rooms_log_lock(self):
        room = mock.Mock()
        room.log._lock = self.lock
        srv = server.make_server(Store(), "tok", port=0, room=room)
        self.addCleanup(srv.server_close)
        self.assertIs(srv.slow.lock, self.lock)
        bare = server.make_server(Store(), "tok", port=0)
        self.addCleanup(bare.server_close)
        self.assertIsNone(bare.slow.lock)


class Wiring(unittest.TestCase):
    def setUp(self):
        self.srv = server.make_server(Store(), "tok", port=0)
        self.serving = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.serving.start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.tracked = []

        @contextlib.contextmanager
        def track(route):
            self.tracked.append(route)
            yield
        patch = mock.patch.object(self.srv.slow, "track", track)
        patch.start()
        self.addCleanup(patch.stop)

    def post(self, path):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}{path}", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req).read()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_mcp_and_approve_are_tracked_and_another_hook_route_is_not(self):
        for path in ("/mcp", "/api/approve", "/api/chair/posttool"):
            status, _ = self.post(path)
            self.assertEqual(status, 503, path)           # no room on this daemon: the same refusal as before
        self.assertEqual(self.tracked, ["/mcp", "/api/approve"])

    def test_the_serve_loop_beats_while_it_turns_and_stops_beating_when_it_returns(self):
        deadline = time.monotonic() + 5
        while self.srv.slow._beat is None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNotNone(self.srv.slow._beat)
        self.srv.shutdown()
        self.serving.join(timeout=5)
        self.assertIsNone(self.srv.slow._beat)

    def test_server_close_closes_the_watch(self):
        srv = server.make_server(Store(), "tok", port=0)
        srv.server_close()
        self.assertTrue(srv.slow.stop.is_set())


if __name__ == "__main__":
    unittest.main()
