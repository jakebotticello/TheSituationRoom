"""P57-5: SOP #1 at the owner-directed send. A routine wrap-up say to the owner is refused with the reason named, on the chair and the
guest path; an alert, a reply to his cited message and every other address go through (room/jake_say.py)."""
import unittest
from unittest import mock

from room import db, jake_say, mcp
from room.tests.test_guest_full import GuestFull

REASON = "turn-end reply"


class Fake:
    """A store that knows the events it is given, by id."""
    def __init__(self, *events):
        self.events = {e["id"]: e for e in events}

    def get(self, eid):
        return self.events.get(eid)


def ev(eid, frm="jake", to=("cc1",), arc="A"):
    return {"id": eid, "from": frm, "to": list(to), "arc": arc}


class Check(unittest.TestCase):
    def test_routine_say_to_jake_is_refused_and_names_the_reason(self):
        out = jake_say.check(Fake(), "cc1", "A", ["jake"], [], None)
        self.assertIn("SOP #1", out)
        self.assertIn(REASON, out)

    def test_other_addresses_and_an_original_huddle_are_not_checked(self):
        for to in (["oc"], ["room"], ["cc2", "@OC"], ["phone"]):
            self.assertIsNone(jake_say.check(Fake(), "cc1", "A", to, [], None), to)
        self.assertIsNone(jake_say.check(Fake(), "cc1", "A", ["jake", "cc2"], [], None, huddle=True))

    def test_alert_must_be_a_real_bool_and_only_on_a_say_to_jake(self):
        for bad in ("true", 1, 0, [], {}):
            self.assertEqual(jake_say.check(Fake(), "cc1", "A", ["jake"], [], bad), "say: alert must be true or false", bad)
        self.assertIsNone(jake_say.check(Fake(), "cc1", "A", ["jake"], [], True))
        self.assertEqual(jake_say.check(Fake(), "cc1", "A", ["cc2"], [], True), "say: alert is for a say to jake")
        self.assertEqual(jake_say.check(Fake(), "cc1", "A", ["jake", "cc2"], [], True, huddle=True), "say: alert is for a say to jake")
        self.assertIsNone(jake_say.check(Fake(), "cc1", "A", ["cc2"], [], False))
        self.assertIn("SOP #1", jake_say.check(Fake(), "cc1", "A", ["jake"], [], False))

    def test_only_a_jake_event_to_this_sender_on_this_arc_is_a_reply(self):
        store = Fake(ev("room:5"), ev("room:6", frm="cc2"), ev("room:7", to=("cc2",)), ev("room:8", arc="B"),
                     ev("room:9", to=("cc1", "cc2")))
        self.assertIsNone(jake_say.check(store, "cc1", "A", ["jake"], ["room:5"], None))
        self.assertIsNone(jake_say.check(store, "cc1", "A", ["jake"], ["room:9"], None))
        for ref in ("room:6", "room:7", "room:8", "room:404"):
            self.assertIn("SOP #1", jake_say.check(store, "cc1", "A", ["jake"], [ref], None), ref)
        self.assertIsNone(jake_say.check(store, "cc1", "A", ["jake"], ["room:6", "room:5"], None))      # one qualifying ref is enough

    def test_a_malformed_ref_is_skipped_never_a_crash(self):
        store = Fake(ev("room:5"))
        for ref in ("x", "room:", "room:0", "room:05", "room:5 ", "ROOM:5", "relay:A/f.md", "room:99999999999", "\n", 7, None):
            self.assertIn("SOP #1", jake_say.check(store, "cc1", "A", ["jake"], [ref], None), ref)


class Chair(GuestFull):
    def say(self, chair="cc1", **args):
        return self.chair(chair, "say", **args)

    def jake_msg(self, to=("cc1",), frm="jake", arc=None):
        return db.record(self.log, self.store, frm=frm, to=list(to), kind="say", arc=arc or self.room._arc("cc1"), body="owner")["id"]

    def events_before(self):
        return len(self.store.all_events())

    def test_a_routine_say_to_jake_is_refused_and_records_nothing(self):
        before = self.events_before()
        for to in ("jake", ["jake", "cc2"]):
            r = self.say(to=to, body="done, all green")
            self.assertTrue(r["isError"], to)
            self.assertIn("SOP #1", r["content"][0]["text"])
        self.assertEqual(self.events_before(), before)

    def test_an_alert_is_delivered_and_stamped(self):
        r = self.say(to="jake", body="the room is down", alert=True)
        self.assertFalse(r["isError"], r)
        self.assertIs(self.store.events[r["structuredContent"]["id"]]["meta"]["alert"], True)

    def test_a_reply_to_jakes_cited_message_is_delivered_and_a_stranger_message_is_not(self):
        mine, theirs = self.jake_msg(("cc1",)), self.jake_msg(("cc2",))
        self.assertFalse(self.say(to="jake", body="here is the answer", refs=[mine])["isError"])
        self.assertTrue(self.say(to="jake", body="x", refs=[theirs])["isError"])
        self.assertTrue(self.say(to="jake", body="x", refs=["not-an-id", "room:0"])["isError"])

    def test_a_bad_alert_value_is_refused_by_name(self):
        r = self.say(to="jake", body="x", alert="yes")
        self.assertTrue(r["isError"])
        self.assertIn("alert must be true or false", r["content"][0]["text"])
        r = self.say(to="cc2", body="x", alert=True)
        self.assertTrue(r["isError"])
        self.assertIn("alert is for a say to jake", r["content"][0]["text"])

    def test_every_other_say_is_unchanged(self):
        for to in ("cc2", "room", "oc"):
            self.assertFalse(self.say(to=to, body="x")["isError"], to)
        self.assertNotIn("alert", self.store.events[self.say(to="cc2", body="y")["structuredContent"]["id"]]["meta"] or {})

    def test_an_original_huddle_say_is_exempt(self):
        with mock.patch.object(mcp.huddle, "route", return_value=(["jake", "cc2"], "[huddle]\n")):
            r = self.say(to="huddle", body="a group message")
        self.assertFalse(r["isError"], r)
        self.assertIn("jake", r["structuredContent"]["to"])

    def test_a_decision_ask_to_jake_is_not_a_say(self):
        r = self.chair("cc1", "ask", to="jake", items=["D1: which design?"])
        self.assertFalse(r["isError"], r)


class Guest(GuestFull):
    def jake_msg(self, to):
        return db.record(self.log, self.store, frm="jake", to=list(to), kind="say", arc=self.guests.arc_of("cowork"), body="owner")["id"]

    def test_a_routine_say_to_jake_is_refused_and_records_nothing(self):
        before = len(self.store.all_events())
        text = self.refused("say", {"to": "jake", "body": "done"})
        self.assertIn("SOP #1", text)
        self.assertEqual(len(self.store.all_events()), before)

    def test_alert_and_a_cited_reply_go_through_with_the_alert_stamped(self):
        out = self.ok("say", {"to": "jake", "body": "urgent", "alert": True})
        self.assertIs(self.store.events[out["id"]]["meta"]["alert"], True)
        mine = self.jake_msg(["cowork"])
        out = self.ok("say", {"to": "jake", "body": "answer", "refs": [mine]})
        self.assertNotIn("alert", self.store.events[out["id"]]["meta"])

    def test_a_ref_to_a_message_for_someone_else_or_a_malformed_one_does_not_qualify(self):
        theirs = self.jake_msg(["cc1"])
        for refs in ([theirs], ["nope"], ["room:0"]):
            self.assertIn("SOP #1", self.refused("say", {"to": "jake", "body": "x", "refs": refs}), refs)

    def test_bad_alert_values_and_a_non_jake_alert_are_refused_by_name(self):
        self.assertIn("alert must be true or false", self.refused("say", {"to": "jake", "body": "x", "alert": "yes"}))
        self.assertIn("alert is for a say to jake", self.refused("say", {"to": "cc1", "body": "x", "alert": True}))

    def test_other_addresses_are_unchanged(self):
        for to in ("room", "cc1", "@OC"):
            self.ok("say", {"to": to, "body": "x"})


if __name__ == "__main__":
    unittest.main()
