"""Progress (P36-32): the `progress` tool, the fold and GET /api/progress over a real log and store. Only the arc's OC sets or
clears; every refusal names its cause and writes nothing; the echo is the stored card with each ring's shown pct; a current over
its goal shows 100 and says so; the route is private and read-only.
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from room import db, mcp, progress, roomconfig
from room.server import make_server
from room.store import Store

ARC = "T_arc"
CONFIG = "".join(f'[chairs.{chair}]\nvendor = "claude"\nroles = ["{role}"]\narc = "{arc}"\n'
                 for chair, role, arc in (("c1", "ENG", ARC), ("o1", "OC", ARC), ("o2", "OC", "Other")))


def ring(label="Phase 1", current=3, goal=10):
    return {"label": label, "current": current, "goal": goal}


def sets(*rings, **over):
    return {"op": "set", "title": "Build", "rings": list(rings), **over}


class Progress(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        was = roomconfig.freeze(roomconfig.parse(CONFIG))
        self.addCleanup(roomconfig.freeze, was)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        self.srv = make_server(self.store, "tok", port=0, room=self.room)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tool(self, args, chair="o1"):
        r = mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": "progress", "arguments": args}})["result"]
        return r["structuredContent"] if not r["isError"] else r["content"][0]["text"]

    def get(self, path, token="tok"):
        req = urllib.request.Request(self.url + path, headers={"X-Room-Token": token} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def card(self, arc=ARC):
        return progress.card(progress.events_of(self.store), arc)

    def test_the_echo_is_the_stored_card_and_the_route_serves_the_same(self):
        out = self.tool(sets(ring(), ring("Boogers", 0, 5), ring("Done", 10, 10)))
        self.assertEqual((out["arc"], out["action"]), (ARC, "set"))
        self.assertEqual(out["progress"], self.card())
        self.assertEqual([(r["label"], r["pct"], r["over"]) for r in out["progress"]["rings"]],
                         [("Phase 1", 30, False), ("Boogers", 0, False), ("Done", 100, False)])
        status, body = self.get("/api/progress?arc=" + ARC)
        self.assertEqual((status, body["progress"]), (200, self.card()))
        self.assertIsNone(self.get("/api/progress?arc=Other")[1]["progress"])

    def test_percentage_rounds_half_up_and_clamps_and_over_is_flagged(self):
        rings = [ring("a", 1, 8), ring("b", 5, 3), ring("c", 1, 3), ring("d", 2.5, 100), ring("e", 0.004, 1)]
        got = [(r["pct"], r["over"]) for r in self.tool(sets(*rings))["progress"]["rings"]]
        self.assertEqual(got, [(13, False), (100, True), (33, False), (3, False), (0, False)])    # 12.5 rounds up to 13

    def test_a_goal_that_makes_the_quotient_infinite_clamps_and_a_huge_int_is_refused_by_name(self):
        out = self.tool(sets(ring("tiny goal", 1, 5e-324), ring("zero of tiny", 0, 5e-324)))
        self.assertEqual([(r["pct"], r["over"]) for r in out["progress"]["rings"]], [(100, True), (0, False)])
        self.assertEqual(self.tool({"op": "show"})["progress"]["rings"][0]["pct"], 100)      # the read path folds it again
        before = len(self.store.events)
        self.assertIn("finite number", self.tool(sets(ring(current=10 ** 400))))
        self.assertEqual(len(self.store.events), before)

    def test_an_empty_phase_is_zero_of_zero_and_a_nonzero_current_over_a_zero_goal_is_refused_by_name(self):
        out = self.tool(sets(ring("empty", 0, 0), ring("Done", 10, 10)))
        self.assertEqual([(r["label"], r["pct"], r["over"]) for r in out["progress"]["rings"]], [("empty", 0, False), ("Done", 100, False)])
        self.assertEqual(self.tool({"op": "show"})["progress"]["rings"][0]["pct"], 0)       # the read path folds it again
        before = len(self.store.events)
        self.assertIn("or 0 with current 0", self.tool(sets(ring("bad", 2, 0))))
        self.assertEqual(len(self.store.events), before)

    def test_a_set_replaces_the_card_and_clear_drops_it(self):
        self.tool(sets(ring("old")))
        self.tool(sets(ring("new"), title="Second"))
        self.assertEqual((self.card()["title"], [r["label"] for r in self.card()["rings"]]), ("Second", ["new"]))
        self.assertEqual(self.tool({"op": "clear"})["action"], "clear")
        self.assertIsNone(self.card())
        self.assertIn("has no card to clear", self.tool({"op": "clear"}))
        self.assertIsNone(self.tool({"op": "show"})["progress"])

    def test_a_set_is_a_record_not_mail_and_ten_rings_are_the_ceiling(self):
        out = self.tool(sets(*[ring(f"P{n}") for n in range(10)]))
        ev = self.store.events[out["event"]]
        self.assertEqual((ev["kind"], ev["meta"]["event"], ev["meta"]["chair"]), ("system", "progress", "o1"))
        self.assertEqual(self.store.bucket(("mail",)), ())
        self.assertEqual(len(self.card()["rings"]), 10)

    def test_only_the_arcs_oc_sets_or_clears_but_any_chair_reads_its_own_arc(self):
        before = len(self.store.events)
        self.assertIn("only the arc's OC", self.tool(sets(ring()), chair="c1"))
        self.assertIn("only the arc's OC", self.tool({"op": "clear"}, chair="c1"))
        self.assertEqual(len(self.store.events), before)
        self.tool(sets(ring("mine")))
        self.tool(sets(ring("theirs")), chair="o2")
        self.assertEqual(self.tool({"op": "show"}, chair="c1")["progress"]["rings"][0]["label"], "mine")
        self.assertEqual(self.card("Other")["rings"][0]["label"], "theirs")

    def test_every_refusal_names_its_cause_and_writes_nothing(self):
        nan, inf = float("nan"), float("inf")
        before = len(self.store.events)
        for args, word in (
                (sets(), "1 to 10"), (sets(*[ring()] * 11), "1 to 10"), ({"op": "set", "title": "t"}, "1 to 10"),
                ({"op": "set", "rings": [ring()]}, "title is required"), (sets(ring(), title="a\nb"), "one line"),
                (sets(ring(), title="x" * 121), "at most 120"),
                (sets(ring(), bogus=1), "does not take ['bogus']"), (sets("a"), "must be an object"),
                (sets({**ring(), "color": "red"}), "does not take ['color']"),
                (sets(ring(label="")), "label is required"), (sets(ring(label="x" * 41)), "at most 40"),
                (sets(ring(current="3")), "finite number"), (sets(ring(current=True)), "finite number"),
                (sets(ring(current=None)), "finite number"), (sets(ring(current=nan)), "finite number"),
                (sets(ring(goal=inf)), "finite number"), (sets(ring(goal=True)), "finite number"),
                (sets(ring(current=-1)), "0 or more"), (sets(ring(goal=0)), "more than 0"), (sets(ring(goal=-5)), "more than 0"),
                ({"op": "nope"}, "op must be"), ({"op": "clear", "title": "t"}, "no other arguments")):
            with self.subTest(word=word, args=str(args)[:60]):
                self.assertIn(word, self.tool(args))
        self.assertEqual(len(self.store.events), before)
        self.assertIsNone(self.card())

    def test_the_route_is_private_and_read_only_and_refuses_an_unknown_key_by_name(self):
        self.tool(sets(ring()))
        self.assertEqual(self.get("/api/progress?arc=" + ARC, token=None)[0], 403)
        status, body = self.get("/api/progress?arc=" + ARC + "&bogus=1")
        self.assertEqual(status, 400)
        self.assertIn("takes ['arc']", json.dumps(body))
        req = urllib.request.Request(self.url + "/api/progress", method="POST", data=b"{}",
                                     headers={"Content-Type": "application/json", "X-Room-Token": "tok", "Origin": self.url})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=15)
        self.assertIn(caught.exception.code, (404, 405))


if __name__ == "__main__":
    unittest.main()
