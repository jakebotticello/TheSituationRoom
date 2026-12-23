"""P21-63 / orch#60: room.switchboard_ctl decides, read-only, whether a running Steward moves, then moves it and verifies. The task
script and the health read are injected, so nothing here touches the real Steward, its task or port 8780.

    python -m unittest room.tests.test_switchboard_ctl
"""
import json
import pathlib
import re
import subprocess
import tempfile
import unittest
import urllib.error
from unittest import mock

from room import switchboard_ctl as ctl

SHA, OLD = "a" * 40, "b" * 40


def up(version, boot="b0"):
    return {"service": ctl.SERVICE, "version": version, "boot_id": boot}


def host_up(version, boot="b0", steward=None):
    """A running room.host's health: the switchboard plus its components (P23-2)."""
    return {**up(version, boot), "components": {"switchboard": {"state": "up"},
                                                "steward": steward or {"state": "up", "port": 8781, "boot_id": "s0", "reason": None}}}


class Target:
    """A throwaway installed version dir, with or without the stable launcher and the new script."""

    def __init__(self, test, launcher=True, script=True, current=False):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name) / "app"
        self.version = self.root / SHA
        (self.version / "room").mkdir(parents=True)
        if launcher:                                   # P49-24: the exe launcher's source is the marker that a version's scripts accept the exe
            (self.version / "room" / "launcher_src").mkdir()
            (self.version / "room" / ctl.EXE_SOURCE).write_text("x")
        if script:
            (self.version / "room" / ctl.SCRIPT).write_text("x")
        self.current = self.root / OLD / "room" / ctl.SCRIPT     # the running host's own version's script
        if current:
            self.current.parent.mkdir(parents=True)
            self.current.write_text("x")


class Runner:
    def __init__(self, shape="old", fail_on=None, after_ensure="stable", **status):
        self.shape, self.fail_on, self.after_ensure, self.calls, self.scripts = shape, fail_on, after_ensure, [], []
        self.status = {"up": True, "occupied": True, "error": None, "entry": "switchboard", **status}

    def __call__(self, script, action, root):
        self.calls.append((pathlib.Path(script).name, action, str(root)))
        self.scripts.append(pathlib.Path(script))
        if action == self.fail_on:
            raise ctl.SwitchboardError(f"{action}: boom")
        if action == "ensure":
            self.shape = self.after_ensure
        return {**self.status, "action_shape": self.shape}


class Preflight(unittest.TestCase):
    def controller(self, health, runner=None, **kw):
        t = Target(self, **kw)
        self.runner = runner or Runner()
        return ctl.Controller(t.root, runner=self.runner, health=lambda: health), t

    def test_a_stopped_steward_stays_stopped_whatever_the_target_carries_and_runs_nothing(self):
        c, t = self.controller(None, launcher=False, script=False)
        self.assertEqual(c.preflight(t.version, SHA), {"mode": "untouched", "from": None, "boot": None})
        self.assertEqual(self.runner.calls, [])

    def test_a_running_steward_on_another_version_moves(self):
        c, t = self.controller(up(OLD))
        self.assertEqual(c.preflight(t.version, SHA), {"mode": "move", "from": OLD, "boot": "b0"})
        self.assertEqual(self.runner.calls, [(ctl.SCRIPT, "status", str(t.root))])        # read-only: status only

    def test_a_steward_already_on_the_sha_with_the_stable_action_is_current_but_the_old_action_still_moves(self):
        c, t = self.controller(up(SHA), runner=Runner(shape="stable"))
        self.assertEqual(c.preflight(t.version, SHA)["mode"], "current")
        c, t = self.controller(up(SHA), runner=Runner(shape="old"))
        self.assertEqual(c.preflight(t.version, SHA)["mode"], "move")

    def test_a_target_without_the_launcher_or_the_script_is_refused_by_name_before_anything_runs(self):
        for kw in ({"launcher": False}, {"script": False}):
            with self.subTest(kw=kw):
                c, t = self.controller(up(OLD), **kw)
                with self.assertRaisesRegex(ctl.SwitchboardError, f"target {SHA} predates the exe launcher .room/launcher_src/TsarLaunch.cs.; move it by hand"):
                    c.preflight(t.version, SHA)
                self.assertEqual(self.runner.calls, [])

    def test_an_unrecognized_task_action_is_refused(self):
        c, t = self.controller(up(OLD), runner=Runner(shape="other"))
        with self.assertRaisesRegex(ctl.SwitchboardError, "unrecognized action \\(other\\)"):
            c.preflight(t.version, SHA)

    def test_a_status_the_script_would_refuse_is_refused_before_the_flip_whatever_the_action_shape(self):
        """revw 508781: the script's status can say error/not-up (many listeners, a failed pid lookup, a command-line mismatch) while the
        health read looks fine; the stop would refuse later, after publication and the flip, so preflight refuses now."""
        for status in ({"up": False, "occupied": True, "error": "port 8780 has multiple listeners"}, {"up": False, "error": None},
                       {"up": True, "error": "port 8780 listener pid 1 is not the switchboard process"}):
            with self.subTest(status=status):
                c, t = self.controller(up(OLD), runner=Runner(shape="stable", **status))
                with self.assertRaisesRegex(ctl.SwitchboardError, "does not see a healthy switchboard"):
                    c.preflight(t.version, SHA)
                self.assertEqual([a for _, a, _ in self.runner.calls], ["status"])           # nothing mutated

    def test_a_listener_with_no_task_is_a_named_failure_not_the_stopped_no_op(self):
        c, t = self.controller(up(OLD), runner=Runner(shape="missing"))
        with self.assertRaisesRegex(ctl.SwitchboardError, "task does not exist"):
            c.preflight(t.version, SHA)

    def test_start_host_asks_a_stopped_steward_to_start_but_still_refuses_a_target_without_the_launcher(self):
        c, t = self.controller(None)
        self.assertEqual(c.preflight(t.version, SHA, start_host=True), {"mode": "start", "from": None, "boot": None})
        self.assertEqual(self.runner.calls, [])
        c, t = self.controller(None, launcher=False)
        with self.assertRaisesRegex(ctl.SwitchboardError, "predates the exe launcher"):
            c.preflight(t.version, SHA, start_host=True)

    def test_the_exact_wscript_form_is_a_migratable_state_and_the_move_then_demands_the_exe_form(self):
        """P49-24: 'legacy' passes preflight (the target's ensure migrates it), even for a Steward already on the sha."""
        c, t = self.controller(up(SHA), runner=Runner(shape="legacy"))
        self.assertEqual(c.preflight(t.version, SHA)["mode"], "move")
        t = Target(self)
        c = ctl.Controller(t.root, runner=Runner(shape="legacy", after_ensure="legacy"), health=lambda: up(SHA, "b1"))   # right sha, new boot
        with self.assertRaisesRegex(ctl.SwitchboardError, "failed at verify.*task action legacy"):    # still wscript after ensure: not "stable"
            c.move({"mode": "move", "from": OLD, "boot": "b0"}, t.version, SHA)

    def test_forms_reads_the_stewards_and_every_registered_rooms_task_and_helper_by_this_checkouts_scripts(self):
        t = Target(self)
        runner = Runner(task_form="exe", helper_form="wscript")
        rows = {"alpha": {"id": "alpha"}, "tsar": {"id": "tsar"}}
        with mock.patch.object(ctl.registry, "load", return_value=rows), mock.patch.object(
                ctl.room_tasks, "action_forms",
                return_value={"alpha": {"run": "wscript", "helper": "missing"}, "tsar": {"run": "exe", "helper": "exe"}}) as forms:
            got = ctl.Controller(t.root, runner=runner).forms()
        self.assertEqual(got, {"Steward task": "exe", "Steward restart helper": "wscript", "alpha task": "wscript",
                               "alpha restart helper": "missing", "tsar task": "exe", "tsar restart helper": "exe"})
        forms.assert_called_once_with(list(rows.values()))
        self.assertEqual(runner.scripts, [pathlib.Path(ctl.__file__).with_name(ctl.SCRIPT)])   # this checkout's script, not a target's

    def test_forms_treats_a_missing_registry_as_no_rooms_and_any_other_failure_as_a_named_refusal(self):
        t = Target(self)
        with mock.patch.object(ctl.registry, "load", side_effect=ctl.registry.RegistryError("missing")), \
                mock.patch.object(ctl.registry, "PATH", t.root / "rooms.json"), \
                mock.patch.object(ctl.room_tasks, "action_forms", return_value={}) as forms:
            self.assertEqual(set(ctl.Controller(t.root, runner=Runner()).forms()), {"Steward task", "Steward restart helper"})
        forms.assert_called_once_with([])
        (t.root / "rooms.json").write_text("{}")                                             # the file exists but does not validate
        with mock.patch.object(ctl.registry, "load", side_effect=ctl.registry.RegistryError("bad")), \
                mock.patch.object(ctl.registry, "PATH", t.root / "rooms.json"), \
                self.assertRaisesRegex(ctl.SwitchboardError, "action forms: bad"):
            ctl.Controller(t.root, runner=Runner()).forms()
        with mock.patch.object(ctl.registry, "load", return_value={}), \
                mock.patch.object(ctl.room_tasks, "action_forms", side_effect=ctl.room_tasks.RoomTaskError("boom")), \
                self.assertRaisesRegex(ctl.SwitchboardError, "action forms: boom"):
            ctl.Controller(t.root, runner=Runner()).forms()

    def test_start_host_never_turns_an_unhealthy_listener_into_a_bootstrap(self):
        """revw 579886: only a refused port is stopped; anything else answering stays the named failure."""
        def unhealthy():
            raise ctl.SwitchboardError("port 8780 is held by something that is not the switchboard")
        c = ctl.Controller(Target(self).root, runner=Runner(), health=unhealthy)
        with self.assertRaisesRegex(ctl.SwitchboardError, "not the switchboard"):
            c.preflight(Target(self).version, SHA, start_host=True)

    def test_a_running_host_hands_over_to_its_own_versions_script(self):
        c, t = self.controller(host_up(OLD), runner=Runner(entry="host", shape="stable"), current=True)
        self.assertEqual(c.preflight(t.version, SHA), {"mode": "handover", "from": OLD, "boot": "b0",
                                                       "script": str(t.current), "steward_port": 8781})
        self.assertEqual((self.runner.scripts, [a for _, a, _ in self.runner.calls]), ([t.current], ["status"]))

    def test_a_host_on_the_sha_with_the_stable_action_is_current(self):
        c, t = self.controller(host_up(SHA), runner=Runner(entry="host", shape="stable"))
        t.current = t.root / SHA / "room" / ctl.SCRIPT
        self.assertEqual(c.preflight(t.version, SHA)["mode"], "current")

    def test_components_and_the_command_line_must_agree_in_both_directions(self):
        """revw 579710 bound 2: a host is health's components AND entry=host; either without the other refuses before any flip."""
        for health, entry, said in ((host_up(OLD), "switchboard", "reports Steward components but the listener runs room.switchboard"),
                                    (up(OLD), "host", "reports no Steward components but the listener runs room.host")):
            with self.subTest(entry=entry):
                c, t = self.controller(health, runner=Runner(entry=entry, shape="stable"), current=True)
                with self.assertRaisesRegex(ctl.SwitchboardError, said):
                    c.preflight(t.version, SHA)

    def test_a_host_whose_own_script_isnt_installed_or_whose_version_isnt_a_sha_is_refused(self):
        for health in (host_up(OLD), host_up("..\\x"), host_up(None)):
            with self.subTest(version=health["version"]):
                c, t = self.controller(health, runner=Runner(entry="host"))
                with self.assertRaisesRegex(ctl.SwitchboardError, "whose task script is not installed here; not touching it"):
                    c.preflight(t.version, SHA)
                self.assertEqual(self.runner.calls, [])

    def test_a_host_health_without_a_steward_port_is_refused(self):
        c, t = self.controller(host_up(OLD, steward={"state": "up"}), runner=Runner(entry="host", shape="stable"), current=True)
        with self.assertRaisesRegex(ctl.SwitchboardError, "names no Steward port"):
            c.preflight(t.version, SHA)


class Handover(unittest.TestCase):
    PLAN = {"mode": "handover", "from": OLD, "boot": "b0", "steward_port": 8781}

    def go(self, healths, probe=lambda port: None, runner=None):
        """A fake clock that only the paced sleep moves, so the 10 s window costs no real time."""
        t = Target(self, current=True)
        reads, self.runner, self.probed, self.timeouts, self.now = iter(healths), runner or Runner(), [], [], [0.0]

        def probing(port, timeout):
            self.probed.append(port)
            self.timeouts.append(timeout)
            return probe(port)

        def sleep(s):
            self.now[0] += s
        return ctl.Controller(t.root, runner=self.runner, health=lambda: next(reads), probe=probing,
                              clock=lambda: self.now[0], sleep=sleep), t

    def test_the_current_script_stops_the_host_then_both_ports_must_refuse(self):
        c, t = self.go([None])
        self.assertIsNone(c.handover({**self.PLAN, "script": str(t.current)}))
        self.assertEqual((self.runner.scripts, [a for _, a, _ in self.runner.calls], self.probed), ([t.current], ["stop"], [8781]))
        self.assertEqual(self.timeouts, [ctl.PROBE_S], "a probe outlasts Windows' ~2 s refusal of a closed port")

    def test_a_slow_refusal_or_a_closing_port_is_waited_out_and_then_counts_as_free(self):
        """room:585332: a probe that timed out on a port about to refuse read as held and stopped the install."""
        answers = iter([urllib.error.URLError(TimeoutError()), ConnectionResetError(), None])

        def probe(port):
            got = next(answers)
            if isinstance(got, Exception):
                raise got
            return got
        c, t = self.go([None], probe)
        self.assertIsNone(c.handover({**self.PLAN, "script": str(t.current)}))
        self.assertEqual((len(self.probed), self.now[0]), (3, 2 * ctl.PACE_S))

    def test_a_port_that_never_refuses_stops_at_the_deadline_naming_the_last_reason_and_capping_each_probe(self):
        def hangs(port):
            raise urllib.error.URLError(TimeoutError())
        c, t = self.go([None, None], hangs)
        with self.assertRaises(ctl.SwitchboardError) as cm:
            c.handover({**self.PLAN, "script": str(t.current)})
        self.assertIn(f"port 8781 still held (URLError/TimeoutError) after the stop, {ctl.FREE_S:g} s on", str(cm.exception))
        self.assertGreaterEqual(self.now[0], ctl.FREE_S)
        self.assertLess(self.now[0], ctl.FREE_S + 2 * ctl.PACE_S, "bounded: no probing past the window")
        self.assertTrue(all(ctl.PACE_S <= s <= ctl.PROBE_S for s in self.timeouts))
        self.assertLess(self.timeouts[-1], ctl.PROBE_S, "near the deadline a probe gets only the time left")
        self.assertEqual([a for _, a, _ in self.runner.calls], ["stop"], "nothing is started or selected on the failure")

    def test_any_other_mode_does_nothing(self):
        for mode in ("untouched", "start", "current", "move"):
            c, t = self.go([])
            c.handover({"mode": mode, "from": None, "boot": None})
            self.assertEqual((self.runner.calls, self.probed), ([], []))

    def test_a_failed_stop_or_a_port_still_held_selects_nothing_and_names_the_live_state_and_the_recovery(self):
        def raises(port):
            raise OSError("reset")
        cases = (({"healths": [None]}, "stop", "stop: boom; observed stopped"),
                 ({"healths": [up(OLD), up(OLD)]}, None, f"port 8780 still answers after the stop; observed running {OLD}"),
                 ({"healths": [None, None], "probe": lambda port: {"room_id": "steward"}}, None,
                  "port 8781 still answers after the stop, 10 s on"),
                 ({"healths": [None, None], "probe": raises}, None, "port 8781 still held \\(OSError\\) after the stop, 10 s on"))
        for kw, fail_on, said in cases:
            with self.subTest(said=said):
                c, t = self.go(kw["healths"], kw.get("probe", lambda port: None), Runner(fail_on=fail_on))
                with self.assertRaises(ctl.SwitchboardError) as cm:
                    c.handover({**self.PLAN, "script": str(t.current)})
                self.assertRegex(str(cm.exception), f"hand-over from {OLD} failed: .*{said}")
                self.assertIn(f"nothing selected. To bring it back: {t.current} -Action start -AppRoot {t.root}", str(cm.exception))


class Health(unittest.TestCase):
    def read(self, body=None, error=None):
        opener = mock.MagicMock()
        opener.__enter__.return_value.read.return_value = body
        with mock.patch.object(ctl.urllib.request, "urlopen", side_effect=error, return_value=opener):
            return ctl._health(1)

    def test_a_refused_connection_is_nothing_listening(self):
        self.assertIsNone(self.read(error=urllib.error.URLError(ConnectionRefusedError())))

    def test_a_switchboard_answer_is_returned(self):
        self.assertEqual(self.read(body=json.dumps(up(SHA)).encode())["version"], SHA)

    def test_anything_else_is_a_named_failure_never_nothing(self):
        for kw in ({"body": b"<html>"}, {"body": b'{"service": "other"}'}, {"body": b"[]"},
                   {"error": urllib.error.URLError(TimeoutError())}, {"error": OSError("reset")}):
            with self.subTest(kw=kw), self.assertRaises(ctl.SwitchboardError):
                self.read(**kw)

    def test_only_a_timeout_is_the_typed_health_timeout(self):
        """P56-2 F3: room.install tells 'did not answer in time' (maybe the product still starting) from a stranger by TYPE, never by text."""
        for kw in ({"error": urllib.error.URLError(TimeoutError())}, {"error": TimeoutError("timed out")}):
            with self.subTest(kw=kw), self.assertRaises(ctl.HealthTimeout):
                self.read(**kw)
        for kw in ({"error": OSError("reset")}, {"error": urllib.error.URLError(ConnectionResetError())}, {"body": b'{"service": "other"}'}, {"body": b"<html>"}):
            with self.subTest(kw=kw), self.assertRaises(ctl.SwitchboardError) as caught:
                self.read(**kw)
            self.assertNotIsInstance(caught.exception, ctl.HealthTimeout)


class Move(unittest.TestCase):
    def go(self, runner, healths):
        t = Target(self)
        reads = iter(healths)
        c = ctl.Controller(t.root, runner=runner, health=lambda: next(reads))
        return c, t

    def test_stop_ensure_start_from_the_targets_own_script_then_verify_the_sha_a_new_boot_and_the_stable_action(self):
        runner = Runner()
        c, t = self.go(runner, [up(SHA, "b1")])
        out = c.move({"mode": "move", "from": OLD, "boot": "b0"}, t.version, SHA)
        self.assertEqual(out, {"action": "moved", "to": SHA, "from": OLD, "boot_id": "b1"})
        self.assertEqual([(a, r) for _, a, r in runner.calls], [(x, str(t.root)) for x in ("stop", "ensure", "start", "status")])
        self.assertTrue(all(name == ctl.SCRIPT for name, _, _ in runner.calls))

    def test_untouched_and_current_do_nothing(self):
        runner = Runner()
        c, t = self.go(runner, [])
        self.assertEqual(c.move({"mode": "untouched", "from": None, "boot": None}, t.version, SHA)["action"], "not running")
        self.assertEqual(c.move({"mode": "current", "from": SHA, "boot": "b0"}, t.version, SHA)["action"], "already current")
        self.assertEqual(runner.calls, [])

    def test_a_failed_phase_names_the_phase_and_the_live_state(self):
        for phase in ("stop", "ensure", "start"):
            with self.subTest(phase=phase):
                c, t = self.go(Runner(fail_on=phase), [None])
                with self.assertRaisesRegex(ctl.SwitchboardError, f"Steward move to {SHA} failed at {phase}: {phase}: boom; observed stopped"):
                    c.move({"mode": "move", "from": OLD, "boot": "b0"}, t.version, SHA)

    def test_after_a_handover_the_target_only_ensures_and_starts_and_the_components_are_read_back_as_they_are(self):
        runner = Runner(entry="host")
        starting = {"state": "starting", "port": 8781, "boot_id": None, "reason": None, "since": 1.0}
        c, t = self.go(runner, [host_up(SHA, "b1", steward=starting)])
        out = c.move({"mode": "handover", "from": OLD, "boot": "b0", "script": "x", "steward_port": 8781}, t.version, SHA)
        self.assertEqual([a for _, a, _ in runner.calls], ["ensure", "start", "status"])
        self.assertEqual(out, {"action": "moved", "to": SHA, "from": OLD, "boot_id": "b1",
                               "components": {"switchboard": {"state": "up", "boot_id": None, "reason": None},
                                              "steward": {"state": "starting", "boot_id": None, "reason": None}}})

    def test_a_start_host_bootstrap_ensures_starts_and_verifies(self):
        runner = Runner()
        c, t = self.go(runner, [up(SHA, "b1")])
        out = c.move({"mode": "start", "from": None, "boot": None}, t.version, SHA)
        self.assertEqual(([a for _, a, _ in runner.calls], out["action"]), (["ensure", "start", "status"], "started"))

    def test_a_failed_start_after_a_handover_says_the_host_was_stopped(self):
        c, t = self.go(Runner(fail_on="start"), [None])
        with self.assertRaisesRegex(ctl.SwitchboardError, f"Steward move to {SHA} failed at start: start: boom; "
                                                          "the host was stopped by the hand-over; observed stopped"):
            c.move({"mode": "handover", "from": OLD, "boot": "b0", "script": "x", "steward_port": 8781}, t.version, SHA)

    def test_a_start_that_leaves_the_old_version_the_old_boot_or_the_old_action_fails_verification(self):
        for health, shape in ((up(OLD, "b1"), "stable"), (up(SHA, "b0"), "stable"), (up(SHA, "b1"), "old")):
            with self.subTest(health=health, shape=shape):
                c, t = self.go(Runner(after_ensure=shape), [health, health])
                with self.assertRaisesRegex(ctl.SwitchboardError, "failed at verify"):
                    c.move({"mode": "move", "from": OLD, "boot": "b0"}, t.version, SHA)


class TextPins(unittest.TestCase):
    """The .vbs and .ps1 cannot be run from python; these pin the lines the move depends on. The live walk covers the rest."""
    ROOM = pathlib.Path(ctl.__file__).parent

    def test_the_stable_launcher_follows_the_pointer_and_never_falls_back_to_a_checkout(self):
        text = (self.ROOM / ctl.LAUNCHER).read_text(encoding="utf-8")
        for line in ('root & "\\current.txt"', 'versionDir & "\\INSTALLED_REF"', "-u -m room.switchboard", "WScript.Quit 3", "WScript.Quit 2",
                     "shell.CurrentDirectory = versionDir", "^[0-9a-f]{40}$",
                     'If fso.FileExists(versionDir & "\\room\\host.py") Then', "-u -m room.host"):    # P23-2: the host where the version has it
            self.assertIn(line, text)
        self.assertNotIn("GetParentFolderName(GetParentFolderName", text)

    def test_the_task_script_names_the_stable_launcher_fences_the_old_action_and_takes_the_app_root(self):
        text = (self.ROOM / ctl.SCRIPT).read_text(encoding="utf-8")
        for line in ("[string]$AppRoot", "Join-Path $AppRoot 'run_switchboard.vbs'", "Join-Path $AppRoot 'tsar_launch.exe'", "action_shape",
                     "-imatch $old", "-ieq $exeArguments", "-ieq $legacyArguments", "-ieq $helperExeArguments", "-ieq $helperLegacyArguments",
                     "Set-ScheduledTask -TaskName $taskName -Action (ExeAction $exeArguments)",
                     "Set-ScheduledTask -TaskName $restartTaskName -Action (ExeAction $helperExeArguments)",
                     "[0-9a-f]{40}", "switchboard_hidden", "refusing to replace it", "-WorkingDirectory $AppRoot",
                     "-notmatch '-u\\s+-m\\s+room\\.(switchboard|host)\\s*$'", "$entry = $Matches[1]", "$result.entry = $entry",
                     "[string]$TaskName = 'TSaRSwitchboard'", "-cnotmatch '^TSaRSwitchboard(_[A-Za-z0-9]+)?$'"):
            self.assertIn(line, text)

    def test_every_wait_in_the_task_script_is_a_stopwatch_deadline_not_an_iteration_count(self):
        """The probes cost seconds each (measured ~4.4 s per SwitchboardState), so a counted loop ran minutes past its '15 seconds' (room:637974)."""
        text = (self.ROOM / ctl.SCRIPT).read_text(encoding="utf-8")
        self.assertEqual(text.count("[Diagnostics.Stopwatch]::StartNew()"), 4)
        for line in ("$clock.Elapsed.TotalSeconds -lt $startWaitSeconds", "while ((Task).State -eq 'Running' -and $clock.Elapsed.TotalSeconds -lt 10)",
                     "while (@(Listener).Count -gt 0 -and $clock.Elapsed.TotalSeconds -lt 10)",
                     "while (-not (RestartRunning) -and $clock.Elapsed.TotalSeconds -lt 5)"):
            self.assertIn(line, text)
        self.assertNotIn("$i++", text)

    def test_the_script_run_bound_outlasts_the_start_wait_so_a_slow_boot_is_not_killed_mid_wait(self):
        """P23-277: the host answered at +70.9 s, and the old 90 s bound on the whole run left no room for a 120 s wait."""
        text = (self.ROOM / ctl.SCRIPT).read_text(encoding="utf-8")
        wait = int(re.search(r"\$startWaitSeconds = (\d+)", text).group(1))
        self.assertGreaterEqual(wait, 71)
        self.assertGreaterEqual(ctl.TIMEOUT_S, wait + 10 + 30)       # the task-idle wait, then the start wait, then slack

    def test_a_killed_start_script_is_named_and_a_start_says_the_host_may_still_be_starting(self):
        def hang(*args, **kw):
            raise subprocess.TimeoutExpired(args[0], kw["timeout"])
        with mock.patch("subprocess.run", side_effect=hang):
            with self.assertRaisesRegex(ctl.SwitchboardError, f"start: the task script was killed after {ctl.TIMEOUT_S} s; the host may still be starting"):
                ctl._run("s.ps1", "start", "root")
            with self.assertRaises(ctl.SwitchboardError) as stopped:
                ctl._run("s.ps1", "stop", "root")
        self.assertIn("killed after", str(stopped.exception))
        self.assertNotIn("may still be starting", str(stopped.exception))

    def test_the_restart_helper_is_its_own_task_outside_the_steward_tasks_tree_and_start_re_enables_before_it_starts(self):
        """G54 C1: a helper restoring after a failed stop relies on `start` enabling the task, which stop left Disabled."""
        text = (self.ROOM / ctl.SCRIPT).read_text(encoding="utf-8")
        for line in ("$restartTaskName = $taskName + 'Restart'", "Join-Path $AppRoot 'restart_switchboard.vbs'", "-MultipleInstances IgnoreNew",
                     "restart helper $restartTaskName is already running", "'helper_state', 'launch_restart'", "refusing to replace it"):
            self.assertIn(line, text)
        start = text[text.index("function StartSelected"):text.index("function StopSelected")]
        self.assertLess(start.index("Enable-ScheduledTask -TaskName $taskName"), start.index("Start-ScheduledTask -TaskName $taskName"))
        helper = (self.ROOM / ctl.HELPER).read_text(encoding="utf-8")
        for line in ("-u -m room.switchboard_restart run --receipt-file", "WScript.Arguments.Count <> 2", 'root & "\\current.txt"',
                     'versionDir & "\\INSTALLED_REF"', "shell.CurrentDirectory = versionDir", "WScript.Quit 3", "^[0-9a-f]{40}$"):
            self.assertIn(line, helper)

    def test_a_restart_never_answers_current_when_forced(self):
        t = Target(self)
        c = ctl.Controller(t.root, runner=Runner(shape="stable"), health=lambda: up(SHA))
        self.assertEqual(c.preflight(t.version, SHA)["mode"], "current")
        self.assertEqual(c.preflight(t.version, SHA, force=True), {"mode": "move", "from": SHA, "boot": "b0"})


# The driver loads the real health classifiers, SwitchboardState and StartSelected by AST and runs them against mocked
# Listener / Get-CimInstance / Invoke-RestMethod, so the start path's decisions are exercised without a switchboard or a task.
DRIVER = r"""
param([string]$Script)
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$null)
$wanted = 'IsTimeout', 'IsConnectionRefused', 'SwitchboardState', 'StartSelected', 'ExecuteForm'
function RestartTask { $null }          # SwitchboardState reads the helper's form too; no helper here
foreach ($f in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in $wanted }, $true)) {
    $text = $f.Extent.Text
    if ($f.Name -eq 'StartSelected') { $text = $text.Replace('$startWaitSeconds = 120', '$startWaitSeconds = 1') }    # the bound is pinned as text; the run only needs it short
    if ($f.Name -eq 'StartSelected' -and $text -notmatch '\$startWaitSeconds = 1\s') { throw 'the driver did not shorten the start wait' }
    . ([scriptblock]::Create($text))
}
$Port = 8780; $taskName = 'TSaRSwitchboard'
$SWITCHBOARD = '"python.exe"  -u -m room.host'
function Task { [pscustomobject]@{ State = 'Running' } }
function ActionShape { 'stable' }
function EnsureTask {}
function WaitTaskIdle {}
function Enable-ScheduledTask { param($TaskName) }
function Start-ScheduledTask { param($TaskName) }
function Start-Sleep { param($Milliseconds) }
function Listener { $global:listens++; if ($global:cfg.free_first -and $global:listens -eq 1) { @() } else { @(4242) } }
function Get-CimInstance { param($ClassName, $Filter) $global:cim++; [pscustomobject]@{ CommandLine = $global:cfg.cmd } }
function Invoke-RestMethod {
    param($Uri, $TimeoutSec)
    $global:rest++
    $step = $global:cfg.health[[Math]::Min($global:rest, $global:cfg.health.Count) - 1]
    switch ($step) {
        'ok' { [pscustomobject]@{ service = 'tsar-switchboard'; boot_id = 'b1'; version = 'v1' } }
        'wrong' { [pscustomobject]@{ service = 'something-else' } }
        'timeout' { throw (New-Object System.Net.WebException('The operation has timed out.', [System.Net.WebExceptionStatus]::Timeout)) }
        'refused' {
            $socket = [System.Net.Sockets.SocketException]::new(10061)
            $nested = [System.Exception]::new('transport failure', $socket)
            throw [System.Net.WebException]::new('Unable to connect to the remote server', $nested,
                [System.Net.WebExceptionStatus]::ConnectFailure, $null)
        }
        'reset' {
            $socket = [System.Net.Sockets.SocketException]::new(10054)
            throw [System.Net.WebException]::new('Connection reset', $socket,
                [System.Net.WebExceptionStatus]::ReceiveFailure, $null)
        }
        default { throw (New-Object System.Net.WebException('Unable to connect to the remote server', [System.Net.WebExceptionStatus]::ConnectFailure)) }
    }
}
function Scenario($cmd, $health, [bool]$freeFirst = $false) {
    $global:cfg = @{ cmd = $cmd; health = $health; free_first = $freeFirst }
    $global:listens = 0; $global:cim = 0; $global:rest = 0
}
$out = [ordered]@{}
function State($name, [bool]$started) {
    $r = if ($started) { SwitchboardState -Started } else { SwitchboardState }
    $out[$name] = [ordered]@{ up = $r.up; pending = $r.pending; error = $r.error; entry = $r.entry; rest = $global:rest }
}
function RunStart($name) {
    $thrown = $null
    try { StartSelected } catch { $thrown = $_.Exception.Message }
    $out[$name] = [ordered]@{ thrown = $thrown; rest = $global:rest }
}
Scenario $SWITCHBOARD @('timeout'); State 'started_timeout' $true
Scenario $SWITCHBOARD @('timeout'); State 'existing_timeout' $false
Scenario '"python.exe" other.py' @('ok'); State 'foreign_cmdline' $true
Scenario $SWITCHBOARD @('wrong'); State 'wrong_service' $true
Scenario $SWITCHBOARD @('connect_failure'); State 'other_error_started' $true
Scenario $SWITCHBOARD @('refused'); State 'started_refused' $true
Scenario $SWITCHBOARD @('refused'); State 'existing_refused' $false
Scenario $SWITCHBOARD @('ok'); State 'up' $false
Scenario $SWITCHBOARD @('timeout', 'timeout', 'ok') $true; RunStart 'start_pending_then_up'
Scenario $SWITCHBOARD @('timeout') $true; RunStart 'start_never_answers'
Scenario $SWITCHBOARD @('refused', 'refused', 'ok') $true; RunStart 'start_refused_then_up'
Scenario $SWITCHBOARD @('refused') $true; RunStart 'start_always_refused'
Scenario $SWITCHBOARD @('wrong') $true; RunStart 'start_wrong_service'
Scenario $SWITCHBOARD @('reset') $true; RunStart 'start_reset'
Scenario $SWITCHBOARD @('connect_failure') $true; RunStart 'start_generic_failure'
Scenario '"python.exe" other.py' @('timeout') $true; RunStart 'start_foreign'
Scenario $SWITCHBOARD @('timeout') $false; RunStart 'start_existing_listener'
$out | ConvertTo-Json -Depth 4
"""


@unittest.skipUnless(pathlib.Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe").is_file(), "needs Windows PowerShell")
class StartPending(unittest.TestCase):
    """A switchboard binds 8780 before it serves, so the start loop must tell 'still starting' from 'not the switchboard' (orch#150)."""

    @classmethod
    def setUpClass(cls):
        script = pathlib.Path(ctl.__file__).parent / ctl.SCRIPT
        with tempfile.TemporaryDirectory() as tmp:
            driver = pathlib.Path(tmp) / "driver.ps1"
            driver.write_text(DRIVER, encoding="utf-8")
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(driver),
                                   "-Script", str(script)], capture_output=True, text=True, timeout=120, check=False)
        if done.returncode:
            raise AssertionError(f"driver failed: {(done.stderr or done.stdout)[-600:]}")
        cls.got = json.loads(done.stdout)

    def test_a_health_timeout_from_the_task_just_started_is_pending_not_an_error(self):
        got = self.got["started_timeout"]
        self.assertEqual((got["up"], got["pending"], got["error"]), (False, True, None))

    def test_pending_then_up_passes(self):
        self.assertEqual(self.got["start_pending_then_up"], {"thrown": None, "rest": 3})

    def test_nested_refusal_is_pending_only_for_the_task_just_started(self):
        started, existing = self.got["started_refused"], self.got["existing_refused"]
        self.assertEqual((started["up"], started["pending"], started["error"]), (False, True, None))
        self.assertEqual((existing["up"], existing["pending"]), (False, False))
        self.assertRegex(existing["error"], "Unable to connect")

    def test_nested_refusal_then_up_passes_and_perpetual_refusal_reaches_the_deadline(self):
        self.assertEqual(self.got["start_refused_then_up"], {"thrown": None, "rest": 3})
        self.assertRegex(self.got["start_always_refused"]["thrown"], "did not answer on port 8780 within 1 seconds; the host may still be starting")

    def test_start_does_not_wait_out_wrong_service_reset_or_generic_connect_failure(self):
        for name, reason in (("start_wrong_service", "reports service 'something-else'"),
                             ("start_reset", "Connection reset"), ("start_generic_failure", "Unable to connect")):
            with self.subTest(name=name):
                self.assertRegex(self.got[name]["thrown"], reason)
                self.assertEqual(self.got[name]["rest"], 1)

    def test_a_matching_listener_that_never_answers_fails_at_the_bound(self):
        self.assertRegex(self.got["start_never_answers"]["thrown"], "did not answer on port 8780 within 1 seconds; the host may still be starting")

    def test_a_foreign_command_line_fails_at_once_and_is_never_asked_for_health(self):
        self.assertEqual(self.got["foreign_cmdline"]["rest"], 0)
        self.assertRegex(self.got["foreign_cmdline"]["error"], "not the switchboard process")
        started = self.got["start_foreign"]
        self.assertRegex(started["thrown"], "not the switchboard process")
        self.assertEqual(started["rest"], 0)

    def test_a_wrong_service_and_any_other_health_error_still_error(self):
        self.assertRegex(self.got["wrong_service"]["error"], "reports service 'something-else'")
        self.assertRegex(self.got["other_error_started"]["error"], "Unable to connect")
        self.assertFalse(self.got["other_error_started"]["pending"])

    def test_an_existing_listener_that_times_out_is_refused_never_pending(self):
        got = self.got["existing_timeout"]
        self.assertEqual((got["up"], got["pending"]), (False, False))
        self.assertRegex(got["error"], "timed out")
        self.assertRegex(self.got["start_existing_listener"]["thrown"], "timed out")
        self.assertEqual(self.got["start_existing_listener"]["rest"], 1)

    def test_a_healthy_switchboard_is_up_with_its_entry(self):
        got = self.got["up"]
        self.assertEqual((got["up"], got["pending"], got["error"], got["entry"]), (True, False, None, "host"))


# G65: the real ActionShape, loaded by AST, against a mocked task. The install root arrives as the directory's on-disk case (`tsar`, Python's
# resolve()) while the registered task carries the case LOCALAPPDATA gave it (`TSaR`); a case-only difference is the SAME action.
SHAPE_DRIVER = r"""
param([string]$Script)
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in 'ActionShape', 'ExecuteForm' }, $true)) {
    . ([scriptblock]::Create($f.Extent.Text))
}
$AppRoot = 'C:\Users\u\AppData\Local\tsar\app'
$script = Join-Path $AppRoot 'run_switchboard.vbs'
$logFile = 'C:\Users\u\AppData\Local\tsar\switchboard\switchboard.log'
$launcher = Join-Path $AppRoot 'tsar_launch.exe'
$exeArguments = 'run-switchboard "' + $logFile + '"'
$legacyArguments = '"' + $script + '" "' + $logFile + '"'
function Task { $global:task }
function Shape($execute, $arguments) {
    $global:task = [pscustomobject]@{ Actions = @([pscustomobject]@{ Execute = $execute; Arguments = $arguments }) }
    ActionShape
}
$wscript = 'C:\WINDOWS\System32\wscript.exe'
$sha = 'a' * 40
$out = [ordered]@{}
$global:task = $null
$out['missing'] = ActionShape
$out['stable_same_case'] = Shape $wscript ('"' + $script + '" "' + $logFile + '"')
$out['stable_case_differs'] = Shape $wscript '"C:\Users\u\AppData\Local\TSaR\app\run_switchboard.vbs" "C:\Users\u\AppData\Local\TSaR\switchboard\switchboard.log"'
$out['old_case_differs'] = Shape $wscript ('"C:\Users\u\AppData\Local\TSaR\app\' + $sha + '\room\switchboard_hidden.vbs" "' + $logFile + '"')
$out['other_path'] = Shape $wscript '"C:\Users\u\AppData\Local\tsar\other\run_switchboard.vbs" "C:\Users\u\AppData\Local\tsar\switchboard\switchboard.log"'
$out['other_log'] = Shape $wscript '"C:\Users\u\AppData\Local\TSaR\app\run_switchboard.vbs" "C:\Users\u\AppData\Local\TSaR\elsewhere\switchboard.log"'
$out['other_extra_argument'] = Shape $wscript '"C:\Users\u\AppData\Local\TSaR\app\run_switchboard.vbs" "C:\Users\u\AppData\Local\TSaR\switchboard\switchboard.log" extra'
$out['other_executable'] = Shape 'C:\Windows\System32\cmd.exe' '"C:\Users\u\AppData\Local\TSaR\app\run_switchboard.vbs" "C:\Users\u\AppData\Local\TSaR\switchboard\switchboard.log"'
$exe = 'C:\Users\u\AppData\Local\TSaR\app\tsar_launch.exe'
$out['exe_same_case'] = Shape $launcher $exeArguments
$out['exe_case_differs'] = Shape $exe 'run-switchboard "C:\Users\u\AppData\Local\TSaR\switchboard\switchboard.log"'
$out['exe_other_log'] = Shape $exe 'run-switchboard "C:\Users\u\AppData\Local\TSaR\elsewhere\switchboard.log"'
$out['exe_other_verb'] = Shape $exe 'run-room "C:\Users\u\AppData\Local\TSaR\switchboard\switchboard.log"'
$out['exe_other_folder'] = Shape 'C:\Users\u\AppData\Local\tsar\other\tsar_launch.exe' $exeArguments
function Form($actions) { ExecuteForm ([pscustomobject]@{ Actions = $actions }) }
$out['form_exe'] = Form @([pscustomobject]@{ Execute = $exe })
$out['form_wscript'] = Form @([pscustomobject]@{ Execute = $wscript })
$out['form_other'] = Form @([pscustomobject]@{ Execute = 'C:\Windows\System32\cmd.exe' })
$out['form_two_actions'] = Form @([pscustomobject]@{ Execute = $exe }, [pscustomobject]@{ Execute = $exe })
$out['form_missing'] = ExecuteForm $null
$out | ConvertTo-Json
"""


@unittest.skipUnless(pathlib.Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe").is_file(), "needs Windows PowerShell")
class ActionShapeCase(unittest.TestCase):
    """The reproduced C2 refusal (room:730996): the helper's AppRoot was `...\\tsar\\app`, the task was registered under `...\\TSaR\\app`."""

    @classmethod
    def setUpClass(cls):
        script = pathlib.Path(ctl.__file__).parent / ctl.SCRIPT
        with tempfile.TemporaryDirectory() as tmp:
            driver = pathlib.Path(tmp) / "shape_driver.ps1"
            driver.write_text(SHAPE_DRIVER, encoding="utf-8")
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(driver),
                                   "-Script", str(script)], capture_output=True, text=True, timeout=120, check=False)
        if done.returncode:
            raise AssertionError(f"driver failed: {(done.stderr or done.stdout)[-600:]}")
        cls.got = json.loads(done.stdout)

    def test_a_case_only_difference_in_the_path_is_the_same_action(self):
        self.assertEqual(self.got["exe_same_case"], "stable")
        self.assertEqual(self.got["exe_case_differs"], "stable")
        self.assertEqual(self.got["stable_same_case"], "legacy")                     # P49-24: the wscript form is the migration source now
        self.assertEqual(self.got["stable_case_differs"], "legacy")
        self.assertEqual(self.got["old_case_differs"], "old")

    def test_a_different_path_argument_or_executable_is_still_refused_as_other(self):
        for name in ("other_path", "other_log", "other_extra_argument", "other_executable",
                     "exe_other_log", "exe_other_verb", "exe_other_folder"):
            with self.subTest(name=name):
                self.assertEqual(self.got[name], "other")

    def test_no_task_is_missing(self):
        self.assertEqual(self.got["missing"], "missing")

    def test_a_tasks_form_is_read_from_its_one_actions_executable(self):
        self.assertEqual({k: v for k, v in self.got.items() if k.startswith("form_")},
                         {"form_exe": "exe", "form_wscript": "wscript", "form_other": "other", "form_two_actions": "other", "form_missing": "missing"})


# Walk-002 S9: the task's launcher redirects into %LOCALAPPDATA%\TSaR\switchboard\switchboard.log, and a missing folder fails that redirect with no
# log at all. The driver runs the REAL script, whole, as a child of the driver against mocked Scheduler and listener cmdlets, one fresh
# LOCALAPPDATA per scenario (nothing registered, nothing started, nothing real touched).
HOME_DRIVER = r"""
param([string]$Script, [string]$Root)
$ErrorActionPreference = 'Stop'
$global:task = $null; $global:started = $false
function Get-ScheduledTask { [CmdletBinding()] param($TaskName) if ($TaskName -like '*Restart') { $null } else { $global:task } }
function New-ScheduledTaskAction { param($Execute, $Argument, $WorkingDirectory) [pscustomobject]@{ Execute = $Execute; Arguments = $Argument } }
function Set-ScheduledTask { param($TaskName, $Action) $global:task.Actions = @($Action) }
function Enable-ScheduledTask { param($TaskName) }
function Start-ScheduledTask { param($TaskName) $global:started = $true }
function Start-Sleep { param($Milliseconds) }
function Get-NetTCPConnection { [CmdletBinding()] param($LocalPort, $State) if ($global:started) { [pscustomobject]@{ OwningProcess = 4242 } } }
function Get-CimInstance { param($ClassName, $Filter) [pscustomobject]@{ CommandLine = '"python.exe"  -u -m room.host' } }
function Invoke-RestMethod { param($Uri, $TimeoutSec) [pscustomobject]@{ service = 'tsar-switchboard'; boot_id = 'b1'; version = 'v1' } }
$out = [ordered]@{}
function Scenario($name, $action, $form) {
    $env:LOCALAPPDATA = Join-Path $Root $name
    $app = Join-Path $env:LOCALAPPDATA 'TSaR\app'
    $home1 = Join-Path $env:LOCALAPPDATA 'TSaR\switchboard'
    New-Item -ItemType Directory -Path $app -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $app 'tsar_launch.exe') -Value 'x'
    $log = Join-Path $home1 'switchboard.log'
    $global:started = $false
    $global:task = if ($form -eq 'legacy') {
        [pscustomobject]@{ State = 'Ready'; Actions = @([pscustomobject]@{ Execute = 'C:\Windows\System32\wscript.exe';
            Arguments = '"' + (Join-Path $app 'run_switchboard.vbs') + '" "' + $log + '"' }) }
    } else {
        [pscustomobject]@{ State = 'Ready'; Actions = @([pscustomobject]@{ Execute = (Join-Path $app 'tsar_launch.exe');
            Arguments = 'run-switchboard "' + $log + '"' }) }
    }
    $before = Test-Path -LiteralPath $home1
    $global:LASTEXITCODE = 0
    $null = & $Script -Action $action -AppRoot $app
    $out[$name] = [ordered]@{ before = $before; exit = $global:LASTEXITCODE; after = (Test-Path -LiteralPath $home1) }
}
Scenario 'legacy_ensure' 'ensure' 'legacy'
Scenario 'stable_start' 'start' 'stable'
Scenario 'stable_status' 'status' 'stable'
$out | ConvertTo-Json
"""


@unittest.skipUnless(pathlib.Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe").is_file(), "needs Windows PowerShell")
class SwitchboardHomeFolder(unittest.TestCase):
    """The task's log folder is made by the verbs that write the task or start it, never by the read-only `status` (walk-002 S9)."""

    @classmethod
    def setUpClass(cls):
        script = pathlib.Path(ctl.__file__).parent / ctl.SCRIPT
        with tempfile.TemporaryDirectory() as tmp:
            driver = pathlib.Path(tmp) / "home_driver.ps1"
            driver.write_text(HOME_DRIVER, encoding="utf-8")
            root = pathlib.Path(tmp) / "scenarios"
            root.mkdir()
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(driver),
                                   "-Script", str(script), "-Root", str(root)], capture_output=True, text=True, timeout=180, check=False)
        if done.returncode:
            raise AssertionError(f"driver failed: {(done.stderr or done.stdout)[-600:]}")
        cls.got = json.loads(done.stdout)

    def test_migrating_a_legacy_task_makes_the_log_folder(self):
        self.assertEqual(self.got["legacy_ensure"], {"before": False, "exit": 0, "after": True})

    def test_starting_a_stable_task_makes_a_missing_log_folder(self):
        self.assertEqual(self.got["stable_start"], {"before": False, "exit": 0, "after": True})

    def test_status_is_read_only_and_makes_nothing(self):
        self.assertEqual(self.got["stable_status"], {"before": False, "exit": 0, "after": False})


if __name__ == "__main__":
    unittest.main()
