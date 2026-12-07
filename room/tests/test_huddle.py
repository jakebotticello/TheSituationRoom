"""The huddle (oc room:147002): the owner plus the chairs they tick, one address `huddle`, one stored message.

    python -m unittest room.tests.test_huddle
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import bridge, db, huddle, jsonstore, mcp, roomconfig
from room.roomconfig import Chair, RoomConfig
from room.seating import Seating
from room.server import make_server
from room.store import Store

ARC = "T_arc"
SEATED = 1.0
CHAIRS = ("cc1", "cc2", "cc3", "oc")


@mock.patch.object(bridge, "WAKE_FYI_HOLD_S", 0)
class Huddle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        for p in (mock.patch.object(huddle, "PATH", self.dir / "huddle.json"),):
            p.start()
            self.addCleanup(p.stop)
        jsonstore._cache.clear()
        was = roomconfig.freeze(RoomConfig(chairs={c: Chair("claude", roles=("OC",) if c == "oc" else ("ENG",), arc=ARC)
                                                   for c in CHAIRS}))
        self.addCleanup(roomconfig.freeze, was)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        for c in CHAIRS:
            self.chairs.mint(c)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        seating = Seating(self.dir / "seating.json", chairs=CHAIRS, arc=ARC)
        self.srv = make_server(self.store, "tok", port=0, room=self.room, seating=seating)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def http(self, path, body=None, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok", **({"Origin": self.url} if origin else {})}
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET", headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def tick(self, *members):
        code, out = self.http("/api/huddle", {"arc": ARC, "members": list(members)})
        self.assertEqual(code, 200, out)

    def say(self, chair, to="huddle", body="hello"):
        return mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "say", "arguments": {"to": to, "body": body}}})["result"]

    def unread(self, chair):
        return [e["id"] for e in bridge.unread(self.store, chair, SEATED)]

    def wakes(self, chair):
        typed = []
        bridge.Waker(lambda c, text: typed.append(text) or {}).pass_(self.store, self.log, chair, ARC, idle=True, since=SEATED)
        return typed

    # ---- the members -------------------------------------------------------------------------------------------------
    def test_ticking_echoes_what_was_stored_and_a_get_reads_it_back(self):
        code, out = self.http("/api/huddle", {"arc": ARC, "members": ["oc", "cc2", "oc"]})
        self.assertEqual((code, out), (200, {"arc": ARC, "members": ["oc", "cc2"]}))
        self.assertEqual(self.http(f"/api/huddle?arc={ARC}")[1], {"arc": ARC, "members": ["oc", "cc2"], "events": []})
        self.assertEqual(json.loads((self.dir / "huddle.json").read_text(encoding="utf-8")),
                         {ARC: {"members": ["oc", "cc2"]}})

    def test_a_new_tick_that_is_no_seat_is_refused_by_name_and_nothing_is_stored(self):
        """oc#206: a relay participant ticked in the cockpit was dropped with a 200, so the tick read as saved and reached nobody."""
        self.tick("oc")
        code, out = self.http("/api/huddle", {"arc": ARC, "members": ["oc", "cc2", "relaypal"]})
        self.assertEqual(code, 400)
        self.assertIn("relaypal", out["detail"])
        self.assertEqual(huddle.members(ARC), ["oc"])

    def test_the_owner_in_the_list_is_ignored_not_refused(self):
        code, out = self.http("/api/huddle", {"arc": ARC, "members": ["oc", "jake", "cc2"]})
        self.assertEqual((code, out), (200, {"arc": ARC, "members": ["oc", "cc2"]}))

    def test_a_stored_member_whose_seat_is_gone_is_dropped_so_a_save_cannot_fail_on_a_dead_member(self):
        """oc#200 (owner room:157517): the Huddle's save was refused over a seat that no longer exists, five times."""
        self.tick("oc", "cc1")
        roomconfig.freeze(RoomConfig(chairs={c: Chair("claude", roles=("OC",) if c == "oc" else ("ENG",), arc=ARC)
                                             for c in CHAIRS if c != "cc1"}))
        code, out = self.http("/api/huddle", {"arc": ARC, "members": ["oc", "cc1", "cc2"]})
        self.assertEqual((code, out), (200, {"arc": ARC, "members": ["oc", "cc2"]}))
        self.assertEqual(huddle.members(ARC), ["oc", "cc2"])

    def test_members_and_route_skip_a_stored_id_that_is_no_seat_now(self):
        """oc#200 huddle F1: a seat renamed or removed since the tick must not be routed to or counted."""
        self.tick("cc1", "oc")
        roomconfig.freeze(RoomConfig(chairs={c: Chair("claude", roles=("OC",) if c == "oc" else ("ENG",), arc=ARC)
                                             for c in CHAIRS if c != "cc1"}))
        self.assertEqual(huddle.members(ARC), ["oc"])
        self.assertEqual(huddle.route(ARC, "oc")[0], ["jake"])
        with self.assertRaises(huddle.HuddleError):
            huddle.route(ARC, "cc1")

    def other_arc_seat(self):
        roomconfig.freeze(RoomConfig(chairs={**{c: Chair("claude", roles=("OC",) if c == "oc" else ("ENG",), arc=ARC)
                                                for c in CHAIRS}, "bx": Chair("claude", roles=("ENG",), arc="B_arc")}))

    def test_a_seat_of_another_arc_is_refused_by_name_and_nothing_is_stored(self):
        """cc11#6: the check was existence only, so a seat of another arc was ticked and sent this arc's huddle."""
        self.tick("oc")
        self.other_arc_seat()
        code, out = self.http("/api/huddle", {"arc": ARC, "members": ["oc", "bx"]})
        self.assertEqual(code, 400)
        self.assertIn("bx", out["detail"])
        self.assertEqual(huddle.members(ARC), ["oc"])

    def test_a_stored_member_that_is_another_arcs_seat_is_not_routed_to_and_a_save_drops_it(self):
        self.tick("oc", "cc1")
        roomconfig.freeze(RoomConfig(chairs={**{c: Chair("claude", roles=("OC",) if c == "oc" else ("ENG",), arc=ARC)
                                                for c in CHAIRS if c != "cc1"},
                                             "cc1": Chair("claude", roles=("ENG",), arc="B_arc")}))     # cc1 moved arcs
        self.assertEqual(huddle.members(ARC), ["oc"])
        code, out = self.http("/api/huddle", {"arc": ARC, "members": ["oc", "cc1", "cc2"]})
        self.assertEqual((code, out), (200, {"arc": ARC, "members": ["oc", "cc2"]}))

    def test_a_removed_seat_leaves_every_arcs_huddle(self):
        self.tick("cc1", "oc")
        # a row another arc stored before huddles were same-arc only: a removed seat still leaves it
        jsonstore.update(huddle.PATH, lambda table: table.update({"B_arc": {"members": ["cc1", "cc2"]}}))
        self.assertEqual(sorted(huddle.drop("cc1")), sorted([ARC, "B_arc"]))
        self.assertEqual(huddle.members(ARC), ["oc"])
        self.assertEqual(json.loads((self.dir / "huddle.json").read_text(encoding="utf-8"))["B_arc"], {"members": ["cc2"]})
        before = (self.dir / "huddle.json").read_bytes()
        self.assertEqual(huddle.drop("cc1"), [])
        self.assertEqual((self.dir / "huddle.json").read_bytes(), before, "nothing to drop writes nothing")

    def test_malformed_bodies_are_refused_by_name_and_store_nothing(self):
        for body, word in (({"arc": ARC}, "exactly"),
                           ({"arc": ARC, "members": [], "x": 1}, "exactly"), ({"arc": "", "members": []}, "arc"),
                           ({"arc": ARC, "members": "oc"}, "list")):
            with self.subTest(body=body):
                code, out = self.http("/api/huddle", body)
                self.assertEqual(code, 400)
                self.assertIn(word, out["detail"])
        self.assertFalse((self.dir / "huddle.json").exists())
        self.assertEqual(self.http("/api/huddle", {"arc": ARC, "members": []}, origin=False)[0], 403)
        self.assertEqual(self.http("/api/huddle")[0], 400, "a get needs its arc")

    # ---- a chair's say ---------------------------------------------------------------------------------------------
    def test_a_members_say_goes_to_the_owner_and_every_other_member_with_the_prefix_and_wakes_them(self):
        self.tick("cc1", "cc2", "oc")
        out = self.say("cc1")
        self.assertFalse(out["isError"], out)
        ev = next(e for e in self.store.events.values() if e.get("from") == "cc1")
        self.assertEqual(ev["to"], ["jake", "cc2", "oc"])
        self.assertTrue(ev["meta"]["huddle"])
        self.assertIs(ev["huddle"], True, "top level too, for the cockpit's feed")
        self.assertNotIn("cc1", ev["to"], "the sender is left out, so its own huddle message never wakes it")
        self.assertEqual(ev["body"], '[huddle with jake, cc1, cc2, oc: reply with to="huddle"]\nhello')
        self.assertEqual((self.unread("cc2"), self.unread("oc"), self.unread("cc1"), self.unread("cc3")),
                         ([ev["id"]], [ev["id"]], [], []))
        self.assertEqual(self.wakes("cc2"), ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])
        self.assertEqual(self.wakes("cc3"), [])

    def test_a_non_member_and_an_empty_huddle_are_refused_by_name_and_record_nothing(self):
        out = self.say("cc1")
        self.assertTrue(out["isError"])
        self.assertIn("nobody is in the T_arc huddle", out["content"][0]["text"])
        self.tick("cc2", "oc")
        out = self.say("cc3")
        self.assertTrue(out["isError"])
        self.assertIn("cc3 is not in the T_arc huddle (jake, cc2, oc)", out["content"][0]["text"])
        self.assertEqual([e for e in self.store.events.values() if e.get("kind") == "say"], [])

    def test_a_say_to_another_address_is_not_a_huddle_message(self):
        self.tick("cc1", "cc2")
        self.say("cc1", to=["cc2"])
        ev = next(e for e in self.store.events.values() if e.get("from") == "cc1")
        self.assertEqual((ev["to"], ev["body"], ev.get("meta", {}).get("huddle")), (["cc2"], "hello", None))
        self.assertNotIn("huddle", ev)

    # ---- the owner's say ------------------------------------------------------------------------------------------------
    def test_the_owners_say_to_the_huddle_reaches_every_member_and_is_in_the_feed_oldest_first(self):
        self.assertEqual(self.http("/api/say", {"chair": "huddle", "body": "hi"})[0], 400, "nobody ticked yet")
        self.tick("oc", "cc2")
        code, out = self.http("/api/say", {"chair": "huddle", "arc": ARC, "body": "hi"})
        self.assertEqual((code, out["to"]), (200, ["oc", "cc2"]))
        self.say("oc", body="reply")
        feed = self.http(f"/api/huddle?arc={ARC}")[1]["events"]
        self.assertEqual([(e["from"], e["to"]) for e in feed], [("jake", ["oc", "cc2"]), ("oc", ["jake", "cc2"])])
        self.assertEqual([e["huddle"] for e in feed], [True, True])
        self.assertTrue(feed[0]["body"].startswith('[huddle with jake, oc, cc2: reply with to="huddle"]\nhi'))
        self.assertEqual((self.unread("cc2"), self.unread("cc1")), ([feed[0]["id"], feed[1]["id"]], []))

    def test_arc_is_taken_only_for_the_huddle(self):
        code, out = self.http("/api/say", {"chair": "cc1", "arc": ARC, "body": "x"})
        self.assertEqual(code, 400)
        self.assertIn("only with chair 'huddle'", out["detail"])

    def test_the_feed_is_the_newest_page_oldest_first(self):
        self.tick("oc")
        with mock.patch.object(huddle, "PAGE_MAX", 2):
            for n in range(3):
                self.http("/api/say", {"chair": "huddle", "body": f"m{n}"})
            feed = self.http(f"/api/huddle?arc={ARC}")[1]["events"]
        self.assertEqual([e["body"].split("\n", 1)[1] for e in feed], ["m1", "m2"])


if __name__ == "__main__":
    unittest.main()
