"""The Code Map's board store, through the contract's own dispatch, against a temporary database. Never state\\room.db."""
import base64
import hashlib
import json
import pathlib
import sqlite3
import tempfile
import unittest
import unittest.mock

from room import codeboard_model as model
from room import codeboard_store, config, db
from room.store import Store

FIXTURES = pathlib.Path(__file__).resolve().parents[2] / "codeboard" / "tests" / "fixtures" / "calls_v1.json"
ARC = "HARNESS_demo"
OWNER = model.Ctx(ARC, {"kind": "human", "id": "jake"})
ENGI = model.Ctx(ARC, {"kind": "chair", "id": "engi1"})
PIN = {"repo": "demo", "commit": "b" * 40}
PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


def text(ident, body="Hello"):
    return {"id": ident, "kind": "markdown", "text": body}


def board(ident="board-a", blocks=None, repo="demo", title="Notes"):
    return {"schema": 1, "id": ident, "project": {"arc": ARC, "repo": repo}, "title": title, "target": {"kind": "plan"},
            "pins": {}, "blocks": [text("m1")] if blocks is None else blocks, "lenses": []}


def peek(ident="peek", start=10):
    return {"id": ident, "kind": "code_peek",
            "ref": {"path": "src/loader.py", "side": "head", "startLine": start, "endLine": start + 1, "pin": PIN}}


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        patch = unittest.mock.patch.object(config, "ATTACHMENTS", self.dir / "attachments")
        patch.start()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(patch.stop)
        self.now = 1_000_000.0
        self.quoted = []
        self.requests = 0
        self.open()
        self.addCleanup(lambda: self.log.close())

    def open(self):
        self.log = db.Log(self.dir / "state" / "room.db")
        self.stream = Store()
        self.boards = codeboard_store.Boards(self.log, self.stream, self.quote, clock=lambda: self.now)

    def quote(self, ctx, sources):
        self.quoted.append([(s["owner"], s["repinned"]) for s in sources])
        return [{"owner": s["owner"], "ref": s["ref"], "pin": s["pin"], "first": "def load(path):", "last": "    pass"}
                for s in sources]

    def call(self, call, args, ctx=ENGI):
        """One call as a route makes it; a result must be the contract's own shape."""
        out = model.dispatch(self.boards.handlers(), ctx, call, args)
        shape = "ErrorBody" if "error" in out else model.CALLS[call]["result"]
        self.assertEqual(model.check(shape, out), [], out)
        return out

    def write(self, call, ctx=ENGI, **args):
        self.requests += 1
        return self.call(call, {"requestId": f"req-{self.requests}", **args}, ctx)

    def create(self, document=None, ctx=ENGI):
        return self.write("board.create", ctx, document=document or board())

    def mutate(self, expected, ops, ctx=ENGI, board_id="board-a"):
        return self.write("board.mutate", ctx, boardId=board_id, expectedVersion=expected, ops=ops)

    def get(self, board_id="board-a", ctx=ENGI, **args):
        return self.call("board.get", {"boardId": board_id, **args}, ctx)

    def rows(self, table):
        return self.log.transact(lambda tx: tx.query(f"SELECT COUNT(*) FROM {table}"))[0][0]


class Boards(StoreCase):
    def test_create_edit_and_readback_survive_a_reopen(self):
        self.create()
        edited = self.mutate(1, [{"op": "insert", "block": peek()}])
        self.assertEqual((edited["version"], edited["previousVersion"], edited["changed"]), (2, 1, ["peek"]))
        self.assertEqual([(q["owner"], q["first"]) for q in edited["quotes"]], [("peek", "def load(path):")])
        self.log.close()
        self.open()
        self.assertEqual(self.get()["record"], edited["stored"])
        self.assertEqual(self.get(version=1)["record"]["document"], board())
        history = self.call("board.history", {"boardId": "board-a"})["versions"]
        self.assertEqual([(v["version"], v["changed"]) for v in history], [(2, ["peek"]), (1, ["board-a"])])

    def test_get_returns_the_version_asked_for_else_the_current_one(self):
        first = self.create()["stored"]
        second = self.mutate(1, [{"op": "set_title", "title": "Later"}])["stored"]
        for args, record in (({"version": 1}, first), ({"version": 2}, second), ({}, second)):
            with self.subTest(args=args):
                got = self.get(**args)
                self.assertEqual((got["record"], got["latest"]), (record, 2))
        self.assertEqual(self.get(version=3)["error"], "not_found")

    def test_a_reference_is_quoted_when_it_is_new_or_its_lines_or_pin_change(self):
        inherited = peek("inherits")
        del inherited["ref"]["pin"]
        self.create(dict(board(blocks=[peek(), inherited]), pins={"head": PIN}))
        self.mutate(1, [{"op": "set_title", "title": "Renamed"}])
        self.mutate(2, [{"op": "replace", "id": "peek", "block": peek(start=30)}])
        self.mutate(3, [{"op": "retarget", "target": {"kind": "plan"},
                         "pins": {"head": dict(PIN, commit="c" * 40)}}])
        self.assertEqual(self.quoted, [[("peek", False), ("inherits", False)], [("peek", False)],
                                       [("inherits", True)]])

    def test_the_event_and_the_rows_commit_together_or_not_at_all(self):
        self.create()
        events = len(self.log.since(0))
        with unittest.mock.patch.object(self.boards, "_record", side_effect=RuntimeError("after the rows")):
            with self.assertRaises(RuntimeError):
                self.create(board("board-b"))
        self.assertEqual((len(self.log.since(0)), self.rows("codeboard_boards"), self.rows("codeboard_versions"),
                          self.rows("codeboard_requests")), (events, 1, 1, 1))

    def test_an_accepted_write_is_published_with_its_actor(self):
        receipt = self.create()
        event = self.log.since(0)[-1]
        self.assertEqual((event["id"], event["kind"]), (receipt["event"], "system"))
        self.assertTrue(self.stream.known(event["id"]))
        self.assertEqual(self.log.pending, set())

    def test_a_retried_request_gets_its_first_receipt_and_writes_nothing(self):
        self.create()
        args = {"requestId": "same", "boardId": "board-a", "expectedVersion": 1,
                "ops": [{"op": "insert", "block": peek()}]}
        first = self.call("board.mutate", args)
        events = len(self.log.since(0))
        self.assertEqual(self.call("board.mutate", args), dict(first, replayed=True))
        self.assertEqual((len(self.log.since(0)), self.rows("codeboard_versions"), len(self.quoted)), (events, 2, 1))
        other = self.call("board.mutate", dict(args, ops=[{"op": "remove", "id": "m1"}]))
        self.assertEqual(other["error"], "conflict")

    def test_a_retry_whose_first_attempt_commits_while_it_prepares_gets_the_replay(self):
        self.create()
        args = {"requestId": "same", "boardId": "board-a", "expectedVersion": 1,
                "ops": [{"op": "insert", "block": peek()}]}
        first = []

        def overtaken(ctx, sources):
            self.boards.quote = self.quote
            first.append(self.call("board.mutate", args))
            raise model.CodeboardError("unavailable", "the pin went away")
        self.boards.quote = overtaken
        self.assertEqual(self.call("board.mutate", args), dict(first[0], replayed=True))
        self.assertEqual(self.rows("codeboard_versions"), 2)

    def test_an_unpaired_surrogate_is_refused_by_name(self):
        self.create()
        out = self.mutate(1, [{"op": "set_title", "title": "bad \ud800"}])
        self.assertEqual(out["error"], "invalid")
        self.assertIn("surrogate", out["detail"])

    def test_a_write_names_its_board_and_version_on_its_event(self):
        for ident in ("board-a", "board-b"):
            self.create(board(ident))
        self.mutate(1, [{"op": "set_title", "title": "Later"}])
        self.write("board.relate", boardId="board-a", parent="board-b", dependsOn=[], expectedRelationsVersion=0)
        self.write("board.trash", boardId="board-a", expectedVersion=2)
        self.assertEqual([(e["meta"]["boardId"], e["meta"]["version"]) for e in self.log.since(0)],
                         [("board-a", 1), ("board-b", 1), ("board-a", 2), ("board-a", 2), ("board-a", 2)])

    def test_a_stale_writer_is_told_the_current_version(self):
        self.create()
        self.mutate(1, [{"op": "set_title", "title": "First"}])
        late = self.mutate(1, [{"op": "set_title", "title": "Second"}], ctx=OWNER)
        self.assertEqual((late["error"], late["currentVersion"]), ("conflict", 2))
        self.assertEqual(self.get()["record"]["document"]["title"], "First")

    def test_a_writer_who_loses_the_race_after_preparing_is_refused(self):
        self.create(board(blocks=[]))

        def overtaken(ctx, sources):
            self.mutate(1, [{"op": "set_title", "title": "Overtook"}], ctx=OWNER)
            return []
        self.boards.quote = overtaken
        late = self.mutate(1, [{"op": "insert", "block": peek()}])
        self.assertEqual((late["error"], late["currentVersion"]), ("conflict", 2))

    def test_the_contracts_head_only_board_is_stored_as_it_is(self):
        document = json.loads(FIXTURES.read_text(encoding="utf-8"))["headOnly"]["document"]
        self.create(document)
        self.assertEqual(self.get(document["id"])["record"]["document"], document)

    def test_another_arc_or_a_second_board_of_one_id_is_refused(self):
        self.create()
        self.assertEqual(self.create()["error"], "conflict")
        elsewhere = model.Ctx("HARNESS_other", ENGI.actor)
        self.assertEqual(self.create(board("board-z"), ctx=elsewhere)["error"], "forbidden")
        self.assertEqual(self.get(ctx=elsewhere)["error"], "not_found")

    def test_restore_and_trash_keep_every_version(self):
        self.create()
        self.mutate(1, [{"op": "remove", "id": "m1"}])
        restored = self.write("board.restore", boardId="board-a", expectedVersion=2, version=1)
        self.assertEqual((restored["version"], restored["stored"]["document"]["blocks"]), (3, [text("m1")]))
        trashed = self.write("board.trash", boardId="board-a", expectedVersion=3)
        self.assertEqual((trashed["version"], trashed["changed"]), (3, []))
        self.assertEqual(self.call("board.list", {})["boards"], [])
        listed = self.call("board.list", {"includeTrashed": True})["boards"]
        self.assertEqual([(b["id"], b["trashed"]) for b in listed], [("board-a", True)])
        self.assertEqual(self.mutate(3, [{"op": "set_title", "title": "No"}])["error"], "conflict")
        self.write("board.untrash", boardId="board-a", expectedVersion=3)
        self.assertFalse(self.get()["trashed"])
        self.assertEqual(self.rows("codeboard_versions"), 3)

    def test_unread_until_the_reader_opens_the_current_version(self):
        self.create()
        unread = lambda ctx: self.call("board.list", {}, ctx)["boards"][0]["unread"]
        self.assertEqual((unread(ENGI), unread(OWNER)), (False, True))
        events = len(self.log.since(0))
        self.get(ctx=OWNER)
        self.get(ctx=OWNER)
        self.assertEqual((len(self.log.since(0)), self.rows("codeboard_seen")), (events, 1))     # a read says nothing
        self.assertFalse(unread(OWNER))
        self.mutate(1, [{"op": "set_title", "title": "Later"}])
        self.assertTrue(unread(OWNER))


class Relations(StoreCase):
    def setUp(self):
        super().setUp()
        for ident in ("plan", "child", "base"):
            self.create(board(ident, title=ident))

    def relate(self, board_id, parent=None, depends=(), expected=None):
        if expected is None:
            expected = self.get(board_id)["relations"]["version"]
        return self.write("board.relate", boardId=board_id, parent=parent, dependsOn=list(depends),
                          expectedRelationsVersion=expected)

    def test_parent_and_dependencies_are_catalog_state_with_their_own_version(self):
        out = self.relate("child", parent="plan", depends=["base"])
        self.assertEqual(out["relations"], {"version": 1, "parent": "plan", "dependsOn": ["base"], "children": []})
        self.assertEqual(self.get("plan")["relations"]["children"], ["child"])
        self.assertEqual(self.get("child")["record"]["version"], 1)

    def test_the_contracts_two_writers_the_second_is_told_the_relations_version(self):
        case = json.loads(FIXTURES.read_text(encoding="utf-8"))["twoWriters"]
        for ident in ("board-min", "board-base", "board-plan"):
            self.create(board(ident))
        # As OWNER: the fixture brings its own request ids, and the creates above spent engi1's.
        self.assertEqual(self.call("board.relate", case["first"], OWNER)["relations"], case["firstRelations"])
        self.assertEqual(self.call("board.relate", case["second"], OWNER), case["secondError"])
        self.assertEqual(self.get("board-min")["relations"], case["firstRelations"])

    def test_one_level_no_cycles_one_project(self):
        self.relate("child", parent="plan", depends=["base"])
        self.create(board("foreign", repo="other"))
        for word, out in (("one level", self.relate("base", parent="child")),
                          ("one level", self.relate("plan", parent="base")),
                          ("cycle", self.relate("base", depends=["child"])),
                          ("itself", self.relate("base", depends=["base"])),
                          ("twice", self.relate("plan", depends=["base", "base"])),
                          ("another project", self.relate("base", depends=["foreign"]))):
            with self.subTest(word=word):
                self.assertEqual(out["error"], "invalid")
                self.assertIn(word, out["detail"])
        self.assertEqual(self.relate("base", depends=["nowhere"])["error"], "not_found")

    def test_a_refusal_names_boards_by_title(self):
        for ident, title, repo in (("ea886b24", "Walk plan", "demo"), ("5c1d9f02", "Walk map", "demo"),
                                   ("77b0aa31", "Other work", "other")):
            self.create(board(ident, repo=repo, title=title))
        self.relate("5c1d9f02", parent="ea886b24", depends=["ea886b24"])
        for words, out in (
                ("'Walk plan' would depend on itself through a cycle", self.relate("ea886b24", depends=["5c1d9f02"])),
                ("'Walk map' already has a parent: plans nest one level", self.relate("base", parent="5c1d9f02")),
                ("'Walk plan' has children: plans nest one level", self.relate("ea886b24", parent="plan")),
                ("board 'Other work' belongs to another project", self.relate("ea886b24", depends=["77b0aa31"]))):
            with self.subTest(words=words):
                self.assertEqual(out.get("detail"), words, out)


class TraceQuotes(StoreCase):
    def said(self, arc=ARC):
        return self.log.append(frm="jake", to=["engi1"], kind="say", body="ship it when the walk is green", arc=arc)["id"]

    @staticmethod
    def trace(event, frm="jake", quote="ship it", ident="said"):
        return {"id": ident, "kind": "trace_quote", "event": event, "from": frm, "quote": quote}

    @staticmethod
    def inside(block):
        return {"id": "part", "kind": "section", "title": "Inside", "children": [block]}

    def test_a_quote_the_log_bears_out_is_saved_by_a_create_and_by_an_edit(self):
        event = self.said()
        self.assertEqual(self.create(board(blocks=[self.trace(event)]))["version"], 1)
        again = self.inside(self.trace(event, quote="walk is green", ident="again"))
        self.assertEqual(self.mutate(1, [{"op": "insert", "block": again}])["version"], 2)

    def test_a_quote_the_log_does_not_bear_out_is_refused_by_name(self):
        event, elsewhere = self.said(), self.said(arc="HARNESS_other")
        self.create()
        held = (self.rows("codeboard_boards"), self.rows("codeboard_versions"))
        huge = "room:99999999999999999999"
        padded = "room:00" + event.removeprefix("room:")           # the log never wrote it, though it counts to a row
        endless = "room:" + "9" * 5000                              # more digits than int() reads
        cases = ((self.trace(padded), f"there is no event {padded} in {ARC}"),
                 (self.trace(endless), f"there is no event {endless} in {ARC}"),
                 (self.trace("room:999999"), f"there is no event room:999999 in {ARC}"),
                 (self.trace(huge), f"there is no event {huge} in {ARC}"),
                 (self.trace(elsewhere), f"there is no event {elsewhere} in {ARC}"),
                 (self.trace(event, frm="orch"), f"{event} is from 'jake', not 'orch'"),
                 (self.trace(event, quote="ship it now"), f"the quote is not in the body of {event}"))
        for number, (block, words) in enumerate(cases):
            for out in (self.create(board(f"b{number}", [block])),
                        self.mutate(1, [{"op": "insert", "block": self.inside(block)}])):
                with self.subTest(words=words):
                    self.assertEqual(out.get("error"), "invalid", out)
                    self.assertEqual(out["detail"], f"block 'said': {words}")
        self.assertEqual((self.rows("codeboard_boards"), self.rows("codeboard_versions")), held)

    def test_only_a_claim_the_edit_introduces_is_checked(self):
        self.create(board(blocks=[self.trace(self.said()), text("m1")]))
        with unittest.mock.patch.object(self.log, "get", return_value=None):      # the log would no longer bear it out
            self.assertEqual(self.mutate(1, [{"op": "set_title", "title": "Later"}])["version"], 2)
            self.assertEqual(self.write("board.restore", boardId="board-a", expectedVersion=2, version=1)["version"], 3)
        changed = self.mutate(3, [{"op": "update", "id": "said", "set": {"quote": "never said"}}])
        self.assertEqual(changed.get("error"), "invalid", changed)


class Leases(StoreCase):
    def setUp(self):
        super().setUp()
        self.create(board(blocks=[text("m1"), text("m2")]))
        self.lease = self.call("lease.acquire", {"boardId": "board-a", "blockId": "m1"}, OWNER)["lease"]

    def test_the_block_a_person_holds_is_not_overwritten(self):
        for ops in ([{"op": "update", "id": "m1", "set": {"text": "mine"}}], [{"op": "remove", "id": "m1"}]):
            out = self.mutate(1, ops)
            self.assertEqual((out["error"], out["holder"]), ("leased", OWNER.actor))
        self.assertEqual(self.write("board.trash", boardId="board-a", expectedVersion=1)["error"], "leased")
        self.assertEqual(self.mutate(1, [{"op": "update", "id": "m2", "set": {"text": "free"}}])["version"], 2)
        self.assertEqual(self.mutate(2, [{"op": "update", "id": "m1", "set": {"text": "Owner's"}}], ctx=OWNER)["version"],
                         3)
        self.assertEqual(self.get()["leases"], [self.lease])

    def test_only_a_person_holds_and_only_the_holder_releases(self):
        args = {"boardId": "board-a", "blockId": "m2"}
        self.assertEqual(self.call("lease.acquire", args)["error"], "forbidden")
        held = {"boardId": "board-a", "blockId": "m1"}
        self.assertEqual(self.call("lease.release", held), {"released": False})
        self.assertEqual(self.call("lease.release", held, OWNER), {"released": True})
        self.assertEqual(self.mutate(1, [{"op": "remove", "id": "m1"}])["version"], 2)

    def test_a_lease_runs_out(self):
        self.now += codeboard_store.LEASE_SECONDS + 1
        self.assertEqual(self.get()["leases"], [])
        self.assertEqual(self.mutate(1, [{"op": "remove", "id": "m1"}])["version"], 2)


class ViewedAndAssets(StoreCase):
    def test_viewed_marks_hold_across_versions_of_one_comparison_and_no_other(self):
        self.create()
        old = {"base": {"repo": "demo", "commit": "a" * 40}, "head": PIN}
        new = {"base": old["base"], "head": {"repo": "demo", "commit": "c" * 40}}
        marks = [{"path": "src/loader.py"}]
        self.write("viewed.set", boardId="board-a", version=1, comparison=old, marks=marks, viewed=True)
        self.mutate(1, [{"op": "put_lens", "lens": {"id": "lens", "title": "Load", "paths": [], "ranges": []}}])

        def seen(comparison, version=2):
            return self.call("viewed.get", {"boardId": "board-a", "version": version, "comparison": comparison})["marks"]
        self.assertEqual((seen(old), seen(new)), (marks, []))           # a retarget's new pins start unread
        again = self.write("viewed.set", boardId="board-a", version=2, comparison=old, marks=marks, viewed=True)
        self.assertEqual((again["marks"], seen(old)), (marks, marks))   # marked at both versions, listed once
        self.write("viewed.set", boardId="board-a", version=2, comparison=old, marks=marks, viewed=False)
        self.assertEqual((seen(old, 1), seen(old, 2)), ([], []))

    def test_a_services_read_of_a_version_marks_nothing_seen(self):
        self.create(ctx=OWNER)
        self.assertEqual(self.boards.record(ENGI, "board-a")["version"], 1)
        self.assertTrue(self.call("board.list", {})["boards"][0]["unread"])

    def test_viewed_marks_belong_to_one_reader_and_comparison(self):
        self.create()
        at = {"boardId": "board-a", "version": 1,
              "comparison": {"base": {"repo": "demo", "commit": "a" * 40}, "head": PIN}}
        marks = [{"path": "src/loader.py", "hunk": "h1"}, {"path": "src/store.py"}]
        self.assertEqual(self.write("viewed.set", marks=marks, viewed=True, **at)["marks"], marks)
        self.assertEqual(self.call("viewed.get", at)["marks"], marks)
        self.assertEqual(self.call("viewed.get", at, OWNER)["marks"], [])
        self.assertEqual(self.write("viewed.set", marks=marks[:1], viewed=False, **at)["marks"], marks[1:])
        self.assertEqual(self.call("viewed.get", dict(at, version=9))["error"], "not_found")

    def test_an_asset_is_stored_once_per_request_and_an_image_block_needs_it(self):
        missing = self.create(board(blocks=[{"id": "pic", "kind": "image", "assetId": "nope", "alt": "dot"}]))
        self.assertEqual(missing["error"], "invalid")
        args = {"requestId": "put", "name": "dot.png", "mediaType": "image/png",
                "base64": base64.b64encode(PNG).decode("ascii")}
        put = self.call("asset.put", args)
        self.assertEqual(self.call("asset.put", args), dict(put, replayed=True))
        self.assertEqual(len(list((self.dir / "attachments" / "codeboard").iterdir())), 1)
        ident = put["asset"]["id"]
        self.assertEqual(self.call("asset.get", {"assetId": ident}), {"asset": put["asset"], "base64": args["base64"]})
        used = self.create(board(blocks=[{"id": "pic", "kind": "image", "assetId": ident, "alt": "dot"}]))
        self.assertEqual(used["version"], 1)
        self.assertEqual(self.call("asset.put", dict(args, requestId="bad", base64="@@@"))["error"], "invalid")

    def test_an_asset_only_an_old_version_names_still_reads_after_a_reopen(self):
        args = {"requestId": "put", "name": "dot.png", "mediaType": "image/png",
                "base64": base64.b64encode(PNG).decode("ascii")}
        asset = self.call("asset.put", args)["asset"]
        pic = {"id": "pic", "kind": "image", "assetId": asset["id"], "alt": "dot"}
        self.create(board(blocks=[text("m1"), pic]))
        self.mutate(1, [{"op": "remove", "id": "pic"}])
        self.log.close()
        self.open()
        named = [[b.get("assetId") for b in self.get(version=v)["record"]["document"]["blocks"]] for v in (1, 2)]
        self.assertEqual(named, [[None, asset["id"]], [None]])
        self.assertEqual(self.call("asset.get", {"assetId": asset["id"]}), {"asset": asset, "base64": args["base64"]})

    def test_a_captured_snapshot_reads_back_after_a_reopen(self):
        self.log.transact(lambda tx: self.boards.save_snapshot(tx, ENGI, "snap1", "demo", {"files": []}, [b"bytes"]))
        self.log.close()
        self.open()
        self.assertEqual(self.boards.snapshot(ENGI, "snap1"), {"repo": "demo", "manifest": {"files": []}})
        with self.assertRaises(model.CodeboardError):
            self.boards.blob("0" * 64)
        self.assertEqual(self.boards.blob(hashlib.sha256(b"bytes").hexdigest()), b"bytes")


class SharesAndImports(StoreCase):
    def publish(self):
        def work(tx, event):
            saved = self.boards.save_share(tx, ENGI, {"id": "share1", "boardId": "board-a", "version": 1,
                                                      "at": "2026-12-04T00:00:00Z", "revoked": False},
                                           "a" * 64, b"frozen")
            return {"requestId": "pub", "event": event["id"], "replayed": False,
                    "share": dict(saved, url="/share/the-handle")}
        return self.boards.write(ENGI, "share.publish", {"requestId": "pub", "boardId": "board-a", "version": 1},
                                 lambda: work, about=("board-a", 1))

    def test_a_share_keeps_no_url_and_its_replay_carries_none(self):
        self.create()
        first = self.publish()
        self.assertEqual(model.check(model.CALLS["share.publish"]["result"], first), [])
        share = {k: v for k, v in first["share"].items() if k != "url"}
        self.assertEqual(self.publish(), dict(first, replayed=True, share=share))
        kept = self.log.transact(lambda tx: tx.query("SELECT result_json FROM codeboard_requests"))
        self.assertNotIn("the-handle", "".join(row[0] for row in kept))
        self.assertEqual(self.boards.shares(ENGI, "board-a"), [share])

    def test_a_share_is_frozen_and_revoking_is_for_its_own_arc(self):
        self.create()
        self.publish()
        elsewhere = model.Ctx("HARNESS_other", ENGI.actor)
        with self.assertRaises(model.CodeboardError):
            self.log.transact(lambda tx: self.boards.revoke_share(tx, elsewhere, "share1"))
        self.assertEqual(self.boards.share_by_handle("a" * 64, True), (b"frozen", False))
        self.assertEqual(self.boards.share_by_handle("a" * 64, False), (None, False))
        self.assertTrue(self.log.transact(lambda tx: self.boards.revoke_share(tx, ENGI, "share1"))["revoked"])
        self.assertEqual(self.boards.share_by_handle("a" * 64, True), (None, True))
        for statement in ("UPDATE codeboard_shares SET payload = x''", "DELETE FROM codeboard_shares"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                self.log.transact(lambda tx: tx.run(statement))
        with self.assertRaises(model.CodeboardError):
            self.boards.share_by_handle("b" * 64, True)

    def test_an_import_files_its_assets_quotes_nothing_and_replays_its_nested_receipt(self):
        document = board("imported", blocks=[peek(), {"id": "pic", "kind": "image", "assetId": "gone", "alt": "dot"}])
        asset = {"id": "gone", "sha256": "0" * 64, "size": 3, "mediaType": "image/png", "name": "dot.png"}

        def work(tx, event):
            stored = self.boards.create_imported(tx, ENGI, event, document, [asset])
            receipt = {"requestId": "imp", "event": event["id"], "replayed": False, "boardId": "imported",
                       "version": 1, "previousVersion": 0, "changed": ["imported"], "quotes": [], "stored": stored}
            return {"receipt": receipt, "missing": ["dot.png"]}

        def run():
            return self.boards.write(ENGI, "transfer.import", {"requestId": "imp", "base64": "x"}, lambda: work,
                                     about=("imported", 1))
        first = run()
        self.assertEqual(model.check(model.CALLS["transfer.import"]["result"], first), [])
        self.assertEqual(run(), dict(first, receipt=dict(first["receipt"], replayed=True)))
        self.assertEqual((self.quoted, self.rows("codeboard_versions")), ([], 1))
        self.assertEqual(self.call("asset.get", {"assetId": "gone"})["error"], "unavailable")
        self.assertEqual(first["receipt"]["stored"]["document"]["origin"], "imported")     # the package did not say so

    def bring(self, document):
        def work(tx, event):
            stored = self.boards.create_imported(tx, ENGI, event, document, [])
            return {"receipt": {"requestId": "imp", "event": event["id"], "replayed": False, "boardId": document["id"],
                                "version": 1, "previousVersion": 0, "changed": [document["id"]], "quotes": [],
                                "stored": stored}, "missing": []}
        return self.boards.write(ENGI, "transfer.import", {"requestId": "imp", "base64": "x"}, lambda: work,
                                 about=(document["id"], 1))

    def test_no_op_edits_the_document_root_so_an_import_stays_marked(self):
        self.bring(board("imported"))
        refused = self.mutate(1, [{"op": "update", "id": "imported", "set": {"title": "Mine"}, "unset": ["origin"]}],
                              board_id="imported")
        self.assertIn("error", refused)
        edited = self.mutate(1, [{"op": "set_title", "title": "Mine"}], board_id="imported")
        self.assertEqual(edited["stored"]["document"]["origin"], "imported")

    def test_restore_keeps_the_mark_and_a_board_made_here_has_none(self):
        self.assertNotIn("origin", self.create()["stored"]["document"])
        self.bring(board("imported"))
        self.mutate(1, [{"op": "insert", "block": peek()}], board_id="imported")
        restored = self.write("board.restore", boardId="imported", expectedVersion=2, version=1)
        self.assertEqual(restored["stored"]["document"]["origin"], "imported")


if __name__ == "__main__":
    unittest.main()
