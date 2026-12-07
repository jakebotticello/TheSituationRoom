"""orch#138 case 2: a room's current OC starts a stopped Steward host. The start module with an injected controller (no real task, port or
process), and the steward_start tool's admission.

    python -m unittest room.tests.test_steward_start
"""
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import db, mcp, roomconfig, steward, steward_start
from room.steward_start import StartError
from room.store import Store
from room.switchboard_ctl import SCRIPT, SwitchboardError

BOOT = "b" * 12
UP = {"service": "tsar-switchboard", "version": "a" * 40, "boot_id": "h" * 12,
      "components": {"steward": {"state": "up", "port": 8781, "boot_id": BOOT, "reason": None}}}
IDENT = {"room_id": "steward", "boot_id": BOOT}


class Ctl:
    """The switchboard_ctl.Controller surface start() uses: health answers pop from `health` (the last one repeats)."""

    def __init__(self, root, health, ident=IDENT):
        self.root, self.health_answers, self.ident = root, list(health), ident
        self.ran, self.preflights, self.t = [], [], 0.0

    def health(self):
        answer = self.health_answers.pop(0) if len(self.health_answers) > 1 else self.health_answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def preflight(self, version, sha, start_host=False):
        self.preflights.append((version, sha, start_host))
        return {"mode": "start", "from": None, "boot": None}

    def runner(self, script, action, root):
        self.ran.append((script, action, root))

    def probe(self, port, timeout=2):
        if isinstance(self.ident, Exception):
            raise self.ident
        return self.ident

    def clock(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class Start(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.version = self.root / ("a" * 40)
        self.version.mkdir()
        (self.version / "INSTALLED_REF").write_text("a" * 40 + "\n", encoding="ascii")

    def go(self, health, ident=IDENT):
        self.ctl = Ctl(self.root, health, ident)
        return steward_start.start(self.version, self.ctl, clock=self.ctl.clock, sleep=self.ctl.sleep)

    def test_a_checkout_refuses_before_anything_is_read_or_run(self):
        (self.version / "INSTALLED_REF").unlink()
        with self.assertRaisesRegex(StartError, "checkout"):
            self.go([None])
        self.assertEqual((self.ctl.ran, self.ctl.preflights), ([], []))

    def test_a_host_already_answering_is_reported_and_nothing_runs(self):
        out = self.go([UP])
        self.assertEqual((out["outcome"], out["boot_id"], out["components"]["steward"]["state"]), ("already up", "h" * 12, "up"))
        self.assertEqual((self.ctl.ran, self.ctl.preflights), ([], []))

    def test_a_host_answering_with_a_failed_blocked_or_unproved_steward_is_an_error_not_already_up(self):
        for steward_comp, said in (({"state": "failed", "port": 8781, "boot_id": None, "reason": "bind"}, "Steward component is failed.*bind"),
                                   ({"state": "blocked", "port": 8781, "boot_id": None, "reason": None}, "Steward component is blocked")):
            with self.subTest(said=said), self.assertRaisesRegex(StartError, f"not proved up: .*{said}.*nothing was started"):
                self.go([{**UP, "components": {"steward": steward_comp}}])
            self.assertEqual((self.ctl.ran, self.ctl.preflights), ([], []))
        with self.assertRaisesRegex(StartError, "not proved up: port 8781 does not answer as the Steward"):
            self.go([UP], {"room_id": "steward", "boot_id": "c" * 12})
        with self.assertRaisesRegex(StartError, "no boot id"):
            self.go([{**UP, "boot_id": None}])

    def test_a_health_read_that_fails_after_the_script_ran_is_waited_out_and_never_says_untouched(self):
        slow = SwitchboardError("port 8780 did not answer /api/health cleanly (timed out); not touching it")
        self.assertEqual(self.go([None, slow, slow, UP])["outcome"], "started")
        with self.assertRaises(StartError) as caught:
            self.go([None, slow])
        self.assertIn("a health read failed after the start ran", str(caught.exception))
        self.assertNotIn("not touching it", str(caught.exception))
        self.assertEqual(len(self.ctl.ran), 1)

    def test_a_stopped_host_runs_the_versions_own_script_once_with_fixed_argv_and_is_started_when_both_agree(self):
        out = self.go([None, UP])
        self.assertEqual(self.ctl.ran, [(self.version / "room" / SCRIPT, "start", self.root)])
        self.assertEqual(self.ctl.preflights, [(self.version, "a" * 40, True)])
        self.assertEqual((out["outcome"], out["version"], out["components"]["steward"]["boot_id"]), ("started", "a" * 40, BOOT))

    def test_a_steward_still_starting_is_waited_for_then_proved(self):
        starting = {**UP, "components": {"steward": {"state": "starting", "port": 8781, "boot_id": None, "reason": None}}}
        self.assertEqual(self.go([None, starting, starting, UP])["outcome"], "started")

    def test_a_bare_switchboard_with_no_steward_component_is_never_started(self):
        bare = {"service": "tsar-switchboard", "version": "a" * 40, "boot_id": "h" * 12}
        with self.assertRaisesRegex(StartError, "not proved up.*no Steward component.*not claiming started"):
            self.go([None, bare])
        self.assertEqual(len(self.ctl.ran), 1)

    def test_an_identity_that_is_not_the_steward_on_that_boot_is_never_started(self):
        for ident in ({"room_id": "steward", "boot_id": "c" * 12}, {"room_id": "tsar", "boot_id": BOOT}, None,
                      ConnectionResetError(), ValueError("not json")):
            with self.subTest(ident=repr(ident)), self.assertRaisesRegex(StartError, "not proved up.*port 8781"):
                self.go([None, UP], ident)

    def test_a_steward_component_on_any_port_but_the_products_is_never_probed_or_started(self):
        for port in (8791, None, "8781"):
            odd = {**UP, "components": {"steward": {**UP["components"]["steward"], "port": port}}}
            with self.subTest(port=port), self.assertRaisesRegex(StartError, "names port .*not 8781"):
                self.go([None, odd], ident=AssertionError("probed"))

    def test_a_host_reporting_no_boot_id_is_never_started(self):
        with self.assertRaisesRegex(StartError, "no boot id"):
            self.go([None, {**UP, "boot_id": None}])

    def test_a_script_failure_and_a_foreign_listener_are_named_start_errors(self):
        ctl = Ctl(self.root, [None])
        ctl.runner = mock.Mock(side_effect=SwitchboardError("start: port 8780 is held by something that is not the switchboard"))
        with self.assertRaisesRegex(StartError, "held by something"):
            steward_start.start(self.version, ctl, clock=ctl.clock, sleep=ctl.sleep)
        with self.assertRaisesRegex(StartError, "not the switchboard"):
            self.go([SwitchboardError("port 8780 is held by something that is not the switchboard")])
        self.assertEqual(self.ctl.ran, [])

    def test_a_start_already_running_makes_a_second_caller_refuse_without_running_anything(self):
        self.assertTrue(steward_start.LOCK.acquire(blocking=False))
        try:
            with self.assertRaisesRegex(StartError, "already running in this daemon"):
                self.go([None, UP])
        finally:
            steward_start.LOCK.release()
        self.assertEqual(self.ctl.ran, [])
        self.assertEqual(self.go([None, UP])["outcome"], "started")           # and the lock was released


class Tool(unittest.TestCase):
    """The steward_start tool: an ordinary room's current OC, the start module mocked."""
    TOML = '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n[chairs.eng]\nvendor = "codex"\nroles = ["ENG"]\narc = "T_arc"\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        was = roomconfig.freeze(roomconfig.parse(self.TOML))
        self.addCleanup(roomconfig.freeze, was)
        patch = mock.patch.object(steward, "is_steward_room", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(steward_start, "start", return_value={"outcome": "started", "version": "a" * 40, "boot_id": "h" * 12, "components": {}})
        self.fake = patch.start()
        self.addCleanup(patch.stop)

    def use(self, chair="oc", **args):
        return self.room.call(chair, "steward_start", args)

    def summaries(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "steward_call"]

    def test_the_oc_of_an_ordinary_room_starts_and_the_log_keeps_one_safe_summary(self):
        out = self.use()
        self.fake.assert_called_once_with()
        self.assertEqual((out["outcome"], out["room"], len(out["receipt_id"]), out["steward_logged"]), ("started", "steward", 32, True))
        self.assertEqual({k: self.summaries()[-1]["meta"][k] for k in ("kind", "outcome")}, {"kind": "start", "outcome": "started"})

    def test_only_the_current_oc_of_a_room_that_is_not_the_steward_is_admitted(self):
        with self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
            self.use(chair="eng")
        prev = types.SimpleNamespace(chair="oc", role="prev", address="oc.prev")
        with self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
            self.room._steward_start(prev, {})
        with mock.patch.object(steward, "is_steward_room", return_value=True), self.assertRaisesRegex(mcp.ToolError, "being started"):
            self.use()
        self.fake.assert_not_called()

    def test_any_argument_is_refused_by_name_before_anything_runs(self):
        for arg in ("room", "task", "port", "root"):
            with self.subTest(arg=arg), self.assertRaises(mcp.ToolError):
                self.use(**{arg: "x"})
        self.fake.assert_not_called()

    def test_a_start_error_is_a_named_tool_error_and_logs_a_failure_summary(self):
        self.fake.side_effect = StartError("the start ran but the Steward is not proved up")
        with self.assertRaisesRegex(mcp.ToolError, "steward_start: the start ran but the Steward is not proved up"):
            self.use()
        self.assertEqual(self.summaries()[-1]["meta"]["outcome"], "failed")
