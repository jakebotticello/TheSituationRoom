"""The chair tool over the real board store and Code Map services, against a temporary database."""
import unittest

from room import codeboard_activity, codeboard_model as model
from room import codeboard_questions, codeboard_tools
from room.tests.test_codeboard_store import ENGI, OWNER, StoreCase, board, peek, text


class ToolCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.activity = codeboard_activity.Activity(self.boards, clock=lambda: self.now)
        questions = codeboard_questions.Questions(self.boards, self.quote, lambda arc: {"engi1"})
        self.handlers = {**self.boards.handlers(), **self.activity.handlers(), **questions.handlers()}

    def tool(self, call, args=None, ctx=ENGI, **more):
        arguments = {"call": call, **({} if args is None else {"args": args}), **more}
        return codeboard_tools.call(self.handlers, self.activity, ctx, arguments)


class Authoring(ToolCase):
    def test_a_chair_creates_and_edits_block_by_block_and_gets_counts_not_the_document_or_quotes(self):
        made = self.tool("board.create", {"requestId": "make", "document": board()})
        self.assertEqual((made["version"], made["counts"]), (1, {"blocks": 1, "refs": 0, "quoted": 0}))
        edited = self.tool("board.mutate", {"requestId": "edit", "boardId": "board-a", "expectedVersion": 1,
                                            "ops": [{"op": "insert", "block": peek()}]})
        self.assertEqual(sorted(edited), ["boardId", "changed", "counts", "event", "previousVersion", "replayed",
                                          "requestId", "version"])
        self.assertEqual((edited["changed"], edited["counts"]), (["peek"], {"blocks": 2, "refs": 1, "quoted": 1}))
        present = self.tool("activity.list", {"boardId": "board-a"})["activities"]
        self.assertEqual([(a["actor"]["id"], a["blockId"]) for a in present], [("engi1", "peek")])
        stored = self.tool("board.get", {"boardId": "board-a"})["record"]
        self.assertEqual((stored["actor"], stored["version"]), (ENGI.actor, 2))

    def test_the_stores_own_refusals_reach_the_chair(self):
        self.tool("board.create", {"requestId": "make", "document": board(blocks=[text("m1")])})
        model.dispatch(self.handlers, OWNER, "lease.acquire", {"boardId": "board-a", "blockId": "m1"})
        held = self.tool("board.mutate", {"requestId": "edit", "boardId": "board-a", "expectedVersion": 1,
                                          "ops": [{"op": "remove", "id": "m1"}]})
        self.assertEqual((held["error"], held["holder"]), ("leased", OWNER.actor))
        late = self.tool("board.mutate", {"requestId": "late", "boardId": "board-a", "expectedVersion": 9,
                                          "ops": [{"op": "remove", "id": "m1"}]})
        self.assertEqual((late["error"], late["currentVersion"]), ("conflict", 1))


class Refusals(ToolCase):
    def test_each_withheld_call_is_refused_by_name_though_its_service_is_there(self):
        self.tool("board.create", {"requestId": "make", "document": board()})
        events = len(self.log.since(0))
        for call in ("lease.acquire", "lease.release", "viewed.set", "viewed.get", "ask.send", "share.publish",
                     "share.revoke", "share.list", "transfer.import", "transfer.export", "board.trash",
                     "board.untrash", "asset.get"):
            with self.subTest(call=call):
                out = self.tool(call, {"requestId": "no", "boardId": "board-a"})
                self.assertEqual(out["error"], "forbidden", out)
                self.assertIn(f"'{call}'", out["detail"])
        self.assertEqual(len(self.log.since(0)), events)

    def test_only_a_chair_and_only_what_the_tool_takes(self):
        guest = model.Ctx(ENGI.arc, {"kind": "guest", "id": "visitor"})
        self.assertEqual(self.tool("board.list", {}, ctx=guest)["error"], "forbidden")
        self.assertEqual(self.tool("board.list", {}, ctx=OWNER)["error"], "forbidden")
        self.assertIn("['actor']", self.tool("board.list", {}, actor="jake")["detail"])
        self.assertEqual(self.tool("board.erase", {})["error"], "invalid")


class Help(ToolCase):
    def test_help_explains_authoring_and_gives_the_shape_asked_for(self):
        out = self.tool("help")
        self.assertIn("board.mutate", out["guide"])
        self.assertEqual(out["calls"], list(codeboard_tools.OFFERED))
        for name, shape in (("board.mutate", "BoardMutateArgs"), ("code_peek", "CodePeekBlock"),
                            ("SourceRef", "SourceRef")):
            found = self.tool("help", {"name": name})
            self.assertEqual((found["name"], found["schema"]), (shape, model.DEFS[shape]))
        self.assertEqual(self.tool("help", {"name": "nothing"})["error"], "not_found")
        self.assertEqual(self.tool("help", {"topic": "x"})["error"], "invalid")

    def test_every_offered_call_is_a_contract_call(self):
        self.assertEqual([c for c in codeboard_tools.OFFERED if c not in model.CALLS], [])
        self.assertIn("codeboard", codeboard_tools.SCHEMAS)


if __name__ == "__main__":
    unittest.main()
