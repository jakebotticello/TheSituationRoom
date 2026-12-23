"""frame/startup.py: the launch record, the failed-launch trap and the bounded silent hang (walk-009 F1). Fakes only: no window,
no WebView2, no message box (the box and the process exit are stand-ins that record when they ran).

    frame\\.venv\\Scripts\\python -m unittest frame.tests.test_startup
"""
import json
import os
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from frame import host, startup

STAGED = "http://127.0.0.1:8797/"


class Case(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.state = pathlib.Path(d.name)
        self.events = []
        # a fresh module state per case; a watchdog thread from another case waits on that case's own event and dies with it
        for target, new in (("_done", threading.Event()), ("_log", {"path": None, "fault": None}), ("_last", {"stage": "none"})):
            patcher = mock.patch.object(startup, target, new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.box = mock.patch.object(startup, "_show_box", side_effect=lambda text: self.events.append(("box", text)))
        self.exit = mock.patch.object(startup, "_exit", side_effect=lambda code: self.events.append(("exit", code)))
        self.box.start(), self.exit.start()
        self.addCleanup(self.box.stop), self.addCleanup(self.exit.stop)
        faults = mock.patch.object(startup.faulthandler, "enable")     # the test process keeps its own fault handling
        faults.start()
        self.addCleanup(faults.stop)
        self.addCleanup(self.close_log)                 # registered last, so it runs before the temp folder is removed (Windows)

    @staticmethod
    def close_log():
        if startup._log["fault"] is not None:
            startup._log["fault"].close()

    def argv(self, *extra):
        return ["--state-dir", str(self.state), *extra]

    def lines(self):
        text = (self.state / startup.LOG).read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.startswith("{")]

    def stages(self):
        return [line["stage"] for line in self.lines()]

    def status(self):
        return json.loads((self.state / startup.STATUS).read_text(encoding="utf-8"))

    def begin(self, bound="3600"):
        with mock.patch.dict(os.environ, {startup.BOUND_ENV: bound}):
            return startup.begin(self.argv())


class StateDir(unittest.TestCase):
    def test_an_explicit_state_dir_is_the_one_host_main_uses(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(startup.state_dir(["--state-dir", d]), pathlib.Path(d).resolve())

    def test_the_default_is_the_tsar_frame_folder_and_a_named_room_gets_its_own(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": "C:/Local"}):
            root = pathlib.Path("C:/Local/tsar/frame").resolve()
            self.assertEqual(startup.state_dir([]), root)
            self.assertEqual(startup.state_dir(["--room", "tsar"]), root)
            self.assertEqual(startup.state_dir(["--room", "other", "--url", STAGED]), root / "other")


class Record(Case):
    def test_begin_writes_the_launch_line_before_anything_else_can_fail(self):
        self.assertEqual(self.begin(), self.state.resolve())
        launch = self.lines()[0]
        self.assertEqual(launch["stage"], "launch")
        self.assertEqual(launch["pid"], os.getpid())
        self.assertEqual(launch["argv"], self.argv())
        self.assertTrue(launch["exe"])

    def test_a_stage_is_on_disk_the_moment_it_is_recorded(self):
        self.begin()
        startup.record("imports_ok", extra=1)
        self.assertEqual(self.lines()[-1]["stage"], "imports_ok")
        self.assertEqual(self.lines()[-1]["extra"], 1)

    def test_a_record_with_no_log_never_raises(self):
        startup.record("anything")
        self.assertEqual(startup._last["stage"], "anything")

    def test_an_unmakeable_state_folder_falls_back_to_the_temp_log(self):
        with mock.patch.object(pathlib.Path, "mkdir", side_effect=OSError("no")), \
                mock.patch.object(startup.tempfile, "gettempdir", return_value=str(self.state)):     # not the real %TEMP%
            startup.begin(self.argv())
        self.assertEqual(startup._log["path"], self.state / "tsar-frame-startup.log")


class Launch(Case):
    def test_an_import_failure_is_recorded_with_its_traceback_shown_once_and_exits_2(self):
        def load():
            raise ImportError("no module named pystray")
        self.assertEqual(startup.launch(self.argv(), load), 2)
        self.assertEqual(self.stages(), ["launch", "failed", "traceback"])
        trace = self.lines()[-1]
        self.assertIn("ImportError", trace["text"])
        self.assertEqual(trace["last_stage"], "launch")
        self.assertEqual([e[0] for e in self.events], ["box"])
        self.assertIn(str(self.state / startup.LOG), self.events[0][1])
        self.assertEqual(self.status()["stage"], "failed")

    def test_a_failure_inside_main_names_the_last_stage_it_reached(self):
        def main(argv):
            startup.record("mutex_claimed")
            raise RuntimeError("window")
        self.assertEqual(startup.launch(self.argv(), lambda: main), 2)
        self.assertEqual(self.lines()[-1]["last_stage"], "mutex_claimed")

    def test_a_normal_return_ends_the_launch_and_cancels_the_watchdog(self):
        self.assertEqual(startup.launch(self.argv(), lambda: (lambda argv: 7)), 7)
        self.assertEqual(self.stages(), ["launch", "imports_ok", "exit"])
        self.assertTrue(startup._done.is_set())
        self.assertEqual(self.events, [])

    def test_argparses_refusal_is_recorded_and_passed_on(self):
        def main(argv):
            raise SystemExit(2)
        with self.assertRaises(SystemExit) as caught:
            startup.launch(self.argv(), lambda: main)
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual((self.lines()[-1]["stage"], self.lines()[-1]["code"]), ("exit", 2))
        self.assertEqual(self.events, [])

    def test_the_real_main_refuses_a_walk_without_its_urls_and_the_record_says_so(self):
        with self.assertRaises(SystemExit):
            startup.launch(self.argv("--walk"), lambda: host.main)
        self.assertEqual(self.stages(), ["launch", "imports_ok", "exit"])


class Watchdog(Case):
    def wait_for(self, stage, seconds=5):
        end = threading.Event()
        for _ in range(int(seconds * 100)):
            if stage in self.events_or_stages():
                return True
            end.wait(0.01)
        return False

    def events_or_stages(self):
        return self.stages() + [e[0] for e in self.events]

    def test_a_silent_hang_is_written_and_flushed_before_the_box_shows_and_the_exit_follows_the_box(self):
        self.begin(bound="0.2")
        startup.record("window_created")
        self.assertTrue(self.wait_for("exit"))
        self.assertEqual(self.events[0][0], "box")
        self.assertEqual(self.events[1], ("exit", 3))
        self.assertIn("window_created", self.events[0][1])
        stalled = [line for line in self.lines() if line["stage"] == "stalled"]
        self.assertEqual(stalled[0]["last_stage"], "window_created")
        self.assertEqual(self.status()["status"], "stalled")
        self.assertEqual(self.status()["last_stage"], "window_created")

    def test_the_stall_line_and_status_exist_when_the_box_is_shown(self):
        seen = {}

        def box(text):
            seen["stages"] = self.stages()
            seen["status"] = self.status()["status"]
        with mock.patch.object(startup, "_show_box", side_effect=box):
            self.begin(bound="0.2")
            self.assertTrue(self.wait_for("exit"))
        self.assertIn("stalled", seen["stages"])
        self.assertEqual(seen["status"], "stalled")

    def test_an_end_state_inside_the_bound_cancels_it_for_good(self):
        self.begin(bound="0.3")
        startup.finish("rendered", mark="steward")
        threading.Event().wait(0.6)
        self.assertEqual(self.events, [])
        self.assertNotIn("stalled", self.stages())

    def test_a_second_instance_forwarding_to_the_first_cancels_it(self):
        self.begin(bound="0.3")
        with mock.patch.object(host, "claim_instance", return_value=None), \
                mock.patch.object(host, "shell32"), mock.patch.object(host.logging, "basicConfig"):
            self.assertEqual(host.main(self.argv("--url", STAGED)), 0)
        threading.Event().wait(0.6)
        self.assertEqual(self.stages()[-2:], ["home_picked", "second_instance"])
        self.assertEqual(self.events, [])

    def test_a_waiting_page_is_its_own_end_state_and_a_later_render_still_records(self):
        self.begin(bound="0.3")
        startup.finish("waiting_page", url=STAGED)
        startup.finish("rendered", mark="steward")
        threading.Event().wait(0.6)
        self.assertEqual(self.stages()[-2:], ["waiting_page", "rendered"])
        self.assertEqual(self.status()["stage"], "rendered")        # startup.json says the latest end state
        self.assertEqual(self.events, [])

    def test_the_bound_defaults_to_90_seconds(self):
        self.assertEqual(startup.BOUND_S, 90)
        with mock.patch.object(startup, "arm") as arm, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(startup.BOUND_ENV, None)
            startup.begin(self.argv())
        arm.assert_called_once_with(90.0)


class Wired(Case):
    """host.py records its stages at the calls that already existed, and changes nothing else."""

    def test_the_first_render_ends_the_launch_with_the_marker_it_read(self):
        frame = host.Frame(types.SimpleNamespace(url=STAGED, smoke=False, hotkey="Ctrl+Alt+R", walk=True), self.state)
        window = mock.Mock()
        window.run_js.return_value = "steward"          # the mark is read through run_js: evaluate_js reads None before the load event (P56-20)
        self.begin()
        with mock.patch.object(host, "RENDER_WAIT_S", 0):
            frame.watch_first_render(window)
        self.assertEqual(self.lines()[-1]["stage"], "rendered")
        self.assertEqual(self.lines()[-1]["mark"], "steward")
        self.assertTrue(startup._done.is_set())

    def test_the_unrendered_marker_is_not_a_render(self):
        frame = host.Frame(types.SimpleNamespace(url=STAGED, smoke=False, hotkey="Ctrl+Alt+R", walk=True), self.state)
        window = mock.Mock()
        window.run_js.return_value = host.UNRENDERED
        self.begin()
        with mock.patch.object(host, "RENDER_WAIT_S", 0), mock.patch.object(host, "RENDER_TRIES", 1):
            frame.watch_first_render(window)
        self.assertNotIn("rendered", self.stages())
        self.assertFalse(startup._done.is_set())


if __name__ == "__main__":
    unittest.main()
