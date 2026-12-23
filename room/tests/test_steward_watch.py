"""room/steward_watch.py: the Steward's resource watch (P36-15)."""
import json
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import db, disk_watch, steward_watch, telegram
from room.steward_watch import Check, Reading, Watch
from room.store import Store

GIB = 2**30
CEIL, FLOOR = 16 * GIB, 2 * GIB


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store, self.log = Store(), db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.sent, self.send_raises, self.t = [], None, 0.0
        self.value, self.free, self.boom = 1 * GIB, 8 * GIB, None
        self.watch = Watch([Check("memory", self.measure, 300)], self.log, self.store, "T_arc", self.send, clock=lambda: self.t)

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def measure(self):
        if self.boom:
            raise self.boom
        return [Reading("tsar_ws", self.value, CEIL, "ws text"), Reading("free_ram", self.free, FLOOR, "free text", below=True)]

    def send(self, text, ref):
        self.sent.append(text)
        if self.send_raises is not None:
            raise self.send_raises

    def go(self):
        self.t += 300
        self.watch.pass_()

    def events(self, name):
        return [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == name]


class Crossings(Rig):
    def test_a_crossing_is_one_event_to_the_owner_alone_and_one_phone_line(self):
        self.value = 17 * GIB
        self.go()
        (ev,) = self.events(steward_watch.EVENT)
        self.assertEqual((ev["to"], ev["body"], ev["meta"]["key"]), (["jake"], "ws text", "tsar_ws"))
        self.assertEqual(self.sent, ["ws text"])
        self.assertEqual(self.events(steward_watch.PHONE_EVENT)[0]["meta"]["outcome"], "sent")

    def test_it_stays_quiet_until_the_reading_falls_under_90_percent_and_crosses_again(self):
        self.value = 17 * GIB
        self.go()
        self.value = 15 * GIB                      # under the limit but not under 90% of it
        self.go()
        self.value = 17 * GIB
        self.go()
        self.assertEqual(len(self.sent), 1)
        self.value = 14 * GIB                      # under 14.4 GB: re-armed
        self.go()
        self.value = 17 * GIB
        self.go()
        self.assertEqual(len(self.sent), 2)

    def test_low_free_ram_is_a_breach_and_re_arms_over_110_percent(self):
        self.free = 1 * GIB
        self.go()
        self.free = int(2.1 * GIB)
        self.go()
        self.free = 1 * GIB
        self.go()
        self.assertEqual(self.sent, ["free text"])
        self.free = int(2.3 * GIB)
        self.go()
        self.free = 1 * GIB
        self.go()
        self.assertEqual(self.sent, ["free text", "free text"])

    def test_a_normal_reading_sends_nothing(self):
        self.go()
        self.assertEqual((self.sent, self.events(steward_watch.EVENT)), ([], []))

    def test_a_check_is_not_run_before_it_is_due(self):
        self.go()
        self.value = 17 * GIB
        self.t += 10
        self.watch.pass_()
        self.assertEqual(self.sent, [])

    def test_each_phone_outcome_is_its_own_event_and_nothing_is_retried(self):
        for exc, outcome in ((telegram.TelegramUnpaired("x"), "unpaired"), (telegram.TelegramUnconfirmed("x"), "unconfirmed"),
                             (OSError("down"), "failed")):
            self.setUp()
            self.send_raises, self.value = exc, 17 * GIB
            self.go()
            self.go()
            self.assertEqual([e["meta"]["outcome"] for e in self.events(steward_watch.PHONE_EVENT)], [outcome])
            self.assertEqual(len(self.sent), 1)
            self.tearDown()


class Blind(Rig):
    def test_three_failed_passes_send_one_blind_alert_and_a_good_pass_re_arms_it(self):
        self.boom = RuntimeError("cim down")
        for _ in range(5):
            with self.assertRaises(RuntimeError):
                self.go()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("watch blind", self.sent[0])
        self.boom = None
        self.go()
        self.boom = RuntimeError("cim down")
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                self.go()
        self.assertEqual(len(self.sent), 2)

    def test_two_failures_then_a_good_pass_alert_nothing(self):
        self.boom = RuntimeError("x")
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.go()
        self.boom = None
        self.go()
        self.assertEqual(self.sent, [])

    def test_a_failing_check_does_not_stop_the_other(self):
        bad = Check("disk", lambda: 1 / 0, 300)
        self.watch = Watch([bad, Check("memory", self.measure, 300)], self.log, self.store, "T_arc", self.send, clock=lambda: self.t)
        self.value = 17 * GIB
        with self.assertRaises(RuntimeError):
            self.go()
        self.assertEqual(self.sent, ["ws text"])


class ProbeAndRead(Rig):
    def test_the_probe_sends_one_tagged_alert_even_when_nothing_is_high(self):
        got = self.watch.probe()
        self.assertEqual(got["key"], "tsar_ws")
        self.assertEqual(self.sent, ["PROBE: ws text"])
        self.assertEqual(self.events(steward_watch.EVENT)[0]["meta"]["key"], "probe")

    def disk_watch_rig(self):
        """memory first, then a disk check whose readings are a growth, a drive and two sizes (the largest is the repo)."""
        disk = lambda: [Reading("disk:a:growth", 12 * GIB, 10 * GIB, "growth text"),
                        Reading("disk:small:size", 2 * GIB, 50 * GIB, "small text"),
                        Reading("disk:big:size", 40 * GIB, 50 * GIB, "big: 40.0 GB (top: _scratch 30.0 GB)"),
                        Reading("disk:drive:C:", 9 * GIB, 50 * GIB, "drive text", below=True)]
        self.watch = Watch([Check("memory", self.measure, 300), Check("disk", disk, 3600, disk_watch.probe_pick)],
                           self.log, self.store, "T_arc", self.send, clock=lambda: self.t)

    def test_a_disk_probe_is_one_tagged_alert_from_the_largest_size_reading(self):
        self.disk_watch_rig()
        got = self.watch.probe("disk")
        self.assertEqual(got["key"], "disk:big:size")
        self.assertEqual(self.sent, ["PROBE: big: 40.0 GB (top: _scratch 30.0 GB)"])
        self.assertEqual(len(self.events(steward_watch.EVENT)), 1)
        self.assertEqual((self.watch.active, self.watch.last), (set(), {}))        # no crossing or episode state

    def test_the_memory_probe_is_still_the_default_and_a_named_memory_probe_matches_it(self):
        self.disk_watch_rig()
        self.assertEqual(self.watch.probe()["key"], "tsar_ws")
        self.assertEqual(self.watch.probe("memory")["key"], "tsar_ws")
        self.assertEqual(self.sent, ["PROBE: ws text"] * 2)

    def test_an_unknown_check_is_refused_before_anything_runs_or_is_sent(self):
        self.disk_watch_rig()
        for bad in ("nope", "", "Disk"):
            with self.assertRaises(ValueError):
                self.watch.probe(bad)
        self.assertEqual((self.sent, self.events(steward_watch.EVENT)), ([], []))

    def test_the_tool_binds_check_to_probe_and_a_name(self):
        from room import mcp
        self.disk_watch_rig()
        fake = types.SimpleNamespace(watch=self.watch, _steward_gate=lambda who, tool: None)
        call = lambda a: mcp.Room._resource_watch(fake, "stew", a)
        self.assertEqual(call({"probe": True, "check": "disk"})["probed"]["key"], "disk:big:size")
        self.assertEqual(call({"probe": True})["probed"]["key"], "tsar_ws")
        for bad in ({"check": "disk"}, {"probe": True, "check": "nope"}, {"probe": True, "check": 3}, {"probe": False, "check": "disk"},
                    {"probe": True, "check": None}, {"probe": False, "check": None}, {"check": None}):
            with self.assertRaises(mcp.ToolError):
                call(bad)
        self.assertEqual(len(self.sent), 2)                                       # only the two good probes sent

    def test_a_routine_read_and_a_pass_never_send_a_probe_and_a_read_changes_no_state(self):
        self.value = 17 * GIB
        out = self.watch.readings()
        self.assertEqual((self.sent, self.watch.active), ([], set()))
        self.assertEqual(out["memory"][0]["key"], "tsar_ws")
        self.go()
        self.assertTrue(all(not t.startswith("PROBE") for t in self.sent))


CHAIR_CMD = "claude.EXE --session-id ab -n ENGI2-cc.g56.tsar --model x"


def row(pid, name, cmd, ws=GIB, ppid=0, created=100):
    return {"pid": pid, "ppid": ppid, "name": name, "cmd": cmd, "ws": ws, "created": created}


class MemoryCheck(unittest.TestCase):
    ROWS = [row(1, "python.exe", '"python.exe"  -u -m room --room tsar', 2 * GIB),
            row(2, "python.exe", '"python.exe" -m room.host'),
            row(3, "claude.exe", CHAIR_CMD),
            row(4, "claude.exe", "claude.EXE --resume ab", 3 * GIB),                    # The owner's own
            row(5, "chrome.exe", 'chrome.exe --headless=new --user-data-dir="C:\\p\\tsar\\_scratch\\wt\\x\\prof"'),
            row(6, "brave.exe", "brave.exe", 4 * GIB),
            row(7, "codex.exe", "D:\\Programs\\codex-room\\0.164.0\\codex.exe app-server --stdio"),
            row(8, "x.exe", None)]

    def test_the_total_counts_marked_processes_only_and_the_text_names_the_top_five_of_all(self):
        run = steward_watch.memory_check(lambda: self.ROWS, lambda: 5 * GIB, lambda: (CEIL, FLOOR))
        ws, free = run()
        self.assertEqual((ws.key, ws.value, ws.below), ("tsar_ws", 6 * GIB, False))     # pids 1, 2, 3, 5, 7
        self.assertEqual((free.key, free.value, free.threshold, free.below), ("free_ram", 5 * GIB, FLOOR, True))
        self.assertIn("brave.exe 4.0 GB (pid 6, not TSaR)", ws.text)
        self.assertIn("claude.exe 3.0 GB (pid 4, not TSaR)", ws.text)
        self.assertEqual(ws.text.count("pid"), 5)

    def test_the_markers_name_the_host_and_the_chairs_and_leave_the_owners_apps_out(self):
        self.assertTrue(steward_watch.is_tsar('"python.exe" -m room.host'))
        self.assertFalse(steward_watch.is_tsar("claude.EXE --resume ab"))
        self.assertFalse(steward_watch.is_tsar(None))

    def test_a_process_under_the_moved_room_home_counts_and_the_old_tsar_room_path_does_not(self):
        chair = '"claude.exe" --settings C:\\Users\\someone\\AppData\\Local\\tsar\\rooms\\tsar\\chairs\\orch\\g159\\settings.json'
        self.assertTrue(steward_watch.is_tsar(chair))
        self.assertFalse(steward_watch.is_tsar('"x.exe" C:\\other\\tsar-room\\state'))

    def test_the_frames_webview_counts_and_other_apps_webviews_do_not(self):
        frame = ('"msedgewebview2.exe" --embedded-browser-webview=1 --webview-exe-name=pythonw.exe '
                 '--user-data-dir="C:\\Users\\someone\\AppData\\Local\\tsar\\frame\\webview\\EBWebView"')
        zoom = '"msedgewebview2.exe" --webview-exe-name=Zoom.exe --user-data-dir="C:\\Users\\someone\\AppData\\Local\\Zoom\\EBWebView"'
        self.assertTrue(steward_watch.is_tsar(frame))
        self.assertFalse(steward_watch.is_tsar(zoom))


class Owned(unittest.TestCase):
    def test_unmarked_descendants_of_a_chair_are_in_the_total_and_not_called_foreign(self):
        rows = [row(3, "claude.exe", CHAIR_CMD), row(10, "conhost.exe", None, 5 * GIB, ppid=3),
                row(11, "cmd.exe", "cmd /c x", ppid=3), row(12, "pythonw.exe", "pythonw.exe canon_stdio.py", ppid=11)]
        ws, _ = steward_watch.memory_check(lambda: rows, lambda: 5 * GIB, lambda: (CEIL, FLOOR))()
        self.assertEqual(ws.value, 8 * GIB)
        self.assertNotIn("not TSaR", ws.text)

    def test_a_child_older_than_its_parent_is_on_a_reused_pid_and_stays_out_with_its_own_children(self):
        rows = [row(3, "claude.exe", CHAIR_CMD, created=500), row(10, "ngrok.exe", "ngrok", ppid=3, created=100),
                row(11, "conhost.exe", None, ppid=10, created=600)]
        self.assertEqual(steward_watch.owned(rows), {3})

    def test_a_browser_never_inherits_and_a_marked_one_still_counts(self):
        rows = [row(3, "claude.exe", CHAIR_CMD), row(10, "Brave.exe", "brave.exe", ppid=3),
                row(11, "brave.exe", "brave.exe --type=renderer", ppid=10),
                row(12, "chrome.exe", 'chrome.exe --user-data-dir="C:\\p\\tsar\\_scratch\\prof"', ppid=3)]
        self.assertEqual(steward_watch.owned(rows), {3, 12})

    def test_an_unknown_creation_time_on_either_side_blocks_inheritance_only(self):
        rows = [row(3, "claude.exe", CHAIR_CMD, created=None), row(10, "conhost.exe", None, ppid=3),
                row(4, "claude.exe", CHAIR_CMD), row(11, "conhost.exe", None, ppid=4, created=None)]
        self.assertEqual(steward_watch.owned(rows), {3, 4})

    def test_the_owners_own_claude_and_its_children_stay_out(self):
        rows = [row(4, "claude.exe", "claude.EXE --resume ab"), row(10, "conhost.exe", None, ppid=4)]
        self.assertEqual(steward_watch.owned(rows), set())

    def test_the_read_carries_parent_and_creation_time_takes_a_lone_object_and_drops_a_row_with_no_working_set(self):
        full = {"ProcessId": 10, "ParentProcessId": 3, "Name": "conhost.exe", "CommandLine": None, "WorkingSetSize": 7, "Created": 100}
        with mock.patch.object(steward_watch.chrome_sweep, "_ps", return_value=json.dumps(full)):
            self.assertEqual(steward_watch.processes(), [row(10, "conhost.exe", None, 7, ppid=3)])
        with mock.patch.object(steward_watch.chrome_sweep, "_ps", return_value=json.dumps([{**full, "WorkingSetSize": None}])):
            self.assertEqual(steward_watch.processes(), [])


class Receipt(Rig):
    def test_each_scheduled_pass_leaves_its_time_and_result_and_a_quiet_one_sends_nothing(self):
        self.watch = Watch([Check("memory", self.measure, 300)], self.log, self.store, "T_arc", self.send,
                           clock=lambda: self.t, wall=lambda: 1000 + self.t)
        self.assertEqual(self.watch.last, {})
        self.go()
        self.assertEqual(self.watch.last, {"memory": {"at": 1300, "result": "ok"}})
        self.boom = ValueError("cim down")
        with self.assertRaises(RuntimeError):
            self.go()
        self.assertEqual(self.watch.last, {"memory": {"at": 1600, "result": "failed: ValueError: cim down"}})
        self.assertEqual((self.sent, self.events(steward_watch.EVENT)), ([], []))

    def test_a_scheduled_pass_caches_its_numbers_without_the_text_and_a_failed_pass_keeps_the_old_ones(self):
        self.watch = Watch([Check("memory", self.measure, 300)], self.log, self.store, "T_arc", self.send,
                           clock=lambda: self.t, wall=lambda: 1000 + self.t)
        self.assertEqual(self.watch.sampled(), {})
        self.go()
        good = {"at": 1300, "status": "ok", "readings": [{"key": "tsar_ws", "value": 1 * GIB, "threshold": CEIL, "below": False},
                                                          {"key": "free_ram", "value": 8 * GIB, "threshold": FLOOR, "below": True}]}
        self.assertEqual(self.watch.sampled(), {"memory": good})
        self.boom = ValueError("cim down")
        with self.assertRaises(RuntimeError):
            self.go()
        self.assertEqual(self.watch.sampled(), {"memory": dict(good, status="failed", failed_at=1600)})
        self.boom = None
        self.go()
        self.assertEqual(self.watch.sampled(), {"memory": dict(good, at=1900)})

    def test_a_check_that_has_never_passed_is_failed_with_no_readings_not_zero(self):
        self.boom = ValueError("cim down")
        with self.assertRaises(RuntimeError):
            self.go()
        (sample,) = self.watch.sampled().values()
        self.assertEqual((sample["at"], sample["status"], sample["readings"]), (None, "failed", []))

    def test_the_cache_is_a_copy_and_a_read_probe_or_the_cache_never_runs_a_check(self):
        self.go()
        self.watch.sampled()["memory"]["readings"].clear()
        self.assertEqual(len(self.watch.sampled()["memory"]["readings"]), 2)
        self.boom = AssertionError("ran")
        self.watch.sampled()                                # raises nothing: it runs no check

    def test_a_read_and_a_probe_do_not_touch_the_receipt(self):
        self.go()
        before = dict(self.watch.last)
        self.watch.readings()
        self.watch.probe()
        self.assertEqual(self.watch.last, before)


if __name__ == "__main__":
    unittest.main()
