"""orch#137 A2 (room/steward_vacancy.py): the Steward OC seat's down notice to each linked room's OC, with every effect injected.

    python -m unittest room.tests.test_steward_vacancy
"""
import unittest

from room import steward_link, steward_vacancy as vac

ENV = vac.envelope("oc", "dead", 1_700_000_000, 3)


def row(room, linked=True, state="up"):
    return {"id": room, "linked": linked, "state": state}


class Rig(unittest.TestCase):
    def setUp(self):
        self.rows, self.calls, self.written = [], [], []
        self.oc = {}                                     # room -> (address, reason) its brief gives
        self.answer = {}                                 # room -> (status, body) or an Exception

    def resolve(self, room):
        return self.oc.get(room, (f"oc@{room}tag", None))

    def call(self, room, endpoint, body, receipt_id=None):
        self.calls.append((room, endpoint, body, receipt_id))
        answer = self.answer.get(room, (200, {"outcome": "ok", "detail": "logged", "receipt": {"id": receipt_id}}))
        if isinstance(answer, Exception):
            raise answer
        return answer[0], answer[1], receipt_id

    def run_fan_out(self, env=ENV):
        return vac.fan_out(env, lambda *a: self.written.append(a), rooms=lambda: self.rows, resolve=self.resolve, call=self.call)

    def states(self):
        return {w[0]: (w[1], w[2]) for w in self.written}


class Envelope(unittest.TestCase):
    def test_the_body_names_the_state_the_first_observation_and_a_capped_count(self):
        self.assertIn("is dead (its process is gone), first seen 2023-11-14 22:13:20Z, 3 unread waiting", ENV["body"])
        self.assertIn("steward_recover", ENV["body"])
        self.assertIn("99+ unread", vac.envelope("oc", "vacant", 0, 250)["body"])
        self.assertIn("is vacant", vac.envelope("oc", "vacant", 0, 1)["body"])

    def test_a_receipt_is_the_same_for_the_same_episode_and_room_and_32_hex(self):
        a, b = vac.receipt_for("ep", "r1"), vac.receipt_for("ep", "r2")
        self.assertEqual(a, vac.receipt_for("ep", "r1"))
        self.assertNotEqual(a, b)
        self.assertTrue(steward_link.RECEIPT_ID.fullmatch(a))


class FanOut(Rig):
    def test_each_running_linked_room_gets_one_say_to_its_local_chair_only(self):
        self.rows = [row("r1"), row("r2")]
        self.oc = {"r1": ("oc@alpha", None), "r2": ("oc_b@beta", None)}
        self.run_fan_out()
        self.assertEqual([(c[0], c[1], c[2]["to"], c[2]["body"]) for c in self.calls],
                         [("r1", "say", "oc", ENV["body"]), ("r2", "say", "oc_b", ENV["body"])])
        self.assertEqual({w[0]: w[1] for w in self.written}, {"r1": "accepted", "r2": "accepted"})
        self.assertEqual([c[3] for c in self.calls], [vac.receipt_for(ENV["id"], "r1"), vac.receipt_for(ENV["id"], "r2")])

    def test_a_room_that_cannot_be_sent_to_is_named_not_reached_and_nothing_is_called(self):
        self.rows = [row("a", linked=False), row("b", state="not-listening"), row("c")]
        self.oc = {"c": (None, "its brief has no OC section")}
        self.run_fan_out()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.states(), {"a": ("not-reached", "not linked"), "b": ("not-reached", "the room is not-listening"),
                                         "c": ("not-reached", "its brief has no OC section")})

    def test_accepted_needs_200_the_receipt_and_outcome_ok(self):
        ok = {"detail": "logged"}
        self.rows = [row(r) for r in "abcdef"]
        self.answer = {
            "a": (200, {"outcome": "refused", "detail": "no", "receipt": {"id": vac.receipt_for(ENV["id"], "a")}}),
            "b": (200, {"outcome": "unknown", "detail": "?", "receipt": {"id": vac.receipt_for(ENV["id"], "b")}}),
            "c": (200, {"outcome": "ok", **ok, "receipt": {"id": "0" * 32}}),
            "d": (409, {"detail": "not here"}),
            "e": (503, {"detail": "down"}),
            "f": (200, None),
        }
        self.run_fan_out()
        self.assertEqual({k: v[0] for k, v in self.states().items()},
                         {"a": "refused", "b": "unknown", "c": "unknown", "d": "refused", "e": "unknown", "f": "unknown"})

    def test_a_send_that_may_have_left_is_unknown_and_one_that_never_left_is_not_reached(self):
        self.rows = [row("a"), row("b"), row("c"), row("d")]
        self.answer = {"a": steward_link.StewardLinkError("unreachable", "room a did not answer"),
                       "b": steward_link.StewardLinkError("not-enrolled", "room b is not enrolled"),
                       "c": OSError("cut"), "d": steward_link.StewardLinkError("wrong-room", "port")}
        self.run_fan_out()
        self.assertEqual({k: v[0] for k, v in self.states().items()},
                         {"a": "unknown", "b": "not-reached", "c": "unknown", "d": "not-reached"})

    def test_one_failure_does_not_stop_the_others_and_nothing_is_retried(self):
        self.rows = [row("a"), row("b")]
        self.answer = {"a": steward_link.StewardLinkError("unreachable", "x")}
        self.run_fan_out()
        self.assertEqual([c[0] for c in self.calls], ["a", "b"])
        self.assertEqual(self.states()["b"][0], "accepted")

    def test_an_unreadable_room_list_is_one_named_row_and_no_call(self):
        def broken():
            raise steward_link.StewardLinkError("registry", "will not read")
        vac.fan_out(ENV, lambda *a: self.written.append(a), rooms=broken, resolve=self.resolve, call=self.call)
        self.assertEqual((self.calls, [w[:2] for w in self.written]), ([], [(None, "not-reached")]))


if __name__ == "__main__":
    unittest.main()
