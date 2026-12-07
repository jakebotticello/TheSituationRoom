"""P45-10 (orch#340): the drain stops a room's seats through the target's own lifecycle, OC last, and counts a seat gone only when
the room's seat list says so. A fake room stands in for the Steward link."""
import unittest

from room import steward_link, switchboard_drain


class FakeRoom:
    """chairs: {name: {"roles": [...], "generation": n, "state": "idle"}}. A seat_op stop makes the seat vanish after `lag` more
    state reads (None = never); `refuse` names seats whose stop the room refuses with a 409."""

    def __init__(self, chairs, lag=0, refuse=(), never=(), unreadable=False, rows=None):
        self.chairs = {name: dict(row) for name, row in chairs.items()}
        self.lag, self.refuse, self.never, self.unreadable, self.rows = lag, set(refuse), set(never), unreadable, rows
        self.stops, self.pending, self.reads, self.now = [], {}, 0, 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def call(self, room_id, endpoint, body=None, receipt_id=None):
        if endpoint == "state":
            self.reads += 1
            if self.unreadable:
                raise steward_link.StewardLinkError("unreachable", "not running")
            for name in list(self.pending):
                self.pending[name] -= 1
                if self.pending[name] < 0:
                    self.chairs[name]["state"] = "vacant"
                    del self.pending[name]
            rows = [{"chair": n, "generation": c["generation"], "state": c["state"], "roles": c["roles"]} for n, c in self.chairs.items()]
            if self.rows is not None:
                return 200, {"receipt": {"id": "r", "logged": True}, "data": {"seating": self.rows}}, receipt_id
            return 200, {"receipt": {"id": receipt_id or "r", "logged": True}, "data": {"seating": rows}}, receipt_id   # the real envelope: server._steward_export
        seat = body["seat"]
        self.stops.append((seat, body["generation"], body["force"], body["op"]))
        if seat in self.refuse:
            return 409, {"error": "refused", "detail": f"{seat} has a handoff open: cancel it first"}, receipt_id   # server._error
        if seat not in self.never:
            self.pending[seat] = self.lag
        self.chairs[seat]["state"] = "stopping"
        return 200, {"outcome": "stopping", "seat": seat, "receipt": {"id": receipt_id}}, receipt_id


CHAIRS = {"oc": {"roles": ["OC"], "generation": 44, "state": "idle"},
          "eng": {"roles": ["ENG"], "generation": 7, "state": "working"},
          "val": {"roles": ["VAL"], "generation": 3, "state": "idle"},
          "idle_seat": {"roles": ["DESK"], "generation": 0, "state": "vacant"}}


def run(room, **kw):
    return switchboard_drain.drain("alpha", call=room.call, sleep=room.sleep, clock=room.clock, **kw)


class Drain(unittest.TestCase):
    def test_every_occupied_seat_is_stopped_with_its_generation_and_force_and_oc_is_last(self):
        room = FakeRoom(CHAIRS, lag=2)
        gone = run(room)
        self.assertEqual(gone, ["eng", "val", "oc"])
        self.assertEqual(room.stops, [("eng", 7, True, "stop"), ("val", 3, True, "stop"), ("oc", 44, True, "stop")])   # a vacant seat is never asked

    def test_a_stopping_echo_is_not_proof_the_wait_holds_until_the_seat_list_clears(self):
        room = FakeRoom({"eng": CHAIRS["eng"]}, lag=5)
        run(room)
        self.assertGreaterEqual(room.reads, 6)

    def test_a_seat_the_room_refuses_is_named_oc_is_left_running_and_the_listener_is_not_to_be_stopped(self):
        room = FakeRoom(CHAIRS, refuse=["eng"])
        with self.assertRaises(switchboard_drain.DrainRefused) as caught:
            run(room)
        text = str(caught.exception)
        self.assertIn("eng: the room refused to stop it (eng has a handoff open: cancel it first)", text)
        self.assertIn("oc: left running because other seats are still up", text)
        self.assertIn("Pressing Stop again retries", text)
        self.assertNotIn(("oc", 44, True, "stop"), room.stops)          # OC is not stopped over a refusing seat
        self.assertIn(("val", 3, True, "stop"), room.stops)             # the others still are

    def test_a_seat_that_never_clears_times_out_named_and_is_not_claimed_stopped(self):
        room = FakeRoom({"eng": CHAIRS["eng"]}, never=["eng"])
        with self.assertRaises(switchboard_drain.DrainRefused) as caught:
            run(room, per_seat_s=5)
        self.assertIn("eng: it was still running when the wait ended", str(caught.exception))
        self.assertLessEqual(room.now, 7)

    def test_the_total_budget_bounds_the_waiting_and_a_seat_not_reached_is_named(self):
        """The budget bounds the WAITS and whether the next seat is asked; one link call keeps steward_link's own transport budget."""
        room = FakeRoom(CHAIRS, never=["eng", "val", "oc"])
        with self.assertRaises(switchboard_drain.DrainRefused) as caught:
            run(room, per_seat_s=60, total_s=10)
        self.assertLessEqual(room.now, 12)
        self.assertIn("val: not reached before the time limit", str(caught.exception))
        self.assertEqual([s[0] for s in room.stops], ["eng"])

    def test_the_real_state_envelope_is_read_not_a_bare_seating_key(self):
        """steward_link.call -> (200, {"receipt": ..., "data": {"seating": [...]}}, receipt): a bare {"seating": ...} is NOT that reply."""
        self.assertEqual(run(FakeRoom(CHAIRS)), ["eng", "val", "oc"])
        bare = FakeRoom(CHAIRS)
        bare.call = lambda room_id, endpoint, body=None, receipt_id=None: (200, {"seating": []}, None)
        with self.assertRaises(switchboard_drain.DrainRefused) as caught:
            run(bare)
        self.assertIn("without a seat list", str(caught.exception))

    def test_a_malformed_seat_list_is_unreadable_never_empty(self):
        for rows in ([None, 3, "x"], [{"chair": "eng"}], [{"state": "idle"}], {"unknown": "no roster yet"}):
            with self.subTest(rows=rows), self.assertRaises(switchboard_drain.DrainRefused) as caught:
                run(FakeRoom(CHAIRS, rows=rows))
            self.assertIn("seat list could not be read", str(caught.exception))

    def test_a_read_that_fails_after_some_seats_stopped_says_which_and_not_nothing_was_stopped(self):
        room = FakeRoom(CHAIRS)
        real = room.call
        def call(room_id, endpoint, body=None, receipt_id=None):
            if endpoint == "state" and room.stops and room.now >= 0 and len(room.stops) >= 2:
                raise steward_link.StewardLinkError("timeout", "no answer")
            return real(room_id, endpoint, body, receipt_id)
        room.call = call
        with self.assertRaises(switchboard_drain.DrainRefused) as caught:
            run(room)
        text = str(caught.exception)
        self.assertNotIn("nothing was stopped", text)
        self.assertIn("The room was left running", text)
        self.assertIn("Seats already stopped before that: eng", text)

    def test_an_unreadable_seat_list_stops_nothing_and_is_never_read_as_empty(self):
        room = FakeRoom(CHAIRS, unreadable=True)
        with self.assertRaises(switchboard_drain.DrainRefused) as caught:
            run(room)
        self.assertIn("seat list could not be read", str(caught.exception))
        self.assertEqual(room.stops, [])

    def test_a_seat_already_stopping_is_waited_on_not_asked_again(self):
        room = FakeRoom({"eng": dict(CHAIRS["eng"], state="stopping")}, lag=1)
        room.pending["eng"] = 1
        run(room)
        self.assertEqual(room.stops, [])

    def test_a_row_with_no_generation_is_named_not_guessed(self):
        room = FakeRoom({"eng": dict(CHAIRS["eng"], generation=None)})
        with self.assertRaises(switchboard_drain.DrainRefused) as caught:
            run(room)
        self.assertIn("eng: it has no recorded generation to stop", str(caught.exception))
        self.assertEqual(room.stops, [])

    def test_a_room_with_no_occupied_seat_drains_to_nothing(self):
        self.assertEqual(run(FakeRoom({"idle_seat": CHAIRS["idle_seat"]})), [])


if __name__ == "__main__":
    unittest.main()
