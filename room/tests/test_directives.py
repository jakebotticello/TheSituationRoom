"""P22-3/4 (oc#215): the Standing Orders and Current Goals boards. The `directive` tool (list for any chair, writes OC only), GET and POST /api/directives
(the owner), the fold, the whole-render size bound and the OC boot slice, over a real log and store.
A write is checked whole before anything is filed; a refusal names its cause and writes nothing; the owner's write tells the arc's
OC once and OC's own wakes nobody.

    python -m unittest room.tests.test_directives
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import arcid, config, db, directives, ledger, mcp, roomconfig
from room.server import make_server
from room.store import Store

ARC = "T_arc"
CONFIG = "".join(f'[chairs.{chair}]\nvendor = "claude"\nroles = ["{role}"]\narc = "{arc}"\n'
                 for chair, role, arc in (("c1", "ENG", ARC), ("o1", "OC", ARC), ("x1", "OC", "Other")))


class Directives(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        was = roomconfig.freeze(roomconfig.parse(CONFIG))
        self.addCleanup(roomconfig.freeze, was)
        self.addCleanup(setattr, arcid, "PATH", arcid.PATH)
        arcid.PATH = root / "arc_identity.json"
        arcid.create(ARC, "T project")
        self.store, self.log = Store(), db.Log(root / "room.db")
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
                                          "params": {"name": "directive", "arguments": args}})["result"]
        return r["structuredContent"] if not r["isError"] else r["content"][0]["text"]

    def http(self, path, body=None, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok", **({"Origin": self.url} if origin else {})}
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET", headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def events(self):
        return directives.events_of(self.store)

    def keys(self, board, arc=ARC):
        return list(directives.fold(self.events(), arc)[board])

    # ---- OC's write path -----------------------------------------------------------------------------------------
    def test_oc_adds_edits_and_closes_entries_and_the_echo_is_the_entry_as_it_stands(self):
        out = self.tool({"op": "add", "board": "orders", "key": "o-ripout", "text": "Nothing existing is sacred."})
        self.assertEqual((out["board"], out["key"], out["entry"]["text"], out["entry"]["by"]), ("orders", "o-ripout", "Nothing existing is sacred.", "o1"))
        goal = self.tool({"op": "add", "board": "goals", "text": "Finish P21", "owner": "engi5"})
        self.assertTrue(goal["key"].startswith("g"))
        self.assertEqual(goal["entry"]["owner"], "engi5")
        edited = self.tool({"op": "edit", "board": "goals", "key": goal["key"], "text": "Finish P21 and P22-3/4"})
        self.assertEqual((edited["entry"]["text"], edited["entry"]["owner"]), ("Finish P21 and P22-3/4", "engi5"))
        self.tool({"op": "done", "board": "goals", "key": goal["key"]})
        self.tool({"op": "remove", "board": "orders", "key": "o-ripout"})
        self.assertEqual((self.keys("orders"), self.keys("goals")), ([], []))
        self.assertEqual(len([e for e in self.events() if e["to"] != ["room"]]), 0, "OC's own writes wake nobody")

    def test_oc_list_shows_both_boards_with_the_size_against_the_bound(self):
        self.tool({"op": "add", "board": "orders", "key": "a", "text": "Order A"})
        view = self.tool({"op": "list"})
        self.assertEqual([e["key"] for e in view["orders"]], ["a"])
        self.assertEqual((view["goals"], view["bound"]), ([], config.DIRECTIVE_BYTES))
        self.assertGreater(view["bytes"], 0)

    def test_any_chair_lists_its_own_arc_and_only_the_arcs_oc_writes(self):
        self.assertEqual(self.tool({"op": "add", "board": "orders", "key": "mine", "text": "x"}, "x1")["entry"]["by"], "x1")
        self.assertEqual(self.tool({"op": "list"}, "c1")["orders"], [], "an ENG reads its own arc's boards, not another's")
        self.tool({"op": "add", "board": "orders", "key": "a", "text": "Order A"})
        self.assertEqual([e["key"] for e in self.tool({"op": "list"}, "c1")["orders"]], ["a"])
        for op in ("add", "edit", "remove", "done"):
            with self.subTest(op=op):
                self.assertIn("only the arc's OC", self.tool({"op": op, "board": "goals", "key": "a", "text": "x"}, "c1"))
        self.assertEqual((self.keys("orders"), self.keys("goals")), (["a"], []))
        self.assertEqual(self.keys("orders", "Other"), ["mine"], "an OC writes its own arc only")

    def test_refusals_name_the_cause_and_write_nothing(self):
        self.tool({"op": "add", "board": "orders", "key": "a", "text": "A"})
        before = len(self.events())
        for args, word in (({"op": "add", "board": "orders", "key": "a", "text": "again"}, "already on"),
                           ({"op": "add", "board": "nope", "text": "x"}, "board must be"),
                           ({"op": "add", "board": "orders"}, "add needs text"),
                           ({"op": "add", "board": "orders", "text": "x" * 401}, "over 400"),
                           ({"op": "add", "board": "orders", "key": "bad key", "text": "x"}, "key must be"),
                           ({"op": "add", "board": "orders", "text": "x", "owner": "engi5"}, "only a goal has an owner"),
                           ({"op": "done", "board": "orders", "key": "a"}, "only a goal is done"),
                           ({"op": "edit", "board": "orders", "key": "zzz", "text": "x"}, "no entry 'zzz'"),
                           ({"op": "edit", "board": "orders", "key": "a"}, "edit needs text or owner"),
                           ({"op": "remove", "board": "orders", "key": "a", "text": "x"}, "takes only board, op and key"),
                           ({"op": "remove", "board": "orders"}, "remove needs a key"),
                           ({"op": "add", "board": "orders", "text": "x", "bogus": 1}, "bogus"),
                           ({"op": "list", "board": "orders"}, "list takes no other")):
            with self.subTest(args=args):
                self.assertIn(word, self.tool(args))
        self.assertEqual(len(self.events()), before)

    def test_the_whole_render_is_bounded_and_an_overflow_is_refused_with_its_size(self):
        with mock.patch.object(config, "DIRECTIVE_BYTES", 400):
            kept = 0
            while True:
                out = self.tool({"op": "add", "board": "orders", "text": "x" * 100})
                if isinstance(out, str):
                    break
                kept += 1
            self.assertIn("over the 400 bound", out)
            self.assertIn("remove or finish something first", out)
            self.assertEqual(len(self.keys("orders")), kept)
            self.assertGreaterEqual(kept, 1)
            self.assertLessEqual(self.tool({"op": "list"})["bytes"], 400)
            first = self.keys("orders")[0]
            self.assertIn("over the 400 bound", self.tool({"op": "edit", "board": "orders", "key": first, "text": "y" * 400}))
            self.tool({"op": "remove", "board": "orders", "key": first})
            self.assertNotIsInstance(self.tool({"op": "add", "board": "orders", "text": "x" * 100}), str)

    # ---- the owner's write path ---------------------------------------------------------------------------------------
    def test_the_owner_adds_an_order_from_the_cockpit_and_the_arcs_oc_is_told_once(self):
        status, out = self.http("/api/directives", {"arc": ARC, "board": "orders", "op": "add", "key": "j1", "text": "Never block on the owner."})
        self.assertEqual(status, 200, out)
        self.assertEqual((out["entry"]["text"], out["entry"]["by"]), ("Never block on the owner.", "jake"))
        told = list(self.store.bucket(("event", "directive_jake")))
        self.assertEqual(len(told), 1)
        self.assertEqual((told[0]["to"], told[0]["kind"], told[0]["id"]), (["o1"], "say", out["told"]))
        status, view = self.http(f"/api/directives?arc={ARC}")
        self.assertEqual((status, [e["key"] for e in view["orders"]]), (200, ["j1"]))

    def test_the_route_refuses_unhandled_keys_unknown_arcs_the_bound_and_a_missing_origin_by_name(self):
        good = {"arc": ARC, "board": "orders", "op": "add", "text": "A"}
        for body, word in (({**good, "bogus": 1}, "bogus"), ({**good, "arc": "Nowhere"}, "known arc"), ({**good, "op": "wipe"}, "op must be")):
            with self.subTest(body=body):
                status, out = self.http("/api/directives", body)
                self.assertEqual(status, 400)
                self.assertIn(word, json.dumps(out))
        with mock.patch.object(config, "DIRECTIVE_BYTES", 40):
            status, out = self.http("/api/directives", {**good, "text": "x" * 100})
        self.assertEqual(status, 409)
        self.assertIn("bound", json.dumps(out))
        status, out = self.http("/api/directives", good, origin=False)
        self.assertEqual(status, 403)
        self.assertEqual(list(self.events()), [])

    def test_the_owners_edit_is_what_oc_reads_next(self):
        self.tool({"op": "add", "board": "goals", "key": "g1", "text": "Old goal"})
        status, _ = self.http("/api/directives", {"arc": ARC, "board": "goals", "op": "edit", "key": "g1", "text": "The owner's goal"})
        self.assertEqual(status, 200)
        self.assertEqual(self.tool({"op": "list"})["goals"][0]["text"], "The owner's goal")

    def test_an_entry_number_is_its_add_ordinal_never_reused_and_works_as_the_key(self):
        for key in ("a", "b", "c"):
            self.tool({"op": "add", "board": "orders", "key": key, "text": f"Order {key}"})
        self.tool({"op": "remove", "board": "orders", "key": "SO1"})
        self.tool({"op": "add", "board": "orders", "key": "d", "text": "Order d"})
        nos = {e["key"]: e["no"] for e in self.tool({"op": "list"})["orders"]}
        self.assertEqual(nos, {"b": "SO2", "c": "SO3", "d": "SO4"}, "a removed number is not reused or shifted")
        edited = self.tool({"op": "edit", "board": "orders", "key": "SO3", "text": "Order c, edited"})
        self.assertEqual((edited["key"], edited["entry"]["no"], edited["entry"]["text"]), ("c", "SO3", "Order c, edited"))
        self.tool({"op": "add", "board": "goals", "key": "x", "text": "Goal x"})
        self.assertEqual(self.tool({"op": "done", "board": "goals", "key": "G1"})["key"], "x")
        self.assertEqual(self.tool({"op": "list"})["goals"], [], "a done goal is not served")
        self.assertNotIn("Goal x", directives.render(self.events(), ARC))
        self.tool({"op": "add", "board": "goals", "key": "y", "text": "Goal y"})
        self.assertEqual(self.tool({"op": "list"})["goals"][0]["no"], "G2", "goals count apart from orders")
        self.assertIn("has no entry 'SO1'", self.tool({"op": "remove", "board": "orders", "key": "SO1"}))
        self.assertIn("reserved", self.tool({"op": "add", "board": "orders", "key": "SO9", "text": "x"}))
        self.assertEqual(self.tool({"op": "add", "board": "orders", "key": "g1", "text": "x"})["key"], "g1", "a lowercase key stays free")

    def test_a_done_goal_stays_closed_for_the_cockpit_until_the_owner_removes_it(self):
        self.tool({"op": "add", "board": "goals", "key": "x", "text": "Goal x"})
        self.tool({"op": "done", "board": "goals", "key": "x"})
        self.assertEqual(self.tool({"op": "list"})["goals"], [], "a seat's list serves open goals only")
        self.assertNotIn("closed", self.tool({"op": "list"}))
        self.assertNotIn("Goal x", directives.render(self.events(), ARC))
        _, view = self.http(f"/api/directives?arc={ARC}")
        self.assertEqual([(e["no"], e["text"]) for e in view["closed"]], [("G1", "Goal x")], "the cockpit's view keeps it, numbered")
        self.assertEqual((view["goals"], view["bytes"]), ([], directives.view(self.store, ARC)["bytes"]))
        for args in ({"op": "edit", "board": "goals", "key": "G1", "text": "y"}, {"op": "done", "board": "goals", "key": "G1"}):
            with self.subTest(op=args["op"]):
                self.assertIn("has no entry", self.tool(args))
        status, out = self.http("/api/directives", {"arc": ARC, "board": "goals", "op": "remove", "key": "G1"})
        self.assertEqual((status, out["key"], out["entry"]), (200, "G1", None))
        self.assertEqual(self.http(f"/api/directives?arc={ARC}")[1]["closed"], [])
        self.assertEqual([e["body"] for e in self.store.bucket(("event", "directive_jake"))], ["The owner remove on Current Goals G1: (removed)"])
        self.assertEqual(self.tool({"op": "add", "board": "goals", "text": "Next"})["entry"]["no"], "G2", "the number is not reused")

    def test_the_owners_mail_to_oc_names_the_entry_by_its_number(self):
        self.tool({"op": "add", "board": "orders", "key": "a", "text": "Order a"})
        _, out = self.http("/api/directives", {"arc": ARC, "board": "orders", "op": "edit", "key": "SO1", "text": "Order a, by the owner"})
        self.assertEqual(out["key"], "a")
        self.http("/api/directives", {"arc": ARC, "board": "orders", "op": "remove", "key": "SO1"})
        told = [e["body"] for e in self.store.bucket(("event", "directive_jake"))]
        self.assertEqual(told, ["The owner edit on Standing Orders SO1: Order a, by the owner", "The owner remove on Standing Orders SO1: (removed)"])

    # ---- boot -----------------------------------------------------------------------------------------------------
    def test_the_oc_boot_slice_carries_both_boards_whole_and_not_a_done_goal(self):
        self.tool({"op": "add", "board": "orders", "key": "o1", "text": "Nothing existing is sacred."})
        self.http("/api/directives", {"arc": ARC, "board": "orders", "op": "add", "key": "o2", "text": "Be the Governor."})
        self.tool({"op": "add", "board": "goals", "key": "g1", "text": "Finish P21", "owner": "engi5"})
        self.tool({"op": "add", "board": "goals", "key": "g2", "text": "Shipped already"})
        self.tool({"op": "done", "board": "goals", "key": "g2"})
        text = ledger.boot_slice(self.store, ARC)
        self.assertIn("## Standing Orders (2)", text)
        self.assertIn("- SO1 · Nothing existing is sacred.", text)
        self.assertIn("- SO2 · Be the Governor.", text)
        self.assertIn("## Current Goals (1)\n- G1 · Finish P21 · owner engi5", text)
        self.assertNotIn("Shipped already", text)
        self.assertLess(text.index("## Standing Orders"), text.index("## Notes"))
        self.assertIn("## Standing Orders (0)\n(none)", ledger.boot_slice(self.store, "Other"))


if __name__ == "__main__":
    unittest.main()
