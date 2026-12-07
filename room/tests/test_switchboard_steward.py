"""orch#139: the switchboard no longer serves POST /api/steward/link. Every room's Steward link is issued by the fleet pass, so there is no enroll or revoke step.

    python -m unittest room.tests.test_switchboard_steward
"""
import json
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import switchboard, switchboard_creds as creds, switchboard_ctl, switchboard_restart, switchboard_steward
from room.tests.switchboard_flags import FLAGS_OFF


class RemovedLinkRoute(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        (root / "secret" / "room").mkdir(parents=True)
        (root / "secret" / "room" / "alpha.token").write_text("a" * 40, encoding="ascii")
        store = creds.Store(root / "secret", registered=lambda: {"alpha"}, homes=lambda r: str(root / "rooms" / r))
        self.srv = switchboard.Switchboard(port=0, credentials=store, flags=FLAGS_OFF)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/steward/link"

    def test_the_removed_link_route_answers_404_not_a_200_no_op(self):
        for op in ("enroll", "revoke"):
            request = urllib.request.Request(self.url, data=json.dumps({"op": op}).encode(), method="POST",
                                             headers={"Authorization": "Bearer " + "a" * 40})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=10)
            self.assertEqual(caught.exception.code, 404, op)
            self.assertIn("no such route", json.loads(caught.exception.read())["error"])


class RestartRoute(unittest.TestCase):
    """G54: GET and POST /api/steward/restart, machine-only; the helper and the receipt are stubbed."""
    SERVER = types.SimpleNamespace(boot_id="b0")

    def call(self, handler, body=b"{}", caller=switchboard.Machine()):
        request = switchboard.Request("POST" if handler is switchboard_steward.restart_post else "GET", switchboard_steward.RESTART, {}, {},
                                      self.SERVER, body)
        status, _headers, raw = handler(request, caller)
        return status, json.loads(raw)

    def test_both_routes_are_registered_machine_only_and_a_room_caller_is_refused(self):
        seen = []
        switchboard_steward.add_routes(lambda method, path, handler, auth: seen.append((method, path, auth)))
        self.assertIn(("GET", "/api/steward/restart", "machine"), seen)
        self.assertIn(("POST", "/api/steward/restart", "machine"), seen)
        with mock.patch.object(switchboard_restart, "launch") as launch:
            for caller in (None, switchboard.Room("alpha")):
                self.assertEqual(self.call(switchboard_steward.restart_post, caller=caller)[0], 401)
        launch.assert_not_called()

    def test_post_launches_with_this_boot_and_answers_202_with_the_operation(self):
        with mock.patch.object(switchboard_restart, "launch", return_value={"op_id": "o1"}) as launch:
            self.assertEqual(self.call(switchboard_steward.restart_post), (202, {"op_id": "o1", "old_boot_id": "b0"}))
        launch.assert_called_once_with("b0")

    def test_a_body_with_any_key_or_not_json_is_refused_by_name_and_launches_nothing(self):
        with mock.patch.object(switchboard_restart, "launch") as launch:
            status, out = self.call(switchboard_steward.restart_post, b'{"force": true}')
            self.assertEqual(status, 400)
            self.assertIn("does not handle ['force']", out["error"])
            self.assertEqual(self.call(switchboard_steward.restart_post, b"")[0], 400)
        launch.assert_not_called()

    def test_a_running_helper_is_409_and_a_helper_that_did_not_start_is_a_loud_500(self):
        with mock.patch.object(switchboard_restart, "launch", side_effect=switchboard_restart.Busy("the Steward restart helper is already running")):
            self.assertEqual(self.call(switchboard_steward.restart_post), (409, {"error": "the Steward restart helper is already running"}))
        with mock.patch.object(switchboard_restart, "launch", side_effect=switchboard_ctl.SwitchboardError("launch_restart: no task")):
            status, out = self.call(switchboard_steward.restart_post)
        self.assertEqual(status, 500)
        self.assertIn("was not started: launch_restart: no task", out["error"])

    def test_get_answers_the_receipt_and_this_hosts_boot(self):
        with mock.patch.object(switchboard_restart, "read_receipt", return_value={"op_id": "o1", "state": "ok"}):
            self.assertEqual(self.call(switchboard_steward.restart_get), (200, {"receipt": {"op_id": "o1", "state": "ok"}, "boot_id": "b0"}))
        with mock.patch.object(switchboard_restart, "read_receipt", return_value=None):
            self.assertEqual(self.call(switchboard_steward.restart_get), (200, {"receipt": None, "boot_id": "b0"}))


class SeatRoutes(unittest.TestCase):
    """P38-23: GET /api/steward/seat and POST /api/steward/seat/recover, machine-only, over a fake Steward room: steward_seat.recover is stubbed."""
    LOG, STORE = object(), object()

    def setUp(self):
        self.occupancy = types.SimpleNamespace(seat_state=lambda name: self.state, ref=lambda name: self.current)
        self.room = types.SimpleNamespace(seats=types.SimpleNamespace(occupancy=self.occupancy), log=self.LOG)
        self.state, self.current = "up", types.SimpleNamespace(generation=3)
        self.host = types.SimpleNamespace(steward_room=lambda: (self.room, self.STORE))
        self.holders = ("stew",)
        for patcher in (mock.patch.object(switchboard_steward, "scoped_holders", side_effect=lambda cfg, role: self.holders),
                        mock.patch.object(switchboard_steward.roomconfig, "current")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, handler, body=b"{}", caller=switchboard.Machine(), host="own"):
        server = types.SimpleNamespace(host=self.host if host == "own" else host)
        request = switchboard.Request("GET" if handler is switchboard_steward.seat_get else "POST", switchboard_steward.SEAT, {}, {}, server, body)
        status, _headers, raw = handler(request, caller)
        return status, json.loads(raw)

    def test_both_routes_are_registered_machine_only_and_a_room_caller_is_refused(self):
        seen = []
        switchboard_steward.add_routes(lambda method, path, handler, auth: seen.append((method, path, auth)))
        self.assertIn(("GET", "/api/steward/seat", "machine"), seen)
        self.assertIn(("POST", "/api/steward/seat/recover", "machine"), seen)
        with mock.patch.object(switchboard_steward.steward_seat, "recover") as recover:
            for caller in (None, switchboard.Room("alpha")):
                self.assertEqual(self.call(switchboard_steward.seat_get, caller=caller)[0], 401)
                self.assertEqual(self.call(switchboard_steward.seat_recover_post, caller=caller)[0], 401)
        recover.assert_not_called()

    def test_get_names_the_seat_its_state_and_its_generation(self):
        self.assertEqual(self.call(switchboard_steward.seat_get), (200, {"seat": "stew", "state": "up", "generation": 3}))
        self.state, self.current = "dead", types.SimpleNamespace(generation=2)
        self.assertEqual(self.call(switchboard_steward.seat_get), (200, {"seat": "stew", "state": "dead", "generation": 2}))
        self.state, self.current = "vacant", None
        self.assertEqual(self.call(switchboard_steward.seat_get), (200, {"seat": "stew", "state": "vacant", "generation": None}))
        self.state = None                                        # a chair mid-transition or an unreadable word is unknown, never up
        self.assertEqual(self.call(switchboard_steward.seat_get)[1]["state"], "unknown")

    def test_get_is_a_named_error_when_the_steward_room_or_its_one_oc_is_missing(self):
        for host in (None, types.SimpleNamespace(steward_room=lambda: None)):
            status, out = self.call(switchboard_steward.seat_get, host=host)
            self.assertEqual((status, out), (503, {"error": "the Steward room is not up in this process"}))
        self.room.seats = None
        self.assertEqual(self.call(switchboard_steward.seat_get)[0], 503)
        self.room.seats = types.SimpleNamespace(occupancy=self.occupancy)
        for holders, shown in (((), "0 OC holders (none)"), (("a", "b"), "2 OC holders (a, b)")):
            self.holders = holders
            status, out = self.call(switchboard_steward.seat_get)
            self.assertEqual(status, 409)
            self.assertIn(shown, out["error"])

    def test_post_delegates_to_recover_unchanged_with_a_server_minted_receipt_and_the_fixed_caller(self):
        done = {"outcome": "recovered", "seat": "stew", "how": "fresh", "receipt": "ignored"}
        with mock.patch.object(switchboard_steward.steward_seat, "recover", return_value=done) as recover:
            status, out = self.call(switchboard_steward.seat_recover_post)
            self.call(switchboard_steward.seat_recover_post)
        self.assertEqual(status, 200)
        seats, once, record, receipt, caller = recover.call_args_list[0].args
        self.assertIs(seats, self.room.seats)
        self.assertEqual((once.func, once.args, record.func, record.args),
                         (switchboard_steward.steward_link.once, (self.LOG, self.STORE), switchboard_steward.steward_link.record_outcome, (self.LOG, self.STORE)))
        self.assertRegex(receipt, r"[0-9a-f]{32}")
        self.assertEqual(out, {"outcome": "recovered", "seat": "stew", "how": "fresh", "receipt": {"id": receipt}})
        self.assertEqual(caller, switchboard_steward.SEAT_CALLER)
        self.assertIsNone(switchboard_steward.registry.ID.fullmatch(caller))          # no linked room can ever be this caller
        self.assertNotEqual(receipt, recover.call_args_list[1].args[3])                # one receipt per click

    def test_a_body_with_any_key_or_not_json_is_refused_by_name_and_recovers_nothing(self):
        with mock.patch.object(switchboard_steward.steward_seat, "recover") as recover:
            status, out = self.call(switchboard_steward.seat_recover_post, b'{"role": "DESK"}')
            self.assertEqual(status, 400)
            self.assertIn("does not handle ['role']", out["error"])
            self.assertEqual(self.call(switchboard_steward.seat_recover_post, b"")[0], 400)
            self.assertEqual(self.call(switchboard_steward.seat_recover_post, host=None)[0], 503)
        recover.assert_not_called()

    def test_a_refusal_of_recover_is_its_own_status_and_words(self):
        refused = switchboard_steward.SeatError(409, "OC is occupied and not proved dead: stew: its process is alive")
        with mock.patch.object(switchboard_steward.steward_seat, "recover", side_effect=refused):
            self.assertEqual(self.call(switchboard_steward.seat_recover_post), (409, {"error": refused.detail}))


if __name__ == "__main__":
    unittest.main()
