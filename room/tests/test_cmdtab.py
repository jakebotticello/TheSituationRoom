"""Commands (P23-80): the `cmds` tool, the fold and GET /api/cmds over a real log and store. A command's text comes back
exactly as posted; only the arc's OC posts or clears; the 11th active batch is refused by name, never aged out; every refusal
names its cause and writes nothing; a post is a record, not mail.
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from room import cmdtab, db, mcp, roomconfig, server
from room.server import make_server
from room.store import Store

ARC = "T_arc"
CONFIG = "".join(f'[chairs.{chair}]\nvendor = "claude"\nroles = ["{role}"]\narc = "{arc}"\n'
                 for chair, role, arc in (("c1", "ENG", ARC), ("o1", "OC", ARC), ("x1", "ENG", "Other"), ("o2", "OC", "Other")))
NASTY = ["Get-ChildItem $env:TEMP | % { $_.Name }", "echo `tick` \"quoted\" 'single' %PATH% 100%s", "  lead and trail  ",
         "tab\there\r\nsecond line\nthird", "https://example.com/a?b=1&c=*bold*", "<script>alert(1)</script> &amp;", "naïve — 日本語 😀"]


def post(*texts, **over):
    return {"op": "post", "title": "Do it", "items": [{"text": t} for t in texts], **over}


class Cmds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        was = roomconfig.freeze(roomconfig.parse(CONFIG))
        self.addCleanup(roomconfig.freeze, was)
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
                                          "params": {"name": "cmds", "arguments": args}})["result"]
        return r["structuredContent"] if not r["isError"] else r["content"][0]["text"]

    def get(self, path):
        req = urllib.request.Request(self.url + path, headers={"X-Room-Token": "tok"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def batches(self, arc=ARC):
        return cmdtab.rows(cmdtab.events_of(self.store), arc)

    def test_text_comes_back_exactly_as_posted_through_tool_and_route(self):
        out = self.tool(post(*NASTY))
        self.assertEqual((out["arc"], out["action"], out["count"]), (ARC, "post", len(NASTY)))
        want = [{"text": t, "label": ""} for t in NASTY]
        self.assertEqual(self.batches()[0]["items"], want)
        status, body = self.get("/api/cmds?arc=" + ARC)
        self.assertEqual(status, 200)
        self.assertEqual(body["batches"][0]["items"], want)

    def test_a_post_is_a_record_not_mail_and_the_arc_is_the_chairs(self):
        out = self.tool(post("a"))
        ev = self.store.events[out["event"]]
        self.assertEqual((ev["kind"], ev["meta"]["event"], ev["meta"]["chair"]), ("system", "cmds", "o1"))
        self.assertEqual(self.store.bucket(("mail",)), ())
        self.assertIn("does not take", self.tool(post("a", arc="Other")))
        self.assertEqual(self.batches("Other"), [])

    def test_only_the_arcs_oc_posts_or_clears_but_any_chair_reads(self):
        before = len(self.store.events)
        self.assertIn("only the arc's OC", self.tool(post("a"), chair="c1"))
        self.assertEqual(len(self.store.events), before)
        ident = self.tool(post("a"))["id"]
        self.tool(post("elsewhere"), chair="o2")                              # another arc's OC posts to its own arc only
        self.assertEqual([b["id"] for b in self.batches()], [ident])
        self.assertEqual(len(self.batches("Other")), 1)
        self.assertIn("only the arc's OC", self.tool({"op": "clear", "id": ident}, chair="c1"))
        self.assertEqual([b["id"] for b in self.tool({"op": "show"}, chair="c1")["batches"]], [ident])
        self.assertEqual({b["arc"] for b in self.tool({"op": "show"}, chair="x1")["batches"]}, {"Other"})    # never this arc's

    def test_a_replace_keeps_the_id_and_clear_drops_it(self):
        ident = self.tool(post("old"))["id"]
        self.assertEqual(self.tool(post("new", id=ident))["id"], ident)
        (only,) = self.batches()
        self.assertEqual(only["items"][0]["text"], "new")
        self.assertEqual(self.tool({"op": "clear", "id": ident})["action"], "clear")
        self.assertEqual(self.batches(), [])
        self.assertIn("not an active batch", self.tool({"op": "clear", "id": ident}))
        self.assertIn("clear needs an id", self.tool({"op": "clear"}))

    def test_the_eleventh_active_batch_is_refused_by_name_and_nothing_ages_out(self):
        ids = [self.tool(post(f"c{n}"))["id"] for n in range(cmdtab.MAX_BATCHES)]
        before = len(self.store.events)
        why = self.tool(post("one too many"))
        self.assertIn("clear one first", why)
        self.assertIn(ids[0], why)
        self.assertEqual(len(self.store.events), before)
        self.assertEqual(len(self.batches()), cmdtab.MAX_BATCHES)
        self.assertEqual(self.tool(post("replaced", id=ids[3]))["id"], ids[3])     # a replace is not a new batch
        self.tool({"op": "clear", "id": ids[0]})
        self.assertEqual(len(self.tool(post("fits now"))["id"]), 9)

    def test_every_refusal_names_its_cause_and_writes_nothing(self):
        before = len(self.store.events)
        for args, word in (
                (post(), "1 to 20"), (post(*["x"] * 21), "1 to 20"),
                ({"op": "post", "items": [{"text": "a"}]}, "title is required"),
                (post("a", title="two\nlines"), "one line"),
                (post("   "), "non-blank"), (post(""), "non-blank"),
                ({"op": "post", "title": "t", "items": [{"text": 5}]}, "non-blank"),
                ({"op": "post", "title": "t", "items": [{"text": "a", "key": "k"}]}, "does not take ['key']"),
                ({"op": "post", "title": "t", "items": ["a"]}, "must be an object"),
                (post("bad\x00nul"), "control character"), (post("esc\x1b[0m"), "control character"),
                (post("é" * 2001), "over 4000 bytes"), (post("\ud800"), "not valid Unicode"),
                (post(*["y" * 3000] * 11), "capped at 30000"),
                ({"op": "post", "title": "t", "items": [{"text": "a"}], "bogus": 1}, "does not take"),
                ({"op": "show", "id": "nope"}, "not an active batch"), ({"op": "nope"}, "op must be")):
            with self.subTest(word=word):
                self.assertIn(word, self.tool(args))
        self.assertEqual(len(self.store.events), before)

    def test_text_at_the_byte_cap_passes(self):
        self.tool(post("é" * 2000))
        self.assertEqual(len(self.batches()[0]["items"][0]["text"].encode()), 4000)

    def test_the_route_is_read_only_and_refuses_an_unknown_key_by_name(self):
        status, body = self.get("/api/cmds?arc=" + ARC + "&bogus=1")
        self.assertEqual(status, 400)
        self.assertIn("takes ['arc']", json.dumps(body))
        req = urllib.request.Request(self.url + "/api/cmds", method="POST", data=b"{}",
                                     headers={"Content-Type": "application/json", "X-Room-Token": "tok", "Origin": self.url})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=15)
        self.assertIn(caught.exception.code, (404, 405))

    def clear(self, body, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok", **({"Origin": self.url} if origin else {})}
        req = urllib.request.Request(self.url + "/api/cmds/clear", method="POST", headers=headers, data=json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_owners_clear_drops_one_batch_and_echoes_what_it_cleared(self):
        a, b = self.tool(post("a"))["id"], self.tool(post("b"))["id"]
        status, out = self.clear({"arc": ARC, "id": a})
        self.assertEqual((status, out["id"], out["arc"], out["action"]), (200, a, ARC, "clear"))
        ev = self.store.events[out["event"]]
        self.assertEqual((ev["kind"], ev["from"], ev["meta"]["event"], ev["meta"]["op"], ev["meta"]["by"]),
                         ("system", "room", "cmds", "clear", "jake"))
        self.assertEqual(self.store.bucket(("mail",)), ())
        self.assertEqual([x["id"] for x in self.batches()], [b])                 # the other batch is untouched
        self.assertIn("not an active batch", self.tool({"op": "clear", "id": a}))    # the OC's clear sees it already gone

    def test_the_owners_clear_refusals_name_the_cause_and_write_nothing(self):
        ident = self.tool(post("a"))["id"]
        self.tool(post("elsewhere"), chair="o2")
        before = len(self.store.events)
        for body, code, why in (({"arc": ARC, "id": ident, "extra": 1}, 400, "does not handle ['extra']"),
                                ({"arc": ARC}, 400, "id must be a non-empty string"),
                                ({"id": ident}, 400, "arc must be a non-empty string"),
                                ({"arc": ARC, "id": 3}, 400, "id must be a non-empty string"),
                                ({"arc": ARC, "id": "Cnope"}, 404, "not an active batch"),
                                ({"arc": "Other", "id": ident}, 404, "not an active batch in Other")):
            with self.subTest(why=why):
                status, out = self.clear(body)
                self.assertEqual(status, code)
                self.assertIn(why, out["detail"])
        status, _ = self.clear({"arc": ARC, "id": ident}, origin=False)
        self.assertEqual(status, 403)                                          # strict: an absent Origin is refused
        self.assertTrue(server.Handler.POST_ROUTES["/api/cmds/clear"][1])
        self.assertEqual(len(self.store.events), before)
        self.assertEqual(self.clear({"arc": ARC, "id": ident})[0], 200)
        self.assertEqual(self.clear({"arc": ARC, "id": ident})[0], 404)          # a second clear finds nothing

    def test_newest_post_first_and_the_log_replays_after_a_restart(self):
        a, b = self.tool(post("a"))["id"], self.tool(post("b"))["id"]
        self.assertEqual([x["id"] for x in self.batches()], [b, a])
        self.tool({"op": "clear", "id": a})
        replay = cmdtab.rows([e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == cmdtab.EVENT], ARC)
        self.assertEqual([x["id"] for x in replay], [b])


if __name__ == "__main__":
    unittest.main()
