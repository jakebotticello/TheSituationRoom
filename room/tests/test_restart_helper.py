"""oc#256: the Restart helper's receipt, its one-operation guard and its worker.

    python -m unittest room.tests.test_restart_helper
"""
import json
import pathlib
import tempfile
import time
import unittest
from unittest import mock

from room import room_tasks
from room.room_tasks import RoomTaskError

NEW = {"id": "alpha", "up": True, "boot_id": "new", "old_boot_id": "old", "pid": 456}
STOPPED = "restart alpha +9.0s: zero room daemons confirmed; waiting for task idle\nthe room did not answer"


class Helper(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = pathlib.Path(folder.name) / "restart.json"
        patch = mock.patch("room.room_tasks.receipt_path", return_value=self.path)
        patch.start()
        self.addCleanup(patch.stop)
        # P55-9: launch_restart reads the room's registry row for its park marker before any side effect; room alpha's home here holds none
        patch = mock.patch("room.room_tasks.registry.get", lambda room_id: {"id": room_id, "port": 8791, "room_home": folder.name})
        patch.start()
        self.addCleanup(patch.stop)

    def put(self, **fields):
        self.path.write_text(json.dumps(dict({"op_id": "op1", "room_id": "alpha", "ts": time.time()}, **fields)))

    def receipt(self):
        return json.loads(self.path.read_text())


class Launch(Helper):
    def test_activation_sha_and_op_survive_independent_accepted_to_terminal_worker(self):
        selected = "a" * 40
        seen = []
        def run(action, room_id):
            if action == "launch_restart":
                seen.append(self.receipt())
            return dict(NEW, code_ref=selected)
        with mock.patch.object(room_tasks, "_run", side_effect=run):
            accepted = room_tasks.launch_restart("alpha", expected_sha=selected)
        self.assertEqual(seen[0]["expected_sha"], selected)
        self.assertEqual(seen[0]["op_id"], accepted["op_id"])
        self.assertEqual(seen[0]["state"], "accepted")
        with mock.patch.object(room_tasks, "_run", side_effect=run):
            room_tasks.run_restart("alpha", sleep=lambda _: None)
        terminal = self.receipt()
        self.assertEqual((terminal["state"], terminal["expected_sha"], terminal["code_ref"], terminal["op_id"]),
                         ("ok", selected, selected, accepted["op_id"]))

    def test_activation_preflight_refuses_fresh_receipt_before_any_task_probe(self):
        self.put(state="accepted")
        before = self.path.read_bytes()
        with mock.patch.object(room_tasks, "_run") as run:
            with self.assertRaisesRegex(RoomTaskError, "is restarting"):
                room_tasks.activation_preflight("alpha")
        run.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)

    def test_activation_preflight_checks_the_echo_and_never_launches(self):
        for runtime in ("checkout", None, "installed"):
            with self.subTest(runtime=runtime), mock.patch.object(room_tasks, "_run", return_value={"runtime": runtime}) as run:
                if runtime == "installed":
                    self.assertEqual(room_tasks.activation_preflight("alpha"), {"runtime": "installed"})
                else:
                    with self.assertRaisesRegex(RoomTaskError, "not the installed action"):
                        room_tasks.activation_preflight("alpha")
                run.assert_called_once_with("activation_preflight", "alpha")
                self.assertFalse(self.path.exists())

    def test_activation_launch_failure_retains_sha_and_names_its_operation(self):
        def run(action, room_id):
            if action == "launch_restart":
                raise OSError("Scheduler gone")
            return {"running": False}
        with mock.patch.object(room_tasks, "_run", side_effect=run), self.assertRaises(RoomTaskError) as error:
            room_tasks.launch_restart("alpha", expected_sha="a" * 40)
        receipt = self.receipt()
        self.assertEqual((receipt["expected_sha"], receipt["state"]), ("a" * 40, "failed"))
        self.assertIn(receipt["op_id"], str(error.exception))
        self.assertIn("Scheduler gone", receipt["error"])

    def test_accepted_receipt_is_on_disk_before_the_scheduler_is_asked(self):
        seen = []
        with mock.patch("room.room_tasks._run") as run:
            run.side_effect = lambda action, room_id: seen.append((action, self.path.exists() and self.receipt()["state"])) or {"id": "alpha"}
            launched = room_tasks.launch_restart("alpha")
        self.assertEqual(seen, [("helper_state", False), ("launch_restart", "accepted")])
        self.assertEqual(self.receipt()["op_id"], launched["op_id"])
        self.assertEqual(self.receipt()["accepted_at"], self.receipt()["ts"])

    def test_a_launch_failure_is_recorded_and_does_not_block_the_next_try(self):
        def run(action, room_id):
            if action == "launch_restart" and fail:
                raise RoomTaskError("the Scheduler did not start it")
            return {"id": "alpha", "running": False}
        fail = True
        with mock.patch("room.room_tasks._run", side_effect=run):
            with self.assertRaises(RoomTaskError):
                room_tasks.launch_restart("alpha")
            self.assertEqual((self.receipt()["state"], self.receipt()["phase"]), ("failed", "not_started"))
            fail = False
            room_tasks.launch_restart("alpha")
            self.assertEqual(self.receipt()["state"], "accepted")

    def test_a_running_helper_refuses_before_any_receipt_changes(self):
        self.put(state="running", ts=time.time() - room_tasks.FRESH_S - 10)          # aged out, but its helper is still Running
        before = self.path.read_text()
        with mock.patch("room.room_tasks._run", return_value={"id": "alpha", "running": True}) as run:
            with self.assertRaisesRegex(RoomTaskError, "already running"):
                room_tasks.launch_restart("alpha")
        self.assertEqual(self.path.read_text(), before)
        run.assert_called_once_with("helper_state", "alpha")

    def test_accepted_at_survives_every_later_step(self):
        self.put(state="accepted", accepted_at=111.0)
        room_tasks._step("alpha", "op1", state="running")
        self.assertEqual((self.receipt()["accepted_at"], self.receipt()["state"]), (111.0, "running"))
        self.assertGreater(self.receipt()["ts"], 111.0)

    def test_a_launch_failure_never_overwrites_a_helper_that_is_already_running(self):
        def run(action, room_id):
            if action == "launch_restart":
                self.put(state="running", op_id=self.receipt()["op_id"])      # the Scheduler was slow, the helper got in first
                raise RoomTaskError("the task did not reach Running in 5s")
            return {"id": "alpha", "running": False}
        with mock.patch("room.room_tasks._run", side_effect=run), self.assertRaises(RoomTaskError):
            room_tasks.launch_restart("alpha")
        self.assertEqual(self.receipt()["state"], "running")

    def test_any_launch_exception_is_recorded_not_left_accepted(self):
        def run(action, room_id):
            if action == "launch_restart":
                raise OSError("powershell.exe vanished")
            return {"id": "alpha", "running": False}
        with mock.patch("room.room_tasks._run", side_effect=run), self.assertRaises(OSError):
            room_tasks.launch_restart("alpha")
        self.assertEqual((self.receipt()["state"], self.receipt()["phase"]), ("failed", "not_started"))

    def test_a_step_that_expects_another_state_writes_nothing(self):
        self.put(state="failed")
        before = self.path.read_text()
        self.assertFalse(room_tasks._step("alpha", "op1", expect=("accepted",), state="running"))
        self.assertEqual(self.path.read_text(), before)
        self.assertTrue(room_tasks._step("alpha", "op1", expect=("failed", "ok"), state="ok"))

    def test_the_fresh_window_covers_the_helpers_worst_case(self):
        self.assertGreaterEqual(room_tasks.FRESH_S, room_tasks.FLUSH_S + room_tasks.RESTART_TIMEOUT_S
                                + room_tasks.STATUS_TIMEOUT_S)

    def test_accepted_and_running_both_count_as_in_flight_until_stale_or_done(self):
        for state, age, blocked in (("accepted", 0, True), ("running", 0, True), ("accepted", room_tasks.FRESH_S + 10, False),
                                    ("failed", 0, False), ("ok", 0, False)):
            with self.subTest(state=state, age=age), mock.patch("room.room_tasks._run") as run:
                self.put(state=state, ts=time.time() - age)
                if blocked:
                    with self.assertRaisesRegex(RoomTaskError, "is restarting"):
                        room_tasks.launch_restart("alpha")
                    run.assert_not_called()
                else:
                    run.return_value = {"id": "alpha", "running": False}
                    room_tasks.launch_restart("alpha")
                    self.assertEqual([c.args[0] for c in run.call_args_list], ["helper_state", "launch_restart"])

    def test_the_lock_refuses_a_second_operation_inside_the_first(self):
        with room_tasks.exclusive("alpha"):
            with self.assertRaisesRegex(RoomTaskError, "operation in flight"):
                with room_tasks.exclusive("alpha"):
                    pass
            with room_tasks.exclusive("beta"):
                pass
        with room_tasks.exclusive("alpha"):
            pass


class Worker(Helper):
    def run_worker(self, run, status_up=False):
        with mock.patch("room.room_tasks._run", side_effect=run), \
             mock.patch("room.room_tasks.status", return_value={"up": status_up}):
            return room_tasks.run_restart("alpha", sleep=lambda s: self.slept.append((s, self.receipt()["state"])))

    def setUp(self):
        super().setUp()
        self.slept = []
        self.put(state="accepted")

    def test_it_waits_for_the_flush_before_anything_and_ends_ok_on_a_new_boot(self):
        self.run_worker(lambda action, room_id: NEW)
        self.assertEqual(self.slept, [(room_tasks.FLUSH_S, "accepted")])
        done = self.receipt()
        self.assertEqual((done["state"], done["boot_id"], done["old_boot_id"], done["op_id"]), ("ok", "new", "old", "op1"))

    def test_activation_wrong_room_old_boot_or_running_ref_cannot_complete(self):
        for result in (dict(NEW, id="beta", code_ref="a" * 40), dict(NEW, boot_id="old", code_ref="a" * 40),
                       dict(NEW, code_ref="b" * 40), dict(NEW, code_ref=None)):
            with self.subTest(result=result):
                self.put(state="accepted", expected_sha="a" * 40)
                with self.assertRaises(RoomTaskError):
                    self.run_worker(lambda action, room_id: result, status_up=True)
                receipt = self.receipt()
                self.assertEqual((receipt["state"], receipt["phase"], receipt["expected_sha"]), ("failed", "up", "a" * 40))
                self.assertIn("error", receipt)

    def test_a_receipt_for_another_room_cannot_restart_this_one(self):
        self.put(state="accepted", room_id="beta", expected_sha="a" * 40)
        before = self.path.read_bytes()
        with mock.patch.object(room_tasks, "_run") as run, self.assertRaisesRegex(RoomTaskError, "names room"):
            room_tasks.run_restart("alpha", sleep=lambda _: None)
        run.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_failure_after_the_stop_says_stopped(self):
        with self.assertRaises(RoomTaskError):
            self.run_worker(mock.Mock(side_effect=RoomTaskError(STOPPED)))
        self.assertEqual((self.receipt()["state"], self.receipt()["phase"]), ("failed", "stopped"))

    def test_an_unproved_stop_is_unknown_never_a_claim_about_the_room(self):
        # the kill may have happened before the stop report, so a silent tail with a dark room proves nothing
        for status_up, expected in ((False, "unknown"), (True, "up")):
            with self.subTest(status_up=status_up):
                self.put(state="accepted")
                with self.assertRaises(RoomTaskError):
                    self.run_worker(mock.Mock(side_effect=RoomTaskError("killed pid 123")), status_up)
                self.assertEqual(self.receipt()["phase"], expected)

    def test_an_unreadable_status_probe_is_unknown_even_after_the_stop_report(self):
        with mock.patch("room.room_tasks._run", side_effect=RoomTaskError(STOPPED)), \
             mock.patch("room.room_tasks.status", side_effect=RoomTaskError("powershell failed")):
            with self.assertRaises(RoomTaskError):
                room_tasks.run_restart("alpha", sleep=lambda s: None)
        self.assertEqual(self.receipt()["phase"], "unknown")

    def test_the_same_boot_or_no_boot_is_a_failure_not_an_ok(self):
        for result in (dict(NEW, boot_id="old"), dict(NEW, boot_id=""), dict(NEW, up=False)):
            with self.subTest(result=result):
                self.put(state="accepted")
                with self.assertRaises(RoomTaskError):
                    self.run_worker(lambda action, room_id: result)
                self.assertEqual(self.receipt()["state"], "failed")

    def test_a_down_room_restart_needs_a_boot_but_no_old_one(self):
        self.run_worker(lambda action, room_id: dict(NEW, old_boot_id=None))
        self.assertEqual(self.receipt()["state"], "ok")

    def test_a_superseded_worker_kills_nothing_and_writes_nothing(self):
        run = mock.Mock()
        def replace(seconds):
            self.put(op_id="op2", state="accepted")
        with mock.patch("room.room_tasks._run", run), self.assertRaisesRegex(RoomTaskError, "superseded"):
            room_tasks.run_restart("alpha", sleep=replace)
        run.assert_not_called()
        self.assertEqual((self.receipt()["op_id"], self.receipt()["state"]), ("op2", "accepted"))

    def test_a_launcher_failure_during_the_flush_wins_and_nothing_restarts(self):
        # the slow-Scheduler case: the launcher wrote failed/not_started while the helper slept (a same-op write
        # landing between the helper's read and write is a residual, not claimed here)
        run = mock.Mock()
        def launcher_gave_up(seconds):
            self.put(state="failed", phase="not_started")
        with mock.patch("room.room_tasks._run", run), self.assertRaisesRegex(RoomTaskError, "superseded"):
            room_tasks.run_restart("alpha", sleep=launcher_gave_up)
        run.assert_not_called()
        self.assertEqual((self.receipt()["state"], self.receipt()["phase"]), ("failed", "not_started"))

    def test_it_refuses_a_stale_accepted_receipt_and_leaves_it_as_it_is(self):
        for ages_during_flush in (False, True):                  # True: fresh when read, stale by the accepted->running step
            with self.subTest(ages_during_flush=ages_during_flush):
                self.put(state="accepted", ts=time.time() - room_tasks.FRESH_S + (0.3 if ages_during_flush else -10))
                run = mock.Mock()
                with mock.patch("room.room_tasks._run", run), self.assertRaisesRegex(RoomTaskError, "stale"):
                    room_tasks.run_restart("alpha", sleep=lambda s: time.sleep(0.6 if ages_during_flush else 0))
                run.assert_not_called()
                self.assertEqual(self.receipt()["state"], "accepted")

    def test_an_oserror_in_the_restart_and_in_the_probe_still_writes_failed_unknown(self):
        with mock.patch("room.room_tasks._run", side_effect=OSError("restart gone")), \
             mock.patch("room.room_tasks.status", side_effect=OSError("status gone")):
            with self.assertRaisesRegex(OSError, "restart gone"):
                room_tasks.run_restart("alpha", sleep=lambda s: None)
        self.assertEqual((self.receipt()["state"], self.receipt()["phase"]), ("failed", "unknown"))
        self.assertIn("restart gone", self.receipt()["error"])

    def test_it_refuses_a_receipt_that_was_not_accepted(self):
        self.put(state="ok")
        with self.assertRaisesRegex(RoomTaskError, "no accepted restart"):
            room_tasks.run_restart("alpha", sleep=lambda s: None)


class Launchers(unittest.TestCase):
    def test_the_installed_helper_launcher_follows_the_pointer_and_never_a_checkout(self):
        source = pathlib.Path(room_tasks.__file__).with_name("restart_room.vbs").read_text(encoding="utf-8")
        for needle in ('"\\current.txt"', "INSTALLED_REF", "shell.CurrentDirectory = versionDir", "room.room_tasks restart", "--status-file",
                       '"\\python.txt"'):
            self.assertIn(needle, source)
        self.assertNotIn("Program Files\\Python", source)           # P49-18: the interpreter is python.txt, never a literal
        self.assertNotIn("restart_hidden", source)


if __name__ == "__main__":
    unittest.main()
