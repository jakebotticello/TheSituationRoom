"""P23-2 F1: the room's start and stop as callable APIs (room/runtime.py) and the switchboard's (room/switchboard.py).
Real loopback listeners, fake holders; no test boots a whole room.

    python -m unittest room.tests.test_runtime
"""
import ast
import contextlib
import dataclasses
import inspect
import io
import pathlib
import socket
import socketserver
import threading
import time
import tempfile
import types
import unittest
from unittest import mock

from room import __main__ as daemon
from room import codex, flags as flag_file, roomconfig, runtime, switchboard, vendors
from room.adapter import SpawnRequest


class Holder:
    """A fake session owner or fleet: records its release in the shared order list."""

    def __init__(self, name, order, fail=False):
        self.name, self.order, self.fail = name, order, fail

    def stop_all(self):
        self.order.append(f"{self.name}.stop_all")
        if self.fail:
            raise RuntimeError(f"{self.name} would not stop")


class Listener(socketserver.TCPServer):
    """A real bound loopback listener. `gate`, when given, holds serve_forever back before the loop is entered."""

    def __init__(self, order, gate=None):
        super().__init__(("127.0.0.1", 0), socketserver.BaseRequestHandler)
        self.order, self.gate, self.entered = order, gate, threading.Event()
        self.boot_marker = lambda stage: None

    def serve_forever(self, poll_interval=0.5):
        if self.gate is not None:
            self.gate.wait()
        self.entered.set()
        super().serve_forever(poll_interval=0.05)

    def server_close(self):
        self.order.append("srv.server_close")
        super().server_close()


def port_free(port):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


class CurrentCodexManifest(unittest.TestCase):
    def test_live_row_change_and_rollback_choose_the_next_spawn_exe(self):
        candidate_id = "codex-0.164.0-deadbeef"
        cfg = types.SimpleNamespace(chairs={"x1": roomconfig.Chair("codex", exe=candidate_id)})
        candidate = {**codex.MANIFEST, "exe": r"D:\candidate\codex.exe"}
        with mock.patch.object(vendors, "manifest_of", return_value=candidate) as lookup:
            self.assertIs(runtime.codex_manifest_of("x1", lambda: cfg), candidate)
            lookup.assert_called_once_with(candidate_id)
            cfg.chairs["x1"] = roomconfig.Chair("codex")
            self.assertIs(runtime.codex_manifest_of("x1", lambda: cfg), codex.MANIFEST)

    def test_bad_candidate_refuses_with_its_id_and_chair(self):
        candidate_id = "codex-0.164.0-deadbeef"
        cfg = types.SimpleNamespace(chairs={"x1": roomconfig.Chair("codex", exe=candidate_id)})
        with mock.patch.object(vendors, "manifest_of", side_effect=vendors.VendorError("not registered")):
            with self.assertRaisesRegex(runtime.adapter.AdapterError, "x1.*codex-0.164.0-deadbeef.*not registered"):
                runtime.codex_manifest_of("x1", lambda: cfg)

    def test_target_without_exe_spawns_pinned_binary_before_promotion(self):
        # The production builder is nested in _boot; execute that function from its AST to avoid booting a room.
        tree = ast.parse(inspect.getsource(runtime._boot))
        builder = next(node for node in ast.walk(tree)
                       if isinstance(node, ast.FunctionDef) and node.name == "build_launch_adapter")
        source = compile(ast.fix_missing_locations(ast.Module(body=[builder], type_ignores=[])),
                         runtime.__file__, "exec")
        pinned = codex.MANIFEST
        candidate_id = "codex-0.164.0-deadbeef"
        candidate = {**pinned, "exe": r"D:\candidate\codex.exe"}
        old_cfg = roomconfig.current()
        self.addCleanup(roomconfig.freeze, old_cfg)
        with tempfile.TemporaryDirectory() as work:
            seen = []

            def factory(chair, cwd, origin, token, judge, **kw):
                seen.append(kw["manifest"])
                return types.SimpleNamespace(start=lambda resume: "thread", model_effective=kw["model"],
                                             rpc=None, rollout=None, stop=lambda: None)

            fleet = codex.Fleet((), lambda chair: pathlib.Path(work), lambda *a, **kw: None,
                                factory=factory, validate=False, manifest_of=runtime.codex_manifest_of)
            scope = dict(dataclasses=dataclasses, roomconfig=roomconfig, fleet=fleet, vendors=vendors,
                         codex=codex, codex_event=lambda *a: None)
            exec(source, scope)
            launch = roomconfig.chair_row(roomconfig.Chair("codex", roles=("OC",)))
            with mock.patch.object(vendors, "manifest_of", return_value=candidate):
                for current in (roomconfig.Chair("claude", roles=("OC",)),
                                roomconfig.Chair("codex", roles=("OC",), exe=candidate_id)):
                    with self.subTest(current=current.vendor, exe=current.exe):
                        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": current}))
                        target = scope["build_launch_adapter"]("x1", launch)
                        echo, _ = target.spawn(SpawnRequest("x1", "tok", "http://room", generation=2))
                        self.assertIs(seen[-1], pinned)
                        self.assertEqual(echo["exe"]["path"], pinned["exe"])


class IdleBridgeWiring(unittest.TestCase):
    def test_idle_policy_runs_after_import_and_request_upkeep_and_does_not_cost_the_tailer_on_error(self):
        tree = ast.parse(inspect.getsource(runtime._boot))
        bridge_pass = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "bridge_pass")
        order = []
        occupancy = mock.Mock()
        occupancy.pass_.side_effect = lambda *a: order.append("mail")
        occupancy.bridge_pass_done.side_effect = lambda *a: order.append("done")
        requests = mock.Mock()
        requests.pass_.side_effect = lambda: order.append("requests")
        idle = mock.Mock()
        idle.pass_.side_effect = lambda: order.append("idle")
        tailer = mock.Mock()
        tailer.pass_.side_effect = lambda *a: order.append("tailer")
        store = mock.Mock()
        scope = {"time": time, "occ": {"o": occupancy}, "chairs": types.SimpleNamespace(names=lambda: ["eng"]),
                 "store": store, "log": object(), "arc_of": lambda c: "T_arc", "relay_root": None,
                 "waker": object(), "reqs": {"r": requests}, "idle_watch": {"w": idle}, "watch": {}, "lapses": {},
                 "prompts": types.SimpleNamespace(oc_sessions=lambda o: []), "tailer": tailer}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[bridge_pass], type_ignores=[])), runtime.__file__, "exec"), scope)
        scope["bridge_pass"]()
        self.assertEqual(order, ["mail", "requests", "idle", "tailer", "done"])
        store.set_error.assert_called_with("idle_seats", None)
        order.clear()
        idle.pass_.side_effect = ValueError("unreadable blockers")
        scope["bridge_pass"]()
        self.assertEqual(order, ["mail", "requests", "tailer", "done"])
        store.set_error.assert_called_with("idle_seats", "ValueError: unreadable blockers")


class StartUnwinds(unittest.TestCase):
    """A raise inside start, Stopped or not, releases what was acquired, in today's order, and serves nothing."""

    def boot_that(self, raise_after_bind, order, fail_o=False):
        def fake_boot(port, stop, held, started, started_at):
            held["fleet"] = Holder("fleet", order)
            held["o"] = Holder("o", order, fail=fail_o)
            held["srv"] = srv = Listener(order)
            self.port, self.srv = srv.server_address[1], srv
            raise_after_bind(stop)
        return fake_boot

    def test_a_stop_after_bind_and_a_session_unwinds_everything_and_never_serves(self):
        order, stop = [], threading.Event()

        def stop_then_check(flag):
            flag.set()
            runtime._check(flag, "the server bind")
        with mock.patch.object(runtime, "_boot", self.boot_that(stop_then_check, order)), \
                self.assertRaises(runtime.Stopped) as cm:
            runtime.start(0, stop)
        self.assertIn("the server bind", str(cm.exception))
        self.assertEqual(order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])
        self.assertTrue(port_free(self.port), "the listener is closed")
        self.assertFalse(self.srv.entered.is_set(), "serve_forever was never entered")
        self.assertTrue(stop.is_set(), "the pollers' flag is set")

    def test_a_failure_after_bind_unwinds_and_the_original_error_propagates(self):
        order = []

        def boom(flag):
            raise ValueError("boot broke")
        with mock.patch.object(runtime, "_boot", self.boot_that(boom, order)), self.assertRaises(ValueError):
            runtime.start(0)
        self.assertEqual(order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])
        self.assertTrue(port_free(self.port))

    def test_a_failing_release_step_never_skips_the_rest(self):
        order = []

        def boom(flag):
            raise ValueError("boot broke")
        with mock.patch.object(runtime, "_boot", self.boot_that(boom, order, fail_o=True)), \
                mock.patch.object(runtime.sys, "stderr", io.StringIO()) as err, self.assertRaises(ValueError):
            runtime.start(0)
        self.assertEqual(order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])
        self.assertIn("o.stop_all failed", err.getvalue())
        self.assertTrue(port_free(self.port))

    def test_only_what_was_acquired_is_released(self):
        order = []

        def fake_boot(port, stop, held, started, started_at):
            held["fleet"] = Holder("fleet", order)
            runtime._check(stop, "the Codex fleet")
        stop = threading.Event()
        stop.set()
        with mock.patch.object(runtime, "_boot", fake_boot), self.assertRaises(runtime.Stopped):
            runtime.start(0, stop)
        self.assertEqual(order, ["fleet.stop_all"])


class ServeAndStop(unittest.TestCase):
    def runtime_with(self, gate=None):
        self.order = []
        held = {"fleet": Holder("fleet", self.order), "o": Holder("o", self.order)}
        held["srv"] = self.srv = Listener(self.order, gate)
        return runtime.Runtime(self.srv, threading.Event(), held)

    def test_stop_before_serve_returns_and_serve_then_serves_nothing(self):
        rt = self.runtime_with()
        with quiet() as out:
            t0 = time.monotonic()
            rt.stop()
        self.assertLess(time.monotonic() - t0, 2)
        self.assertIn("room stopped", out.getvalue())
        self.assertFalse(rt.serve())
        self.assertFalse(self.srv.entered.is_set())
        self.assertEqual(self.order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])

    def test_stop_from_another_thread_ends_the_loop_then_releases(self):
        rt = self.runtime_with()
        served = []
        worker = threading.Thread(target=lambda: served.append(rt.serve()))
        worker.start()
        self.assertTrue(self.srv.entered.wait(5))
        with quiet():
            rt.stop()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(served, [True])
        self.assertEqual(self.order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])
        self.assertTrue(port_free(self.srv.server_address[1]))

    def test_a_loop_committed_but_not_yet_entered_does_not_hang_stop(self):
        gate = threading.Event()
        rt = self.runtime_with(gate)
        worker = threading.Thread(target=rt.serve)
        worker.start()
        deadline = time.monotonic() + 5
        while rt._loop != "serving" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(rt._loop, "serving")
        threading.Timer(0.2, gate.set).start()     # the loop is entered only after stop() has asked for the shutdown
        with quiet():
            t0 = time.monotonic()
            rt.stop(timeout=5)
        self.assertLess(time.monotonic() - t0, 4, "a pending shutdown ends the loop as soon as it is entered")
        worker.join(5)
        self.assertFalse(worker.is_alive())

    def test_a_loop_that_never_enters_is_bounded_and_still_releases(self):
        gate = threading.Event()
        rt = self.runtime_with(gate)

        def serve():
            with contextlib.suppress(OSError, ValueError):      # the loop finally enters on a listener stop() closed
                rt.serve()
        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        deadline = time.monotonic() + 5
        while rt._loop != "serving" and time.monotonic() < deadline:
            time.sleep(0.01)
        with quiet(), mock.patch.object(runtime.sys, "stderr", io.StringIO()) as err:
            t0 = time.monotonic()
            rt.stop(timeout=0.3)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertIn("did not confirm shutdown", err.getvalue())
        self.assertEqual(self.order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])
        gate.set()
        worker.join(5)

    def test_an_interrupt_after_the_commit_leaves_done_so_stop_does_not_wait(self):
        rt = self.runtime_with()
        rt.srv.boot_marker = mock.Mock(side_effect=KeyboardInterrupt)      # lands between the commit and the loop
        with self.assertRaises(KeyboardInterrupt):
            rt.serve()
        self.assertEqual(rt._loop, "done")
        with quiet(), mock.patch.object(runtime.sys, "stderr", io.StringIO()) as err:
            t0 = time.monotonic()
            rt.stop(timeout=5)
        self.assertLess(time.monotonic() - t0, 2)
        self.assertNotIn("did not confirm shutdown", err.getvalue())
        self.assertEqual(self.order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])

    def test_stop_acts_once(self):
        rt = self.runtime_with()
        with quiet():
            rt.stop()
            rt.stop()
        self.assertEqual(self.order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])

    def test_a_failed_release_step_is_an_incomplete_stop(self):
        self.order = []
        srv = Listener(self.order)
        rt = runtime.Runtime(srv, threading.Event(), {"o": Holder("o", self.order, fail=True), "srv": srv})
        with mock.patch.object(runtime.sys, "stderr", io.StringIO()), self.assertRaises(RuntimeError):
            rt.stop()
        self.assertEqual(self.order, ["o.stop_all", "srv.server_close"])


class BootWiring(unittest.TestCase):
    """_boot registers each holder as it is acquired and checks the stop flag after it (source pins: nothing boots a room)."""

    @classmethod
    def setUpClass(cls):
        cls.src = inspect.getsource(runtime._boot)

    def at(self, needle):
        self.assertIn(needle, self.src)
        return self.src.index(needle)

    def test_each_holder_is_registered_where_it_is_acquired(self):
        self.assertLess(self.at("fleet = codex.Fleet("), self.at('held["fleet"] = fleet'))
        self.assertLess(self.at('held["o"] = o'), self.at("o.restore()"))
        self.assertLess(self.at("srv = make_server("), self.at('held["srv"] = srv'))
        self.assertLess(self.at('held["srv"] = srv'), self.at('boot_marker("server bound")'))

    def test_the_stop_flag_is_checked_after_each_acquisition(self):
        tree = ast.parse(inspect.getsource(runtime))
        boot = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_boot")
        checks = [ast.literal_eval(c.args[1]) for c in ast.walk(boot)
                  if isinstance(c, ast.Call) and ast.unparse(c.func) == "_check"]
        self.assertEqual(checks, ["the replay", "the pollers", "the Codex fleet", "o.restore()", "the server bind",
                                  "the requests restore", "the fable start"])
        self.assertNotIn("stop = threading.Event()", self.src, "the pollers run on the caller's one stop flag")

    def test_the_boot_resume_checks_the_flag_before_resuming_and_still_settles(self):
        resume = self.src[self.src.index("def boot_resume"):self.src.index('name="boot-resume"')]
        self.assertLess(resume.index("if stop.is_set():"), resume.index("resume_at_boot"))
        self.assertLess(resume.index("try:"), resume.index("if stop.is_set():"))
        between = resume[resume.index("fleet.ledger.sweep()"):resume.index("o.resume_at_boot(")]
        self.assertIn("if stop.is_set():", between, "a stop during the (blocking) sweep still resumes no one")
        self.assertIn("settled.set()", resume[resume.rindex("finally:"):])

    def test_the_steward_checkin_reads_the_seat_only_after_the_boot_resume_settles_and_wires_the_own_vacancy(self):
        """P38-23 A: settled gates Silence and Pager, never CheckIn by inheritance; the heal must not race boot_resume or its swept skip."""
        checkin = self.src[self.src.index("checkin = steward_timers.CheckIn("):self.src.index('args=("steward_checkin"')]
        self.assertIn('occ["o"].seat_state(oc) if "o" in occ and settled.is_set() else None', checkin)
        self.assertIn('left_vacant=lambda oc: occ["o"].own_vacancy(oc)', checkin)

    def test_the_first_relay_scan_runs_after_the_bind_not_before_it(self):
        """G125: the cold relay scan is the relay poller's first pass, started once the server is bound."""
        tree = ast.parse(self.src)
        calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call) and ast.unparse(c.func) == "relay_pass"]
        self.assertEqual(calls, [], "no relay_pass() call statement in _boot: nothing scans before the bind")
        poller_start = 'args=("relay", config.INTERVALS["relay"], relay_pass, store, stop)'
        self.assertEqual(self.src.count(poller_start), 1)
        self.assertLess(self.at('boot_marker("server bound")'), self.at(poller_start))
        self.assertLess(self.at('_check(stop, "the server bind")'), self.at(poller_start))
        pending = self.at('store.set_error("relay", "first relay scan running')
        self.assertLess(pending, self.at('boot_marker("server bound")'), "the pending error is set before serving")
        self.assertNotIn("passes", self.src, "the relay is no longer in the boot pollers tuple")
        self.assertNotIn('("relay", relay_pass)', self.src)

    def test_boot_ends_bound_and_unserved(self):
        self.assertTrue(self.src.rstrip().endswith("return Runtime(srv, stop, held)"))
        self.assertNotIn("serve_forever(", self.src)

    def test_the_shadow_and_hours_spans_are_timed_in_place_and_reach_the_boot_meta(self):
        """orch#384 S1: a wiring pin only; it does not show runtime placement or speed."""
        tree = ast.parse(self.src)
        timed = {ast.literal_eval(c.args[1]): c for c in ast.walk(tree)
                 if isinstance(c, ast.Call) and ast.unparse(c.func) == "_timed"}
        self.assertEqual(sorted(timed), ["checkpoints.run_shadow", "hours and changes"])
        hours = ast.unparse(timed["hours and changes"].args[2])
        self.assertIn("agenthours.Tracker(log)", hours)
        self.assertIn("changelog.Watch(log, store)", hours, "the hours span covers the optional Watch too")
        self.assertRegex(hours, r"agenthours\.Tracker\(log\), boot_marker\('agenthours\.Tracker end'\) or ",
                         "one marker splits the two, and the Watch is still the second result")
        self.assertLess(self.at('"db.replay end"'), self.at('"checkpoints.run_shadow"'))
        self.assertLess(self.at('"checkpoints.run_shadow"'), self.at('"hours and changes"'))
        self.assertLess(self.at('"hours and changes"'), self.at("db.record("))
        self.assertIn('"shadow_ms": shadow_ms, "hours_ms": hours_ms', self.src)
        self.assertIn('if retention != "off":\n        _, shadow_ms = _timed(', self.src, "retention off still skips the shadow")


class TimedHelper(unittest.TestCase):
    def test_it_marks_start_then_end_returns_the_result_and_a_span_in_ms(self):
        seen = []
        with mock.patch.object(runtime.time, "monotonic", side_effect=[10.0, 10.25]):
            got, ms = runtime._timed(seen.append, "stage", lambda: seen.append("work") or "result")
        self.assertEqual((got, ms), ("result", 250), "the result is the work's own return value")
        self.assertEqual(seen, ["stage start", "work", "stage end"])
        with mock.patch.object(runtime.time, "monotonic", side_effect=[1.0, 1.0]):
            self.assertEqual(runtime._timed(lambda s: None, "x", lambda: ("a", None)), (("a", None), 0))

    def test_a_raise_propagates_with_no_end_marker(self):
        seen = []
        def boom():
            raise RuntimeError("stage failed")
        with self.assertRaises(RuntimeError):
            runtime._timed(seen.append, "stage", boom)
        self.assertEqual(seen, ["stage start"])


class MainComposes(unittest.TestCase):
    def test_python_m_room_starts_serves_and_stops_once(self):
        calls = []

        class Rt:
            def serve(self):
                calls.append("serve")
                raise KeyboardInterrupt

            def stop(self):
                calls.append("stop")
        rt = Rt()
        with mock.patch.object(runtime, "start", lambda port, **kw: calls.append(("start", port, sorted(kw))) or rt):
            self.assertEqual(daemon.main(["--port", "8799"]), 0)
        self.assertEqual(calls, [("start", 8799, ["started", "started_at"]), "serve", "stop"])


class SwitchboardStartStop(unittest.TestCase):
    def fake(self):
        flags = flag_file.load(pathlib.Path("no-such-flags.json"), flag_file.SWITCHBOARD_KEYS, {})      # every flag off
        return types.SimpleNamespace(flags=flags, credentials=None, closed=[], fleet_rows=lambda: [], push_client=lambda: None,
                                     server_close=lambda: self.server.closed.append(1),
                                     serve_forever=lambda: self.fail("start must not serve"))

    def test_start_returns_the_server_unserved_and_stop_releases(self):
        self.server, halt = self.fake(), threading.Event()
        with mock.patch.object(switchboard, "Switchboard", lambda: self.server), \
                mock.patch.object(switchboard, "issue_credentials"), quiet():
            got = switchboard.start(halt)
        self.assertIs(got, self.server)
        self.assertEqual((halt.is_set(), self.server.closed), (False, []))
        switchboard.stop(got, halt)
        self.assertEqual((halt.is_set(), self.server.closed), (True, [1]))

    def test_start_seeds_the_bundled_room_once_after_the_creates_are_rearmed(self):
        """P49-27: the seed needs the server's credentials and probe, and a running create must be re-armed before the seed looks for one."""
        self.server, halt, order = self.fake(), threading.Event(), []
        with mock.patch.object(switchboard, "Switchboard", lambda: self.server), mock.patch.object(switchboard, "issue_credentials"), \
                mock.patch.object(switchboard, "rearm_creates", lambda **kw: order.append("rearm")), \
                mock.patch("room.switchboard_rooms.seed_bundled", lambda server, say=None: order.append(("seed", server))), quiet():
            switchboard.start(halt)
        self.assertEqual(order, ["rearm", ("seed", self.server)])

    def test_a_raise_in_start_releases_the_listener_and_propagates(self):
        self.server, halt = self.fake(), threading.Event()
        with mock.patch.object(switchboard, "Switchboard", lambda: self.server), \
                mock.patch.object(switchboard, "issue_credentials", side_effect=OSError("issuance broke")), quiet(), \
                self.assertRaises(OSError):
            switchboard.start(halt)
        self.assertEqual((halt.is_set(), self.server.closed), (True, [1]))


if __name__ == "__main__":
    unittest.main()
