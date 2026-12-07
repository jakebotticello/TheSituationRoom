"""The Code Map board contract (P52-1). codeboard/tests/contracts/contracts.test.ts holds the TypeScript reader to the
same fixtures, problem for problem."""
import copy
import importlib.util
import itertools
import json
import pathlib
import unittest

from room import codeboard_model as model

ROOT = pathlib.Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "codeboard" / "tests" / "fixtures"
CONTRACTS = ROOT / "codeboard" / "src" / "contracts"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def at(document, path):
    for step in path:
        document = document[step]
    return document


def outline(blocks):
    return [[b["id"], *outline(b["children"])] if b["kind"] == "section" else b["id"] for b in blocks]


def find(blocks, ident):
    for block in blocks:
        if block["id"] == ident:
            return block
        if block["kind"] == "section" and (found := find(block["children"], ident)):
            return found
    return None


class Board(unittest.TestCase):
    def setUp(self):
        self.board = load("board_v1.json")
        self.ops = load("ops_v1.json")

    def test_the_fixture_covers_every_family_and_round_trips(self):
        kinds = set()

        def walk(blocks):
            for block in blocks:
                kinds.add(block["kind"])
                walk(block.get("children", []))

        walk(self.board["blocks"])
        self.assertEqual(kinds, set(model.BLOCK_KINDS))
        self.assertEqual(len(model.BLOCK_KINDS), 16)
        self.assertEqual(model.check("BoardDocument", self.board, "board"), [])
        again = json.loads(json.dumps(model.read_board(self.board)))
        self.assertEqual(model.read_board(again), load("board_v1.json"))

    def test_invalid_boards_fail_by_name(self):
        for case in load("invalid_v1.json"):
            with self.subTest(case["name"]):
                board = copy.deepcopy(self.board)
                for path, value in case.get("set", []):
                    at(board, path[:-1])[path[-1]] = value
                for path in case.get("delete", []):
                    del at(board, path[:-1])[path[-1]]
                self.assertEqual(model.check("BoardDocument", board, "board"), case["problems"])

    def test_source_refs_inherit_their_pins(self):
        got = [[s["owner"], s["path"], s["pin"].get("commit") or s["pin"]["snapshot"]]
               for s in model.source_refs(self.board)]
        self.assertEqual(got, self.ops["sources"])

    def test_ops(self):
        for case in self.ops["applied"]:
            with self.subTest(case["name"]):
                ops = copy.deepcopy(case["ops"])
                after, changed = model.apply(self.board, ops)
                self.assertEqual(changed, case["changed"])
                if "outline" in case:
                    self.assertEqual(outline(after["blocks"]), case["outline"])
                for path, value in case["probes"]:
                    self.assertEqual(at(after, path), value)
                self.assertEqual((self.board, ops), (load("board_v1.json"), case["ops"]), "apply changed its input")

    def test_refused_ops_name_the_problem_and_change_nothing(self):
        for case in self.ops["refused"]:
            with self.subTest(case["name"]):
                with self.assertRaises(model.CodeboardError) as caught:
                    model.apply(self.board, case["ops"])
                self.assertEqual(caught.exception.problems, case["problems"])
                self.assertEqual(self.board, load("board_v1.json"))

    def test_a_copy_takes_fresh_ids_and_its_refs_follow(self):
        for case in self.ops["copies"]:
            with self.subTest(case["id"]):
                count = itertools.count(1)
                copied = model.copy_block(find(self.board["blocks"], case["id"]), lambda: f"k{next(count)}")
                self.assertEqual(copied, case["expect"])
                after, _ = model.apply(self.board, [{"op": "insert", "block": copied}])
                self.assertEqual(after["blocks"][-1], case["expect"])
                self.assertEqual(self.board, load("board_v1.json"))


class Calls(unittest.TestCase):
    def setUp(self):
        self.fixture = load("calls_v1.json")
        self.ctx = model.Ctx("HARNESS_demo", {"kind": "human", "id": "jake"})

    def test_every_call_has_a_well_formed_example(self):
        self.assertEqual([row["call"] for row in self.fixture["calls"]], list(model.CALLS))
        for row in self.fixture["calls"]:
            with self.subTest(row["call"]):
                spec = model.CALLS[row["call"]]
                self.assertEqual(model.check(spec["args"], row["args"], "args"), [])
                self.assertEqual(model.check(spec["result"], row["result"], "result"), [])
        for body in self.fixture["errors"]:
            self.assertEqual(model.check("ErrorBody", body), [])

    def test_a_relations_write_carries_the_version_it_read(self):
        case = self.fixture["twoWriters"]
        for args in (case["first"], case["second"]):
            self.assertEqual(model.check("BoardRelateArgs", args), [])
        blind = {k: v for k, v in case["second"].items() if k != "expectedRelationsVersion"}
        self.assertEqual(model.check("BoardRelateArgs", blind, "args"),
                         ["args: missing field 'expectedRelationsVersion'"])
        self.assertEqual(model.check("Relations", case["firstRelations"]), [])
        self.assertEqual(model.check("ErrorBody", case["secondError"]), [])
        self.assertEqual(case["second"]["expectedRelationsVersion"], case["first"]["expectedRelationsVersion"])
        self.assertEqual(case["secondError"]["currentVersion"], case["firstRelations"]["version"])

    def test_a_commits_target_may_pin_only_its_head(self):
        case = self.fixture["headOnly"]
        self.assertEqual(model.check("TargetRequest", case["request"]), [])
        self.assertEqual(model.check("TargetResolveResult", case["result"]), [])
        self.assertEqual(model.check("BoardDocument", case["document"], "board"), [])
        for call in ("compare.raw", "compare.structural"):
            self.assertEqual(model.check(model.CALLS[call]["args"], {"head": case["result"]["pins"]["head"]}, "args"),
                             ["args: missing field 'base'"])

    def test_dispatch_answers_through_the_handler(self):
        row = self.fixture["calls"][0]
        handlers = {"board.list": lambda ctx, args: row["result"]}
        self.assertEqual(model.dispatch(handlers, self.ctx, "board.list", row["args"]), row["result"])

    def test_dispatch_refuses_by_name_before_any_handler(self):
        def never(ctx, args):
            raise AssertionError("a refused call reached its handler")

        handlers = dict.fromkeys(model.CALLS, never)
        for case in self.fixture["refused"]:
            with self.subTest(case["call"]):
                body = model.dispatch(handlers, self.ctx, case["call"], case["args"])
                self.assertEqual(body["error"], "invalid")
                self.assertEqual(body.get("problems"), case["problems"])
                self.assertEqual(body["detail"], case.get("detail") or case["problems"][0])

    def test_dispatch_reports_a_missing_service_and_a_handler_refusal(self):
        self.assertEqual(model.dispatch({}, self.ctx, "board.list", {}),
                         {"error": "unavailable", "detail": "call 'board.list' is not served"})

        def stale(ctx, args):
            raise model.CodeboardError("conflict", "board 'board-min' is at version 3", current_version=3)

        body = model.dispatch({"board.list": stale}, self.ctx, "board.list", {})
        self.assertEqual(body, self.fixture["errors"][0])


class Generated(unittest.TestCase):
    def test_schema_and_types_match_the_table(self):
        spec = importlib.util.spec_from_file_location("codeboard_generate", CONTRACTS / "generate.py")
        generate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(generate)
        for name, text in generate.render().items():
            with self.subTest(name):
                self.assertEqual((CONTRACTS / name).read_text(encoding="utf-8"), text)


if __name__ == "__main__":
    unittest.main()
