"""G54 / orch#213: the Steward restart helper. The task script, the health read and the Controller's runner are injected, so nothing here
touches the real Steward, its tasks or port 8780, and the receipt lives in a throwaway LOCALAPPDATA.

    python -m unittest room.tests.test_switchboard_restart
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import switchboard_ctl as ctl, switchboard_restart as restart
from room.tests.test_switchboard_ctl import OLD, SHA, Runner, Target, up


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict("os.environ", {"LOCALAPPDATA": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, **fields):
        restart._write({"op_id": "o1", "state": "accepted", "accepted_at": 1.0, "ts": 1.0, "old_boot_id": "b0", **fields})


class Launch(Base):
    def test_a_running_helper_refuses_by_name_and_writes_nothing(self):
        calls = []
        runner = lambda script, action, root: calls.append(action) or {"running": True}
        with self.assertRaises(restart.Busy):
            restart.launch("b0", version=pathlib.Path("x") / SHA, runner=runner)
        self.assertEqual((calls, restart.read_receipt()), (["helper_state"], None))

    def test_the_receipt_is_accepted_before_the_helper_starts_and_names_the_boot_seen(self):
        seen = []

        def runner(script, action, root):
            seen.append((action, pathlib.Path(script).name, str(root), (restart.read_receipt() or {}).get("state")))
            return {"running": False}
        out = restart.launch("b0", version=pathlib.Path("app") / SHA, runner=runner)
        self.assertEqual(seen, [("helper_state", ctl.SCRIPT, "app", None), ("launch_restart", ctl.SCRIPT, "app", "accepted")])
        receipt = restart.read_receipt()
        self.assertEqual((receipt["op_id"], receipt["state"], receipt["old_boot_id"]), (out["op_id"], "accepted", "b0"))

    def test_a_launch_the_scheduler_refuses_is_a_failed_receipt_and_the_error_is_raised(self):
        def runner(script, action, root):
            if action == "launch_restart":
                raise ctl.SwitchboardError("launch_restart: the Scheduler did not start TSaRSwitchboardRestart")
            return {"running": False}
        with self.assertRaisesRegex(ctl.SwitchboardError, "did not start"):
            restart.launch("b0", version=pathlib.Path("app") / SHA, runner=runner)
        receipt = restart.read_receipt()
        self.assertEqual((receipt["state"], receipt["phase"]), ("failed", "not_started"))
        self.assertIn("did not start", receipt["error"])

    def test_a_checkout_is_no_runtime_to_restart(self):
        with mock.patch.object(restart, "__file__", str(pathlib.Path("C:/checkout/room/switchboard_restart.py"))):
            with self.assertRaisesRegex(restart.RestartError, "not an installed version directory"):
                restart.installed_version()


class Run(Base):
    def go(self, runner, healths, **receipt):
        t = Target(self)
        self.write(**receipt)
        reads = iter(healths)
        return ctl.Controller(t.root, runner=runner, health=lambda: next(reads)), t

    def run_it(self, c, t):
        return restart.run(version=t.version, controller=c, sleep=lambda _: None)

    def test_no_accepted_receipt_is_nothing_to_run(self):
        t = Target(self)
        with self.assertRaisesRegex(restart.RestartError, "no accepted Steward restart"):
            restart.run(version=t.version, controller=object(), sleep=lambda _: None)
        self.write(state="running")
        with self.assertRaisesRegex(restart.RestartError, "no accepted Steward restart"):
            restart.run(version=t.version, controller=object(), sleep=lambda _: None)

    def test_a_restart_of_a_steward_already_on_the_selected_version_stops_ensures_starts_and_records_the_new_boot(self):
        runner = Runner(shape="stable")
        c, t = self.go(runner, [up(SHA, "b0"), up(SHA, "b1")])
        self.assertEqual(self.run_it(c, t)["boot_id"], "b1")
        self.assertEqual([a for _, a, _ in runner.calls], ["status", "stop", "ensure", "start", "status"])
        receipt = restart.read_receipt()
        self.assertEqual((receipt["state"], receipt["boot_id"], receipt["old_boot_id"], receipt["code_ref"]), ("ok", "b1", "b0", SHA))

    def test_a_stopped_steward_takes_the_start_path(self):
        runner = Runner()
        c, t = self.go(runner, [None, up(SHA, "b1")], old_boot_id=None)
        self.run_it(c, t)
        self.assertEqual([a for _, a, _ in runner.calls], ["ensure", "start", "status"])
        self.assertEqual(restart.read_receipt()["state"], "ok")

    def test_a_failure_after_the_stop_starts_it_again_and_the_receipt_says_so(self):
        runner = Runner(shape="stable", fail_on="ensure")      # stop succeeds, ensure fails
        c, t = self.go(runner, [up(SHA, "b0"), None])
        with self.assertRaisesRegex(ctl.SwitchboardError, "failed at ensure"):
            self.run_it(c, t)
        self.assertEqual([a for _, a, _ in runner.calls], ["status", "stop", "ensure", "start"])      # stop, then start: the script's start re-enables the task
        receipt = restart.read_receipt()
        self.assertEqual((receipt["state"], receipt["phase"], receipt["restored"]), ("failed", "move", True))
        self.assertIn("failed at ensure", receipt["error"])

    def test_a_start_that_also_fails_is_restored_false_with_its_reason(self):
        class Both(Runner):
            def __call__(self, script, action, root):
                if action == "start":
                    self.calls.append((pathlib.Path(script).name, action, str(root)))
                    raise ctl.SwitchboardError("start: no listener")
                return super().__call__(script, action, root)
        c, t = self.go(Both(shape="stable", fail_on="ensure"), [up(SHA, "b0"), None])
        with self.assertRaises(ctl.SwitchboardError):
            self.run_it(c, t)
        receipt = restart.read_receipt()
        self.assertEqual((receipt["state"], receipt["restored"]), ("failed", False))
        self.assertIn("no listener", receipt["restore_error"])

    def test_a_preflight_refusal_touched_nothing_so_nothing_is_restored(self):
        runner = Runner(shape="other")
        c, t = self.go(runner, [up(SHA, "b0")])
        with self.assertRaises(ctl.SwitchboardError):
            self.run_it(c, t)
        self.assertEqual([a for _, a, _ in runner.calls], ["status"])
        receipt = restart.read_receipt()
        self.assertEqual((receipt["state"], receipt["phase"]), ("failed", "preflight"))
        self.assertNotIn("restored", receipt)

    def test_a_receipt_replaced_during_the_flush_is_superseded_and_left_alone(self):
        t = Target(self)
        self.write()
        with self.assertRaisesRegex(restart.RestartError, "superseded"):
            restart.run(version=t.version, controller=object(), sleep=lambda _: restart._write({"op_id": "o2", "state": "accepted", "ts": 2.0}))
        self.assertEqual(restart.read_receipt()["op_id"], "o2")


class Cli(Base):
    def test_the_helper_only_runs_for_the_steward_receipt_file(self):
        with self.assertRaises(SystemExit) as caught, mock.patch("sys.stderr"):
            restart.main(["run", "--receipt-file", "C:/elsewhere/restart.json"])
        self.assertEqual(caught.exception.code, 2)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            restart.main(["launch", "--receipt-file", str(restart.receipt_path())])

    def test_launch_prints_the_operation(self):
        with mock.patch.object(restart, "launch", return_value={"op_id": "o9"}), mock.patch("builtins.print") as shown:
            self.assertEqual(restart.main(["launch"]), 0)
        shown.assert_called_once_with(json.dumps({"op_id": "o9"}))


if __name__ == "__main__":
    unittest.main()
