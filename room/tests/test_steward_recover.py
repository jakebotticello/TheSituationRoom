"""orch#138 case 1: a linked room's OC recovers the Steward room's OC seat. The Steward side (steward_seat.recover, EXISTING SEAT ONLY, on the
test_steward_seat rig), its route behind the link bearer, the room's link client, and the mcp tool with the client mocked.

    python -m unittest room.tests.test_steward_recover
"""
import dataclasses
import http.client
import json
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import config, db, mcp, registry, roomconfig, server, steward, steward_link as link, steward_seat
from room.seatreg import SeatError
from room.seating import Seating
from room.store import Store
from room.tests.attest_legacy import legacy_request
from room.tests.test_steward_seat import ID, ID2, Seat, VacantOCChecks

_wire = mock.patch.object(link.attest, "request", legacy_request)
setUpModule, tearDownModule = _wire.start, _wire.stop      # the tests below fake the wire; test_attest.py pins attest.request itself

ARC = "ARC_ONE"
ROWS = {"alpha": {"id": "alpha", "arc": ARC}, "beta": {"id": "beta", "arc": ARC}, "steward": {"id": "steward", "arc": "STEWARD"}}
TOKENS = {"alpha": "a" * 40, "beta": "b" * 40, "steward": "s" * 40}


class VacantStewardOC(VacantOCChecks, Seat):
    def start_oc(self, receipt=ID):
        return steward_seat.recover(self.seats, self.once, self.record_outcome, receipt, "alpha")


class Recover(Seat):
    """steward_seat.recover: one existing OC seat or nothing."""

    def recover(self, caller="alpha", receipt=ID):
        return steward_seat.recover(self.seats, self.once, self.record_outcome, receipt, caller)

    def refused(self, word, caller="alpha", receipt=ID):
        with self.assertRaises(SeatError) as cm:
            self.recover(caller, receipt)
        self.assertEqual(cm.exception.status, 409, cm.exception.detail)
        self.assertIn(word, cm.exception.detail)

    def dead_oc(self, resume=True):
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": resume, "fresh": True, "blocked": None}

    def without_oc(self):
        """No chair holds OC: the shape where seat() would ADD one."""
        cfg = roomconfig.current()
        self.chairs(oc=dataclasses.replace(cfg.chairs["oc"], roles=("ENG",)))

    def test_a_vacant_sole_holder_is_started_and_nothing_is_added(self):
        count = len(roomconfig.current().chairs)
        out = self.recover()
        self.assertEqual((out["outcome"], out["seat"]), (steward_seat.STARTED, "oc"))
        self.assertEqual(self.occ.spawned, [("oc", "steward", True)])
        self.assertEqual((len(roomconfig.current().chairs), self.added()), (count, []))

    def test_a_sole_holder_proved_dead_is_recovered_with_its_session_else_fresh(self):
        self.dead_oc()
        out = self.recover()
        self.assertEqual((out["outcome"], out["seat"], out["how"]), (steward_seat.RECOVERED, "oc", "resume"))
        self.assertEqual((self.occ.recovered, self.occ.resumed), ([("oc", 2)], ["oc"]))
        self.occ.busy.clear()
        self.dead_oc(resume=False)
        self.assertEqual(self.recover(receipt=ID2)["how"], "fresh")

    def test_no_oc_holder_is_refused_and_never_added(self):
        """Red control: on this very fixture seat() adds a seat (so the instrument can see an add), recover() refuses and adds none."""
        self.without_oc()
        self.refused("0 holders")
        self.assertEqual((self.added(), self.occ.spawned, self.occ.recovered), ([], [], []))
        self.assertEqual(self.seat("OC", ID2)["outcome"], steward_seat.SEATED)
        self.assertEqual(len(self.added()), 1)

    def test_two_oc_holders_are_refused_vacant_or_not(self):
        self.chairs(oc2=roomconfig.Chair(vendor="claude", roles=("OC",)))
        self.refused("2 holders")
        self.occ.busy.update(oc=["it has a current occupant"], oc2=["it has a current occupant"])
        self.refused("2 holders", receipt=ID2)
        self.assertEqual((self.occ.spawned, self.occ.recovered, self.added()), ([], [], []))

    def test_a_live_unreadable_or_changing_holder_is_not_touched_and_the_refusal_is_recorded(self):
        self.occ.busy["oc"] = ["it has a current occupant"]
        self.occ.dead["oc"] = {"generation": 2, "resume": False, "fresh": False, "blocked": "oc generation 2: its process is still running"}
        self.refused("not proved dead")
        self.refused("refused (receipt")                                  # the same receipt: the recorded refusal, never a rerun
        self.assertEqual((self.occ.recovered, self.occ.spawned), ([], []))

    def test_a_start_that_fails_on_a_vacant_holder_is_refused_and_the_seat_kept(self):
        self.occ.fail = RuntimeError("no slot")
        self.refused("no slot")
        self.assertEqual(self.added(), [])
        self.assertIn("oc", roomconfig.current().chairs)

    def test_a_repeat_answers_the_first_outcome_and_runs_nothing_twice(self):
        self.dead_oc()
        self.recover()
        again = self.recover()
        self.assertEqual((again["outcome"], again["repeat"]), (steward_seat.RECOVERED, True))
        self.assertEqual((len(self.occ.recovered), len(self.occ.spawned)), (1, 1))

    def test_a_receipt_is_bound_to_its_caller_and_to_the_action(self):
        self.recover("alpha")
        self.refused("another action", caller="beta")                      # the same id from another room is not a replay
        with self.assertRaises(SeatError) as cm:                           # nor is it the seat_missing_role ask
            self.seat("OC")
        self.assertIn("another action", cm.exception.detail)
        self.assertEqual(len(self.occ.spawned), 1)

    def test_a_bad_receipt_id_is_refused_before_anything_is_read(self):
        with mock.patch.object(roomconfig, "current") as current:
            for bad in (None, "", ID[:-1], ID.upper(), 5):
                with self.subTest(bad=bad), self.assertRaises(SeatError) as cm:
                    self.recover(receipt=bad)
                self.assertEqual(cm.exception.status, 400)
        current.assert_not_called()


class Route(unittest.TestCase):
    """POST /api/steward/recover_seat on the steward room: the caller is its link credential's room."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        folder = self.tmp / "state" / link.LINK_DIR
        folder.mkdir(parents=True)
        for name, token in TOKENS.items():
            (folder / f"{name}.in").write_text(token, encoding="ascii")
        for patch in (mock.patch.object(config, "ROOM_HOME", self.tmp), mock.patch.object(config, "STATE", self.tmp / "state"),
                      mock.patch.object(config, "PROJECT", "steward"), mock.patch.object(config, "ROOM_ARC", "STEWARD"),
                      mock.patch.object(registry, "load", lambda *a, **k: ROWS),
                      mock.patch.object(steward, "is_steward_room", return_value=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.seats = types.SimpleNamespace(occupancy=object())          # the seat registry (seatreg.Seats), which owns the occupancy
        room = types.SimpleNamespace(log=self.log, store=self.store, arc="STEWARD", mode=None, phase_ledger=None, seats=self.seats)
        seating = Seating(self.tmp / "seating.json", chairs=())         # the real class: it has no occupancy attribute
        self.srv = server.make_server(self.store, "tok", port=0, room=room, seating=seating)
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def send(self, body=None, token=TOKENS["alpha"], raw=None, receipt=ID):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}),
                   **({"X-Steward-Receipt": receipt} if receipt else {})}
        conn.request("POST", "/api/steward/recover_seat", raw if raw is not None else json.dumps({} if body is None else body), headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_a_bad_bearer_gets_the_one_fixed_body_before_the_body_or_state_is_read(self):
        before = len(self.store.events)
        with mock.patch.object(steward_seat, "recover") as recover:
            for token in (None, "", "z" * 40, "tok", TOKENS["steward"]):
                with self.subTest(token=token):
                    self.assertEqual(self.send(raw="{not json", token=token), (403, {"error": "refused", "detail": link.REFUSED}))
        recover.assert_not_called()
        self.assertEqual(len(self.store.events), before)

    def test_the_caller_comes_from_the_credential_never_the_body(self):
        result = {"outcome": "recovered", "seat": "oc", "how": "resume", "receipt": ID}
        with mock.patch.object(steward_seat, "recover", return_value=result) as recover:
            code, out = self.send(token=TOKENS["beta"])
        self.assertEqual((code, out), (200, {"outcome": "recovered", "seat": "oc", "how": "resume", "receipt": {"id": ID}}))
        seats, _, _, receipt, caller = recover.call_args.args
        self.assertEqual((seats, receipt, caller), (self.seats, ID, "beta"))

    def test_the_body_is_exactly_empty_and_a_key_is_refused_by_name(self):
        with mock.patch.object(steward_seat, "recover") as recover:
            for body, said in (({"room": "beta"}, "room"), ({"role": "OC"}, "role"), ([1], "exactly {}"), ("x", "exactly {}")):
                with self.subTest(body=body):
                    code, out = self.send(body)
                    self.assertEqual(code, 400)
                    self.assertIn(said, out["detail"])
        recover.assert_not_called()

    def test_a_refusal_keeps_its_status_and_reason(self):
        with mock.patch.object(steward_seat, "recover", side_effect=SeatError(409, "OC is occupied and not proved dead: oc: running")):
            code, out = self.send()
        self.assertEqual(code, 409)
        self.assertIn("not proved dead", out["detail"])

    def test_any_other_room_has_no_such_route(self):
        with mock.patch.object(steward, "is_steward_room", return_value=False), mock.patch.object(steward_seat, "recover") as recover:
            code, _ = self.send()
        self.assertEqual(code, 404)
        recover.assert_not_called()


class Client(unittest.TestCase):
    """steward_link.recover_steward_seat: the fixed path, an empty body, the room's own token."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        (self.home / "state").mkdir()
        (self.home / "state" / "steward_link_out.token").write_text(TOKENS["alpha"], encoding="ascii")
        for patch in (mock.patch.object(config, "ROOM_HOME", self.home), mock.patch.object(config, "PROJECT", "alpha"),
                      mock.patch.object(steward, "is_steward_room", return_value=False),
                      mock.patch.object(link.service, "lookup", return_value={"port": 8781}),
                      mock.patch.object(link.local_http, "identity", return_value={"room_id": "steward"})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_it_posts_the_fixed_path_and_empty_body_with_the_receipt_and_the_rooms_token(self):
        seen = []

        def answer(opened):
            request = opened()
            seen.append(request)
            return 200, b'{"outcome": "started"}'
        with mock.patch.object(link.local_http, "open_local", side_effect=lambda request, timeout: request), \
                mock.patch.object(link.local_http, "answer", side_effect=answer):
            status, parsed, receipt = link.recover_steward_seat(ID)
        [request] = seen
        self.assertEqual((status, parsed, receipt), (200, {"outcome": "started"}, ID))
        self.assertEqual((request.get_method(), request.full_url, request.data), ("POST", "http://127.0.0.1:8781/api/steward/recover_seat", b"{}"))
        self.assertEqual((request.get_header("Authorization"), request.get_header("X-steward-receipt")), (f"Bearer {TOKENS['alpha']}", ID))

    def test_nothing_leaves_when_not_enrolled_or_the_port_is_not_the_steward_or_this_is_the_steward(self):
        (self.home / "state" / "steward_link_out.token").unlink()
        with self.assertRaises(link.StewardLinkError) as cm:
            link.recover_steward_seat()
        self.assertEqual(cm.exception.kind, "not-enrolled")
        (self.home / "state" / "steward_link_out.token").write_text(TOKENS["alpha"], encoding="ascii")
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "other"}), \
                mock.patch.object(link.local_http, "open_local") as sent, self.assertRaises(link.StewardLinkError) as cm:
            link.recover_steward_seat()
        self.assertEqual(cm.exception.kind, "wrong-room")
        with mock.patch.object(steward, "is_steward_room", return_value=True), mock.patch.object(link.local_http, "open_local") as sent, \
                self.assertRaises(link.StewardLinkError):
            link.recover_steward_seat()
        with self.assertRaises(link.StewardLinkError):
            link.recover_steward_seat("short")
        sent.assert_not_called()

    def test_a_failure_before_the_request_is_unreachable_and_after_it_is_unknown(self):
        with mock.patch.object(link.local_http, "identity", side_effect=OSError("down")), \
                mock.patch.object(link.local_http, "open_local") as sent, self.assertRaises(link.StewardLinkError) as cm:
            link.recover_steward_seat(ID)
        self.assertEqual(cm.exception.kind, "unreachable")
        sent.assert_not_called()
        for failure in (TimeoutError("slow"), ConnectionResetError("cut"), http.client.RemoteDisconnected("cut")):
            with self.subTest(failure=type(failure).__name__), \
                    mock.patch.object(link.local_http, "open_local", side_effect=failure), self.assertRaises(link.StewardLinkError) as cm:
                link.recover_steward_seat(ID)
            self.assertEqual(cm.exception.kind, "unknown")
            self.assertIn("retry the same receipt_id", str(cm.exception))


class Tool(unittest.TestCase):
    """The steward_recover tool: an ordinary room's current OC, the client mocked."""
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
        self.reply = None
        patch = mock.patch.object(link, "recover_steward_seat", side_effect=self.answer)
        self.fake = patch.start()
        self.addCleanup(patch.stop)

    def answer(self, receipt_id=None):
        if callable(self.reply):
            return self.reply(receipt_id)
        return 200, {"receipt": {"id": receipt_id}, "outcome": "recovered", "seat": "oc", "how": "resume"}, receipt_id

    def use(self, chair="oc", **args):
        return self.room.call(chair, "steward_recover", args)

    def summaries(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "steward_call"]

    def test_the_oc_of_an_ordinary_room_recovers_and_the_answer_keeps_the_outcome_and_receipt(self):
        out = self.use(receipt_id=ID)
        self.fake.assert_called_once_with(ID)
        self.assertEqual((out["room"], out["receipt_id"], out["answer"]["outcome"], out["answer"]["how"]), ("steward", ID, "recovered", "resume"))
        self.assertEqual({k: self.summaries()[-1]["meta"][k] for k in ("kind", "outcome")}, {"kind": "recover", "outcome": "recovered"})

    def test_only_the_current_oc_of_a_room_that_is_not_the_steward_is_admitted(self):
        with self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
            self.use(chair="eng")
        prev = types.SimpleNamespace(chair="oc", role="prev", address="oc.prev")
        with self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
            self.room._steward_recover(prev, {})
        with mock.patch.object(steward, "is_steward_room", return_value=True), self.assertRaisesRegex(mcp.ToolError, "room_seat"):
            self.use()
        self.fake.assert_not_called()

    def test_an_argument_naming_a_room_role_or_seat_is_refused_by_name(self):
        for arg in ("room", "role", "seat"):
            with self.subTest(arg=arg), self.assertRaises(mcp.ToolError):
                self.use(**{arg: "oc"})
        self.fake.assert_not_called()

    def test_a_200_without_the_receipt_echo_and_seat_result_is_unknown_never_a_success(self):
        for answer in ({}, {"receipt": {"id": "f" * 32}, "outcome": "started", "seat": "oc"}, {"receipt": {"id": "ID"}, "outcome": "recovered", "seat": "oc"},
                       {"receipt": {"id": "ID"}, "outcome": "started"}, {"receipt": {"id": "ID"}, "outcome": "refused", "seat": "oc"}):
            with self.subTest(answer=answer):
                self.reply = lambda rid, a=answer: (200, json.loads(json.dumps(a).replace('"ID"', json.dumps(rid))), rid)
                with self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo.*receipt_id [0-9a-f]{32}.*do not rerun"):
                    self.use()
                self.assertEqual(self.summaries()[-1]["meta"]["outcome"], "unverified reply")

    def test_a_refusal_and_a_transport_failure_are_named_tool_errors_that_keep_the_receipt_id(self):
        self.reply = lambda rid: (409, {"error": "refused", "detail": "OC is occupied and not proved dead: oc: running"}, rid)
        with self.assertRaisesRegex(mcp.ToolError, f"answered 409: OC is occupied.*receipt_id {ID}"):
            self.use(receipt_id=ID)
        self.reply = None
        for kind in ("not-enrolled", "unreachable"):
            with mock.patch.object(link, "recover_steward_seat", side_effect=link.StewardLinkError(kind, "nope")), \
                    self.assertRaisesRegex(mcp.ToolError, f"{kind}.*receipt_id"):
                self.use()
            self.assertEqual(self.summaries()[-1]["meta"]["outcome"], f"failed: {kind}")

    def test_a_lost_answer_after_the_send_says_it_may_have_acted_and_keeps_the_receipt_id(self):
        err = link.StewardLinkError("unknown", "no answer; retry the same receipt_id to read the outcome")
        with mock.patch.object(link, "recover_steward_seat", side_effect=err), \
                self.assertRaisesRegex(mcp.ToolError, f"unknown.*retry the same receipt_id.*receipt_id [0-9a-f]{{32}}"):
            self.use()
        self.assertEqual(self.summaries()[-1]["meta"]["outcome"], "failed: unknown")

    def test_a_bad_receipt_id_is_refused_before_any_call(self):
        with self.assertRaisesRegex(mcp.ToolError, "32 lowercase hex"):
            self.use(receipt_id="short")
        self.fake.assert_not_called()


if __name__ == "__main__":
    unittest.main()
