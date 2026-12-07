"""The native mail calls (P18-13 Piece B S2, plan r9 §3, §7): room/native.py behind /api/chair/native/<op>.

Each op refuses an unknown or missing key by name and a wrong session, epoch, generation or claim with a 409 that says
which; hello cuts a chair over only when it is a mods chair, capable, and nothing stands; status echoes the transport, the
epoch, idle and the open claim (also after a reload); settled leaves delivery unknown and marks nothing read.

    python -m unittest room.tests.test_native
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

from room import batches, bridge, db, mcp, native, roomconfig
from room.server import make_server
from room.store import Store
from room.writes import RoomError

ARC = "T_arc"
G, S = 1, "S1"


def refused(case, status, *needles):
    """A context manager asserting a RoomError with this status whose detail names every needle."""
    class Ctx:
        def __enter__(self):
            return self

        def __exit__(self, kind, err, tb):
            case.assertIsNotNone(err, "expected a RoomError, got none")
            case.assertIsInstance(err, RoomError)
            case.assertEqual(err.status, status)
            for n in needles:
                case.assertIn(n, err.detail)
            return True
    return Ctx()


class NativeBase(unittest.TestCase):
    launched = "native"          # the mail mode every chair's current generation was LAUNCHED with (its echo)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.tmp / "chair_tokens.json")
        self.tok = self.chairs.mint("c1", G)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        ref = lambda chair, role="current": types.SimpleNamespace(              # noqa: E731
            generation=G, echo={} if self.launched == "hook" else {"mail": self.launched})
        self.occ = types.SimpleNamespace(state=lambda chair: "idle", quiet_s=lambda chair: 60.0, ref=ref,
                                         chair_lock=lambda chair: threading.RLock())
        self.room.occupancy = self.occ

    def call(self, op, chair="c1", generation=G, **body):
        return native.handle(self.room, op, chair, generation, body)

    def hello(self, session=S, capable=True, **kw):
        return self.call("hello", session_id=session, capable=capable, v=native.VERSION, **kw)

    def mail(self, body="switch now", kind="order", to="c1"):
        return db.record(self.log, self.store, frm="oc", to=[to], kind=kind, arc=ARC, body=body)

    def events(self, name):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == name]


def _view_of(case):
    return native._view(case.store, "c1")


class Keys(NativeBase):
    GOOD = {
        "status": {"session_id": S, "v": 1},
        "hello": {"session_id": S, "capable": True, "v": 1},
        "claim": {"session_id": S, "epoch": 1},
        "receipt": {"session_id": S, "epoch": 1, "claim_id": "room:1", "stage": "accepted"},
        "bound": {"session_id": S, "epoch": 1, "claim_id": "room:1", "turn_id": "t1"},
        "settled": {"session_id": S, "epoch": 1, "claim_id": "room:1", "turn_id": "t1", "reason": "answer", "is_aborted": False},
    }

    def test_every_op_refuses_an_unknown_key_by_name(self):
        for op, good in self.GOOD.items():
            with self.subTest(op=op), refused(self, 400, "does not handle", "'bogus'"):
                native.handle(self.room, op, "c1", G, {**good, "bogus": 1})

    def test_every_op_refuses_a_missing_key_by_name(self):
        optional = native.OPTIONAL
        for op, good in self.GOOD.items():
            for key in good:
                if key in optional.get(op, ()):
                    continue
                with self.subTest(op=op, key=key), refused(self, 400, "needs", repr(key)):
                    native.handle(self.room, op, "c1", G, {k: v for k, v in good.items() if k != key})

    def test_a_bad_value_is_refused_by_name(self):
        for op, key, value in (("status", "v", 2), ("hello", "capable", "yes"), ("claim", "epoch", 0), ("claim", "epoch", True),
                               ("receipt", "stage", "settled"), ("bound", "turn_id", ""), ("settled", "is_aborted", "no"),
                               ("settled", "reason", 5), ("status", "session_id", "")):
            with self.subTest(op=op, key=key, value=value), refused(self, 400, key):
                native.handle(self.room, op, "c1", G, {**self.GOOD[op], key: value})

    def test_an_unknown_op_and_a_non_object_body_are_refused(self):
        with refused(self, 404, "no op 'ack'"):
            native.handle(self.room, "ack", "c1", G, {})
        with refused(self, 400, "JSON object"):
            native.handle(self.room, "status", "c1", G, ["x"])

    def test_a_predecessor_is_refused_every_op(self):
        for op, good in self.GOOD.items():
            with self.subTest(op=op), refused(self, 403, "current occupant"):
                native.handle(self.room, op, "c1.prev", G, dict(good))


class Hello(NativeBase):
    def test_a_capable_mods_chair_with_nothing_standing_cuts_over(self):
        self.assertEqual(self.call("status", session_id=S, v=1)["transport"], "hook")
        self.assertEqual(self.hello(), {"transport": "native", "epoch": 1, "state": "enabled"})
        self.assertEqual([(e["meta"]["epoch"], e["meta"]["state"]) for e in self.events("transport_epoch")],
                         [(1, "fenced"), (1, "enabled")])
        self.assertEqual(self.events("native_hello")[0]["meta"]["capable"], True)

    def test_not_capable_is_recorded_and_the_chair_stays_on_the_hook(self):
        self.assertEqual(self.hello(capable=False), {"transport": "hook", "epoch": 0, "state": "enabled"})
        self.assertEqual(self.events("transport_epoch"), [])
        self.assertEqual(self.events("native_hello")[0]["meta"]["capable"], False)

    def test_a_generation_launched_with_hook_is_refused_by_name_and_records_nothing(self):
        self.launched = "hook"
        with refused(self, 403, "launched with mail hook"):
            self.hello()
        self.assertEqual((self.events("transport_epoch"), self.events("native_hello")), ([], []))

    def test_the_gate_is_the_launch_mode_not_the_seat_field(self):
        """Occupied-seat mode changes (REV 209160): the seat's desired mail moves, and hello answers by the launch."""
        for desired, launched, want in (("native", "hook", 403), ("hook", "native", 200)):
            with self.subTest(desired=desired, launched=launched):
                self.setUp()
                self.launched = launched
                with mock.patch.object(type(roomconfig.current()), "mail_of", lambda cfg, chair, d=desired: d):
                    if want == 403:
                        with refused(self, 403, "launched with mail hook"):
                            self.hello()
                        self.assertEqual(_view_of(self), {"transport": "hook", "epoch": 0, "state": "enabled"})
                    else:
                        self.assertEqual(self.hello()["transport"], "native")

    def test_a_generation_that_is_not_the_current_one_is_launched_with_hook(self):
        self.assertEqual(native.active_mail(self.room, "c1", G), "native")
        self.assertEqual(native.active_mail(self.room, "c1", G + 1), "hook")
        self.room.occupancy = None
        self.assertEqual(native.active_mail(self.room, "c1", G), "hook")

    def test_an_unresolved_attempt_refuses_the_cutover(self):
        stuck = [{"batch_id": "room:5", "claim_id": "room:6", "stage": "needs_resolve", "age_s": 5}]
        with mock.patch.object(batches, "unresolved", return_value=stuck), refused(self, 409, "room:6"):
            self.hello()
        self.assertEqual(self.events("transport_epoch"), [])

    def test_delivery_unknown_older_than_the_window_refuses_and_a_fresh_one_does_not(self):
        sent = {"room:9": db.utc_now()}
        with mock.patch.object(batches, "unresolved", return_value=[]), \
                mock.patch.object(bridge, "unconfirmed", return_value=sent):
            with mock.patch.object(native.time, "time", return_value=bridge.epoch_of({"ts": sent["room:9"]}) + 1000), \
                    refused(self, 409, "delivery_unknown", "room:9"):
                self.hello()
            self.assertEqual(self.hello()["transport"], "native")

    def test_an_unreadable_delivery_stamp_fails_closed(self):
        with mock.patch.object(batches, "unresolved", return_value=[]), \
                mock.patch.object(bridge, "unconfirmed", return_value={"room:9": None}), \
                refused(self, 409, "room:9"):
            self.hello()

    def test_hello_on_a_native_chair_changes_nothing_and_never_lifts_a_fence(self):
        self.hello()
        batches.fence(self.store, self.log, "c1", ARC, "native")
        before = len(self.events("transport_epoch"))
        self.assertEqual(self.hello(session="S2"), {"transport": "native", "epoch": 2, "state": "fenced"})
        self.assertEqual(len(self.events("transport_epoch")), before)


    def respawn(self, generation):
        """The chair's next generation, launched native: the room's current ref and credential move to it."""
        self.occ.ref = lambda chair, role="current": types.SimpleNamespace(generation=generation, echo={"mail": "native"})
        self.chairs.mint("c1", generation)

    def hello_at(self, generation, session):
        return self.call("hello", generation=generation, session_id=session, capable=True, v=native.VERSION)

    def test_a_respawn_lifts_a_fence_that_predates_its_first_hello(self):
        self.hello()
        batches.fence(self.store, self.log, "c1", ARC, "native")            # the watch fenced generation 1
        self.respawn(2)
        self.assertEqual(self.hello_at(2, "S2"), {"transport": "native", "epoch": 3, "state": "enabled"})

    def test_a_fence_logged_after_the_generations_first_hello_is_never_lifted_by_a_retry(self):
        self.hello()
        batches.fence(self.store, self.log, "c1", ARC, "native")
        self.respawn(2)
        self.hello_at(2, "S2")                                              # lifted: epoch 3
        batches.fence(self.store, self.log, "c1", ARC, "native")            # a fault after the new hello: epoch 4
        self.assertEqual(self.hello_at(2, "S3"), {"transport": "native", "epoch": 4, "state": "fenced"})

    def test_the_lift_goes_through_the_cutover_so_a_standing_attempt_still_refuses_it(self):
        self.hello()
        batches.fence(self.store, self.log, "c1", ARC, "native")
        self.respawn(2)
        stuck = [{"batch_id": "room:5", "claim_id": "room:6", "stage": "claimed", "age_s": 5}]
        with mock.patch.object(batches, "unresolved", return_value=stuck), refused(self, 409, "room:6"):
            self.hello_at(2, "S2")
        self.assertEqual(_view_of(self), {"transport": "native", "epoch": 2, "state": "fenced"})


class Mail(NativeBase):
    def setUp(self):
        super().setUp()
        self.hello()

    def mail_call(self, op, **body):
        return self.call(op, session_id=body.pop("session", S), epoch=body.pop("epoch", 1), **body)

    def attempt(self):
        self.mail()
        c = self.mail_call("claim")
        self.assertTrue(self.mail_call("bound", claim_id=c["claim_id"], turn_id="t1")["ok"])
        return c

    def test_a_claim_echoes_the_batch_the_claim_and_the_text_with_its_claim_line(self):
        order = self.mail()
        c = self.mail_call("claim")
        self.assertEqual(set(c), {"batch_id", "claim_id", "text"})
        self.assertTrue(c["text"].endswith(f"[room claim {c['claim_id']}]"))
        self.assertIn(order["id"], c["text"])
        self.assertEqual(self.mail_call("claim"), {"batch_id": None})            # one attempt stands

    def test_nothing_waiting_is_no_batch(self):
        self.assertEqual(self.mail_call("claim"), {"batch_id": None})

    def test_a_wrong_session_epoch_or_generation_is_refused_and_records_nothing(self):
        self.mail()
        with refused(self, 409, "'other'", "said hello"):
            self.mail_call("claim", session="other")
        with refused(self, 409, "native at 9"):
            self.mail_call("claim", epoch=9)
        with refused(self, 409, "generation 2"):
            self.call("claim", generation=2, session_id=S, epoch=1)
        self.assertEqual(self.events("batch_claim"), [])

    def test_a_session_that_said_it_was_not_capable_cannot_mail(self):
        self.hello(session="S2", capable=False)
        self.mail()
        with refused(self, 409, "capable session"):
            self.mail_call("claim", session="S2")

    def test_a_fenced_chair_is_told_no_batch_and_a_stale_epoch_is_refused(self):
        self.mail()
        batches.fence(self.store, self.log, "c1", ARC, "native")
        with refused(self, 409, "native at 1"):
            self.mail_call("claim")                                            # the epoch moved on: name the new one
        self.assertEqual(self.mail_call("claim", epoch=2), {"batch_id": None})  # fenced: nobody delivers

    def test_a_receipt_records_the_stage_once_and_refuses_a_repeat_or_a_stranger_claim(self):
        self.mail()
        c = self.mail_call("claim")
        self.assertEqual(self.mail_call("receipt", claim_id=c["claim_id"], stage="accepted"), {"ok": True, "stage": "accepted"})
        with refused(self, 409, "not recorded"):
            self.mail_call("receipt", claim_id=c["claim_id"], stage="accepted")
        with refused(self, 409, "not a claim of c1"):
            self.mail_call("receipt", claim_id="room:999999", stage="accepted")
        self.assertEqual([e["meta"]["stage"] for e in self.events("batch_receipt")], ["accepted"])

    def test_bound_binds_once_and_only_the_open_claim(self):
        self.mail()
        c = self.mail_call("claim")
        with refused(self, 409, "not a claim of c1"):
            self.mail_call("bound", claim_id="room:999999", turn_id="t1")
        self.assertEqual(self.mail_call("bound", claim_id=c["claim_id"], turn_id="t1"), {"ok": True, "stage": "bound"})
        with refused(self, 409, "already bound"):
            self.mail_call("bound", claim_id=c["claim_id"], turn_id="t2")

    def test_a_bound_answer_settles_and_marks_nothing_read(self):
        order = self.mail()
        c = self.mail_call("claim")
        self.mail_call("bound", claim_id=c["claim_id"], turn_id="t1")
        out = self.mail_call("settled", claim_id=c["claim_id"], turn_id="t1", reason="answer", is_aborted=False)
        self.assertEqual(out, {"ok": True, "stage": "settled"})
        self.assertEqual(self.events("delivered"), [])
        self.assertEqual(list(bridge.unconfirmed(self.store, "c1")), [order["id"]])

    def test_every_completion_that_is_not_a_bound_normal_answer_is_ambiguous(self):
        for i, (reason, aborted) in enumerate((("aborted", True), ("refusal", False), ("error", False), ("answer", True),
                                               ("answer", None), (None, False), (None, None))):
            with self.subTest(reason=reason, aborted=aborted):
                chair = f"d{i}"
                self.chairs.mint(chair)
                self.call("hello", chair=chair, session_id=S, capable=True, v=1)
                self.mail(to=chair)
                c = self.call("claim", chair=chair, session_id=S, epoch=1)
                self.call("bound", chair=chair, session_id=S, epoch=1, claim_id=c["claim_id"], turn_id="t1")
                body = {"claim_id": c["claim_id"], "turn_id": "t1", "session_id": S, "epoch": 1}
                if reason is not None:
                    body["reason"] = reason
                if aborted is not None:
                    body["is_aborted"] = aborted
                self.assertEqual(self.call("settled", chair=chair, **body), {"ok": True, "stage": "ambiguous"})
                self.assertEqual([u["stage"] for u in batches.unresolved(self.store, chair)], ["needs_resolve"])

    def test_settled_for_another_turn_or_claim_is_refused(self):
        c = self.attempt()
        with refused(self, 409, "not the turn it bound to"):
            self.mail_call("settled", claim_id=c["claim_id"], turn_id="t9", reason="answer", is_aborted=False)
        with refused(self, 409, "not a claim of c1"):
            self.mail_call("settled", claim_id="room:999999", turn_id="t1", reason="answer", is_aborted=False)

    def test_a_late_answer_settles_after_a_fence_at_the_claims_own_epoch_and_a_new_claim_does_not(self):
        c = self.attempt()
        batches.fence(self.store, self.log, "c1", ARC, "native")                # the order watch's whole remedy
        with refused(self, 409, "made at native epoch 1, not native at 2"):
            self.mail_call("settled", epoch=2, claim_id=c["claim_id"], turn_id="t1", reason="answer", is_aborted=False)
        out = self.mail_call("settled", claim_id=c["claim_id"], turn_id="t1", reason="answer", is_aborted=False)
        self.assertEqual(out, {"ok": True, "stage": "settled"})
        self.mail("next")
        self.assertEqual(self.mail_call("claim", epoch=2), {"batch_id": None})  # still fenced: nothing new is claimed

    def test_a_fenced_chairs_non_answer_is_a_409_not_a_200_that_recorded_nothing(self):
        c = self.attempt()
        batches.fence(self.store, self.log, "c1", ARC, "native")
        with refused(self, 409, "ambiguous receipt was not recorded"):
            self.mail_call("settled", claim_id=c["claim_id"], turn_id="t1", reason="aborted", is_aborted=True)
        self.assertEqual(self.events("batch_receipt"), [])

    def test_a_first_message_over_the_cap_is_claimed_as_a_zero_id_batch_and_stays_unread(self):
        self.mail("x" * (batches.CAP_CHARS + 1))
        c = self.mail_call("claim")
        self.assertIsNotNone(c["batch_id"])
        self.assertIn("mcp__room__inbox", c["text"])
        self.assertTrue(c["text"].endswith(f"[room claim {c['claim_id']}]"))
        self.assertEqual(self.mail_call("claim"), {"batch_id": None}, "one attempt stands")
        self.mail_call("bound", claim_id=c["claim_id"], turn_id="t1")
        out = self.mail_call("settled", claim_id=c["claim_id"], turn_id="t1", reason="answer", is_aborted=False)
        self.assertEqual(out, {"ok": True, "stage": "settled"})
        self.assertEqual((self.events("delivered"), bridge.unconfirmed(self.store, "c1")), ([], {}), "marks nothing read")
        again = self.mail_call("claim")
        self.assertNotEqual(again["claim_id"], c["claim_id"], "unread until the chair reads inbox, so the line repeats")

    def test_there_is_no_ack_and_no_release_route(self):
        for op in ("ack", "release", "acked", "resolve"):
            with self.subTest(op=op), refused(self, 404, "no op"):
                self.call(op, session_id=S)


class Status(NativeBase):
    def status(self, room=None):
        return native.handle(room or self.room, "status", "c1", G, {"session_id": S, "v": 1})

    def test_status_echoes_transport_epoch_state_idle_and_no_claim(self):
        self.assertEqual(self.status(), {"transport": "hook", "epoch": 0, "state": "enabled", "idle": True, "open_claim": None})
        self.hello()
        self.assertEqual(self.status(), {"transport": "native", "epoch": 1, "state": "enabled", "idle": True, "open_claim": None})

    def test_a_fence_is_learned_from_status(self):
        self.hello()
        batches.fence(self.store, self.log, "c1", ARC, "native")
        s = self.status()
        self.assertEqual((s["transport"], s["epoch"], s["state"]), ("native", 2, "fenced"))

    def test_idle_needs_the_room_to_say_idle_and_quiet_for_ten_seconds(self):
        for state, quiet, want in (("idle", 60.0, True), ("idle", native.IDLE_S, True), ("idle", 9.0, False),
                                   ("busy", 60.0, False), ("starting", 60.0, False)):
            with self.subTest(state=state, quiet=quiet):
                self.occ.state, self.occ.quiet_s = (lambda chair, s=state: s), (lambda chair, q=quiet: q)
                self.assertIs(self.status()["idle"], want)
        self.room.occupancy = None
        self.assertIs(self.status()["idle"], False)

    def test_the_open_claim_survives_a_reload(self):
        self.hello()
        self.mail()
        c = native.handle(self.room, "claim", "c1", G, {"session_id": S, "epoch": 1})
        store2 = Store()
        db.replay(self.log, store2)
        room2 = mcp.Room(store2, self.log, ARC, chairs=self.chairs)
        room2.occupancy = self.occ
        open_claim = self.status(room2)["open_claim"]
        self.assertEqual((open_claim["claim_id"], open_claim["batch_id"], open_claim["stage"]),
                         (c["claim_id"], c["batch_id"], "claimed"))

    def test_status_stamps_the_order_watchs_silence_clock(self):
        with mock.patch.object(native.time, "time", return_value=1234.5):
            self.status()
        self.assertEqual(self.room.native_seen, {"c1": 1234.5})


class Route(NativeBase):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs)
        self.port = self.srv.server_address[1]
        self.srv.origin = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, op, body, chair="c1", token=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/chair/native/{op}", data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "X-Room-Chair": chair,
                                                             "Authorization": f"Bearer {self.tok if token is None else token}"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_the_route_runs_the_same_function_and_echoes_what_it_recorded(self):
        st, out = self.post("hello", {"session_id": S, "capable": True, "v": 1})
        self.assertEqual((st, out["transport"], out["state"]), (200, "native", "enabled"))
        self.mail()
        st, c = self.post("claim", {"session_id": S, "epoch": out["epoch"]})
        self.assertEqual((st, sorted(c)), (200, ["batch_id", "claim_id", "text"]))
        self.assertEqual(len(self.events("batch_claim")), 1)                   # the echo is the log's, not a bare 200

    def test_a_refusal_is_a_4xx_that_names_it_and_the_wrong_token_is_403(self):
        st, out = self.post("status", {"session_id": S, "v": 1, "bogus": 1})
        self.assertEqual(st, 400)
        self.assertIn("bogus", json.dumps(out))
        self.assertEqual(self.post("claim", {"session_id": S, "epoch": 1})[0], 409)
        self.assertEqual(self.post("status", {"session_id": S, "v": 1}, token="wrong")[0], 403)
        self.assertEqual(self.post("nope", {"session_id": S})[0], 404)


if __name__ == "__main__":
    unittest.main()
