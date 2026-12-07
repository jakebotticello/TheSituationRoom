"""P51 B3: `@team_<id>` in `to` reaches the seats on that team (LEAD included), on the event's own arc, and resolves when the
mail is READ, as a role does: the inbox serves it, the nudge carries it, the Waker wakes for it, from one predicate
(`bridge.address_holds`). Fixtures are test_roles_delivery's.

    python -m unittest room.tests.test_team_routing
"""
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from room import bridge, db, guest_room, hidden_seats, mcp, roomconfig
from room.roomconfig import Chair, RoomConfig
from room.store import Store

ARC, OTHER = "T_arc", "T_other"
SEATED = 1.0
WAKE = "#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"


def config(**seats):
    """name = (roles, team) or (roles, team, arc); every chair runs claude."""
    return RoomConfig(chairs={n: Chair("claude", roles=tuple(s[0]), team=s[1], arc=s[2] if len(s) > 2 else ARC) for n, s in seats.items()})


def alpha():
    return config(lead=(("LEAD",), "alpha"), e1=(("ENG",), "alpha"), e2=(("ENG",), "alpha"), f1=(("ENG",), "beta"),
                  lead2=(("LEAD",), "beta"), cc1=(("DESK",), None), oc=(("OC",), None), x1=(("ENG",), "alpha", OTHER))


class Fixture(unittest.TestCase):
    def setUp(self):
        hold = mock.patch.object(bridge, "WAKE_FYI_HOLD_S", 0)       # routing, not bundling: FYI says wake at once
        hold.start()
        self.addCleanup(hold.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(setattr, hidden_seats, "PATH", hidden_seats.PATH)
        hidden_seats.PATH = tmp / "hidden_seats.json"
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        for c in ("lead", "e1", "e2", "f1", "lead2", "cc1", "oc", "x1"):
            self.chairs.mint(c)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        was = roomconfig.freeze(alpha())
        self.addCleanup(roomconfig.freeze, was)

    def mail(self, to, frm="oc", arc=ARC, kind="say"):
        return db.record(self.log, self.store, frm=frm, to=to, kind=kind, arc=arc, body="x")

    def unread(self, chair):
        return [e["id"] for e in bridge.unread(self.store, chair, SEATED)]

    def wakes(self, chair):
        typed = []
        bridge.Waker(lambda c, text: typed.append(text) or {}).pass_(self.store, self.log, chair, ARC, idle=True, since=SEATED)
        return typed

class TeamMail(Fixture):
    def test_team_mail_reaches_its_seats_and_the_lead_and_nobody_else(self):
        ev = self.mail(["@team_alpha"])
        for chair in ("lead", "e1", "e2"):
            self.assertEqual(self.unread(chair), [ev["id"]], chair)
        for chair in ("f1", "lead2", "cc1", "oc", "x1"):          # another team, DESK, OC, and a team-alpha seat on another arc
            self.assertEqual(self.unread(chair), [], chair)

    def test_the_sender_is_not_handed_its_own_team_mail(self):
        ev = self.mail(["@team_alpha"], frm="e1")
        self.assertEqual((self.unread("e1"), self.unread("lead"), self.unread("e2")), ([], [ev["id"]], [ev["id"]]))
        self.assertEqual(self.wakes("e1"), [])

    def test_a_team_seat_is_woken_and_a_non_member_is_not(self):
        self.mail(["@team_alpha"])
        self.assertEqual(self.wakes("e1"), [WAKE])
        self.assertEqual(self.wakes("f1"), [])
        self.assertEqual(self.wakes("cc1"), [])

    def test_an_idle_member_whose_gate_token_is_primed_is_woken_when_team_mail_arrives(self):
        """The Waker's skip token keys on mail_addresses, so the team address must be in it or the mail is delivered and never wakes."""
        typed = []
        waker = bridge.Waker(lambda c, text: typed.append(text) or {})
        self.assertIsNone(waker.pass_(self.store, self.log, "e1", ARC, idle=True, since=SEATED))
        self.mail(["@team_alpha"])
        waker.pass_(self.store, self.log, "e1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed, [WAKE])

    def test_the_wake_addresses_carry_the_team_only_for_its_members(self):
        cfg = roomconfig.current()
        self.assertIn("@team_alpha", bridge.mail_addresses("e1", cfg))
        self.assertIn("@team_beta", bridge.mail_addresses("lead2", cfg))
        for chair in ("cc1", "oc", "ghost"):                              # no team, or no such chair
            self.assertFalse([a for a in bridge.mail_addresses(chair, cfg) if a.startswith("@team_")], chair)

    def test_the_role_address_still_reaches_every_lead_and_no_team_member(self):
        ev = self.mail(["@LEAD"])
        self.assertEqual((self.unread("lead"), self.unread("lead2")), ([ev["id"]], [ev["id"]]))
        for chair in ("e1", "f1", "cc1", "oc"):
            self.assertEqual(self.unread(chair), [], chair)

    def test_a_team_resolves_on_the_events_own_arc_never_another(self):
        ev = self.mail(["@team_alpha"], arc=OTHER)
        self.assertEqual(self.unread("x1"), [ev["id"]])                # the OTHER arc's team alpha
        for chair in ("lead", "e1", "e2"):
            self.assertEqual(self.unread(chair), [], chair)

    def test_a_team_resolves_when_the_mail_is_read_across_attach_release_and_a_successor(self):
        ev = self.mail(["@team_alpha"])
        self.assertEqual((self.unread("f1"), self.unread("e1")), ([], [ev["id"]]))
        roomconfig.freeze(config(lead=(("LEAD",), "alpha"), e1=(("ENG",), None), e2=(("ENG",), "alpha"), f1=(("ENG",), "alpha")))
        self.assertEqual(self.unread("f1"), [ev["id"]], "attached: it reads it, as its mail floor allows")
        self.assertEqual(self.unread("e1"), [], "released: it no longer reads or wakes for it")
        self.assertEqual(self.wakes("e1"), [])
        self.assertEqual(self.unread("e2"), [ev["id"]], "a successor on the same chair, same team, reads it")

    def test_only_a_whole_team_address_reaches_a_team(self):
        for to in (["@team_"], ["@team_alpha2"], ["team_alpha"], ["x@team_alpha"], ["@team_alpha "], ["@TEAM_alpha"]):
            self.mail(to)
        self.assertEqual(self.unread("e1"), [])
        self.assertEqual(self.wakes("e1"), [])


class TeamSay(Fixture):
    """The say tool: a team is checked at send as a role is, and an ask never takes one."""

    def say(self, who, to):
        return self.room.call(who, "say", {"to": to, "body": "go"})

    def test_a_say_to_a_team_reaches_the_others_and_records_who_it_reached(self):
        out = self.say("lead", "@team_alpha")
        self.assertEqual((self.unread("e1"), self.unread("e2"), self.unread("lead")), ([out["id"]], [out["id"]], []))
        self.assertEqual(mcp.resolved(["@team_alpha"], "lead"), {"@team_alpha": ["e1", "e2"]})

    def test_a_team_nobody_else_is_on_reaches_nobody_and_is_refused(self):
        with self.assertRaisesRegex(mcp.ToolError, "reaches nobody"):
            self.say("lead", "@team_gamma")                              # no such team
        roomconfig.freeze(config(lead=(("LEAD",), "alpha"), f1=(("ENG",), "beta")))
        with self.assertRaisesRegex(mcp.ToolError, "reaches nobody"):
            self.say("lead", "@team_alpha")                              # only the sender is on it
        out = self.say("lead", "@team_beta")                             # any chair may say to a team that has a seat besides itself
        self.assertEqual(self.unread("f1"), [out["id"]])

    def test_a_chair_on_another_arc_cannot_say_to_this_arcs_team(self):
        with self.assertRaisesRegex(mcp.ToolError, "reaches nobody"):
            self.say("x1", "@team_beta")                                 # team beta has no seat on x1's arc

    def test_an_ask_never_takes_a_team_address(self):
        with self.assertRaisesRegex(mcp.ToolError, "a team address"):
            self.room.call("lead", "ask", {"to": "@team_alpha", "items": ["D1: ok?"]})

    def test_a_guests_team_say_stays_refused(self):
        """A guest has no arc of its own here, so the address resolves on the room's arc; give that arc a team seat so only the guest rule can refuse."""
        roomconfig.freeze(RoomConfig(chairs={"e9": Chair("claude", roles=("ENG",), team="alpha"), "e8": Chair("claude", roles=("ENG",), team="alpha")}))
        self.assertEqual(mcp._addresses(["@team_alpha"], "say", None), ["@team_alpha"])        # the room's own check lets it through
        guest = guest_room.GuestRoom.__new__(guest_room.GuestRoom)
        guest.guests = SimpleNamespace(names=lambda: frozenset(), live=lambda name: True)
        guest.room = SimpleNamespace(occupancy=None)
        with self.assertRaisesRegex(mcp.ToolError, "not an address a guest may speak to"):
            guest._targets("visitor", ["@team_alpha"])


if __name__ == "__main__":
    unittest.main()
