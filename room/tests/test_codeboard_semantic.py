"""P52-4: the semantic adapter. Coverage comes from the raw comparison whatever the worker does; the end-to-end cases run
the real worker and grammars."""
import difflib
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

from room import codeboard_model as model
from room import codeboard_semantic as semantic

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = ROOT / "codeboard" / "src" / "semantic"
NODE = shutil.which("node")                                  # tests only: the product is handed its runtime's node
# a worktree without its own install reads the shell worktree's packages (lead2 1301912, tests only)
MODULES = next((path for path in (os.environ.get("CODEBOARD_NODE_MODULES"), ROOT / "codeboard" / "node_modules",
                                  ROOT.parent / "p52-shell" / "codeboard" / "node_modules")
                if path and (pathlib.Path(path) / "web-tree-sitter").is_dir()), None)
BASE = {"repo": "demo", "commit": "a" * 40}
HEAD = {"repo": "demo", "commit": "b" * 40}
CTX = model.Ctx("HARNESS_demo", {"kind": "chair", "id": "engi1"})


def hunks(before, after, stem):
    a, b = (before or "").splitlines(), (after or "").splitlines()
    out = []
    for tag, i, j, k, m in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        out.append({"id": f"{stem}{len(out) + 1}", "oldStart": i + 1, "oldLines": j - i, "newStart": k + 1,
                    "newLines": m - k, "lines": [f"-{line}" for line in a[i:j]] + [f"+{line}" for line in b[k:m]]})
    return out


class Source:
    """The two source-service calls the adapter uses, over {path: (before | None, after | None)}."""

    def __init__(self, files, binary=(), unreadable=()):
        self.files, self.binary, self.unreadable, self.reads = files, binary, unreadable, []

    def compare(self, ctx, args):
        diffs = []
        for number, (path, (before, after)) in enumerate(self.files.items()):
            status = "added" if before is None else "deleted" if after is None else "modified"
            binary = path in self.binary
            diffs.append({"path": path, "status": status, "binary": binary, "tooLarge": False,
                          "hunks": [] if binary else hunks(before, after, f"f{number}h")})
        return {"base": args["base"], "head": args["head"], "files": diffs, "truncated": False}

    def read(self, ctx, args):
        self.reads.append(args["path"])
        if args["path"] in self.unreadable:
            raise model.CodeboardError("not_found", "no such revision")
        text = self.files[args["path"]][0 if args["rev"] == BASE else 1]
        return {"rev": args["rev"], "path": args["path"], "status": "ok", "text": text}

    def read_many(self, ctx, rev, paths):
        for path in paths:
            try:
                yield path, self.read(ctx, {"rev": rev, "path": path})
            except model.CodeboardError as err:
                yield path, err


def compare(source, cancel=None, **options):
    service = semantic.Semantic(source.compare, source.read_many, **options)
    result = model.dispatch(service.handlers(), CTX, "compare.structural", {"base": BASE, "head": HEAD}) \
        if cancel is None else service.structural(CTX, {"base": BASE, "head": HEAD}, cancel)
    return result


def two_files():
    return Source({"one.py": ("a = 1\n", "a = 2\n"), "two.py": ("b = 1\n", "b = 2\n")})


class Coverage(unittest.TestCase):
    def assertRaw(self, result, source, reasons):
        self.assertEqual(model.check("StructuralComparison", result), [])
        raw = source.compare(CTX, {"base": BASE, "head": HEAD})
        self.assertEqual([f["hunks"] for f in result["files"]], [[h["id"] for h in f["hunks"]] for f in raw["files"]])
        self.assertEqual([f["status"] for f in result["files"]], [f["status"] for f in raw["files"]])
        self.assertEqual([(f["path"], f["mode"]) for f in result["files"] if f["path"] in reasons],
                         [(path, "raw") for path in reasons])
        for entry in result["files"]:
            if entry["path"] in reasons:
                self.assertIn(reasons[entry["path"]], entry["reason"])

    def test_without_a_runtime_every_file_is_raw_and_no_source_is_read(self):
        source = two_files()
        result = compare(source)
        self.assertRaw(result, source, {"one.py": "unavailable", "two.py": "unavailable"})
        self.assertEqual(source.reads, [])

    def test_binary_unsupported_and_unreadable_files_say_why(self):
        source = Source({"a.png": ("x\n", "y\n"), "b.zz": ("x\n", "y\n"), "c.py": ("x\n", "y\n")},
                        binary=("a.png",), unreadable=("c.py",))
        with tempfile.TemporaryDirectory() as runtime:
            pathlib.Path(runtime, "worker.ts").write_text("throw new Error('never started')\n", encoding="utf-8")
            result = compare(source, node=sys.executable, runtime=runtime)
        self.assertRaw(result, source, {"a.png": "binary", "b.zz": "unsupported", "c.py": "no such revision"})

    def test_a_request_already_cancelled_reads_no_source(self):
        cancel, source = threading.Event(), two_files()
        cancel.set()
        with tempfile.TemporaryDirectory() as runtime:
            pathlib.Path(runtime, "worker.ts").write_text("throw new Error('never started')\n", encoding="utf-8")
            result = compare(source, cancel, node=sys.executable, runtime=runtime)
        self.assertRaw(result, source, {"one.py": "cancelled", "two.py": "cancelled"})
        self.assertEqual(source.reads, [])

    def test_an_absent_or_unstartable_runtime_names_its_files(self):
        with tempfile.TemporaryDirectory() as runtime:
            node, worker = pathlib.Path(runtime, "node.txt"), pathlib.Path(runtime, "worker.mjs")
            source = two_files()
            both = compare(source, node=node, runtime=runtime)
            self.assertRaw(both, source, {"one.py": f"missing {node}, {worker}", "two.py": "unavailable"})
            worker.write_text("", encoding="utf-8")
            one = compare(source, node=node, runtime=runtime)
            self.assertRaw(one, source, {"one.py": f"(missing {node})", "two.py": "unavailable"})
            self.assertEqual(source.reads, [])
            node.write_text("not a program\n", encoding="utf-8")
            unstarted = compare(source, node=node, runtime=runtime)
            self.assertRaw(unstarted, source, {"one.py": f"did not start ({node}", "two.py": "unavailable"})


@unittest.skipUnless(NODE, "node is not installed")
class Worker(unittest.TestCase):
    def fake(self, body):
        runtime = tempfile.TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        pathlib.Path(runtime.name, "worker.ts").write_text(body, encoding="utf-8")
        return {"node": NODE, "runtime": runtime.name}

    def modes(self, result):
        self.assertEqual(model.check("StructuralComparison", result), [])
        self.assertEqual([f["hunks"] for f in result["files"]], [["f0h1"], ["f1h1"]])
        return [(f["mode"], f.get("reason", "")) for f in result["files"]]

    FIRST = ("process.stdin.resume();\n"
             "process.stdout.write(JSON.stringify({type: 'file', path: 'one.py', mode: 'structural', units: []}) + '\\n');\n"
             "setInterval(() => {}, 1000);\n")

    def test_a_stalled_worker_keeps_what_it_answered_and_the_rest_stays_raw(self):
        result = compare(two_files(), budget_s=5, **self.fake(self.FIRST))
        self.assertEqual(self.modes(result), [("structural", ""), ("raw", "time budget")])
        self.assertTrue(result["truncated"])

    def test_cancellation_keeps_every_hunk(self):
        cancel = threading.Event()
        timer = threading.Timer(1.0, cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        result = compare(two_files(), cancel, budget_s=30, **self.fake("setInterval(() => {}, 1000);\n"))
        self.assertEqual(self.modes(result), [("raw", "cancelled"), ("raw", "cancelled")])
        self.assertTrue(result["truncated"])

    def test_a_crashed_worker_is_named(self):
        result = compare(two_files(), **self.fake("process.stderr.write('boom'); process.exit(3);\n"))
        for mode, reason in self.modes(result):
            self.assertEqual(mode, "raw")
            self.assertIn("failed: boom", reason)

    def test_a_unit_claiming_a_foreign_hunk_leaves_its_file_raw(self):
        unit = "{id: 'u', kind: 'other', name: 'n', change: 'added', hunks: ['nope']}"
        result = compare(two_files(), **self.fake(self.FIRST.replace("units: []", f"units: [{unit}]")
                                                  .replace("setInterval(() => {}, 1000);", "process.exit(0);")))
        self.assertIn("claims a hunk", self.modes(result)[0][1])

    def test_a_move_that_breaks_the_contract_leaves_its_file_raw(self):
        unit = "{id: 'u', kind: 'other', name: 'n', change: 'added', hunks: ['f0h1']}"
        move = ("process.stdout.write(JSON.stringify({type: 'moved', path: 'one.py', id: 'u', base: {}, head: {}})"
                " + '\\n');\nprocess.exit(0);")
        result = compare(two_files(), **self.fake(self.FIRST.replace("units: []", f"units: [{unit}]")
                                                  .replace("setInterval(() => {}, 1000);", move)))
        mode, reason = self.modes(result)[0]
        self.assertEqual((mode, result["files"][0]["units"], result["groups"]), ("raw", [], []))
        self.assertIn("invalid worker answer", reason)

    def test_an_answer_too_deep_to_read_leaves_every_file_raw_with_a_reason(self):
        result = compare(two_files(), **self.fake("process.stdout.write('['.repeat(200000) + '\\n');\n"))
        self.assertEqual(self.modes(result), [("raw", "the structural worker answered something unreadable")] * 2)

    def test_the_request_reaches_the_worker_as_raw_utf8_not_escapes(self):
        """G5: ensure_ascii=True made each non-ASCII char 6-12 bytes of \\u escape and a 16 Mi-char request ~96 MiB."""
        text = "名前 = 'ü'  # 🙂\n"
        sent = []

        def converse(this, proc, payload, stop, take):
            sent.append(payload)

        with mock.patch.object(semantic.Semantic, "_converse", autospec=True, side_effect=converse):
            semantic.Semantic(None, None, **self.fake("process.exit(0);\n")).index([{"path": "a.py", "text": text}])
        self.assertEqual(len(sent), 1)
        self.assertEqual(json.loads(sent[0].decode("utf-8"))["files"][0]["text"], text)
        for raw in ("名前", "ü", "🙂"):
            self.assertIn(raw.encode("utf-8"), sent[0])
        self.assertNotIn(b"\\u", sent[0])

    def test_only_what_is_sent_counts_against_the_size_budget(self):
        runtime = self.fake("process.exit(0);\n")
        source = Source({"big.py": ("a" * 40, "b" * 40), "small.py": ("c\n", "d\n")})
        with mock.patch.object(semantic, "INPUT_CHARS", 20):
            result = compare(source, **runtime)
            index = semantic.Semantic(None, None, **runtime).index(
                [{"path": "big.csv", "text": "x" * 40}, {"path": "big.py", "text": "y" * 40},
                 {"path": "small.py", "text": "z"}])
        self.assertEqual([entry["reason"] == "size budget" for entry in result["files"]], [True, False])
        self.assertEqual([index[path]["reason"] == "size budget" for path in ("big.csv", "big.py", "small.py")],
                         [False, True, False])


@unittest.skipUnless(NODE and MODULES, "node or the tree-sitter packages are not installed")
class RealWorker(unittest.TestCase):
    OPTIONS = {"node": NODE, "runtime": SOURCE, "modules": MODULES}

    def test_moved_functions_in_python_and_typescript_with_navigable_units_and_calls(self):
        def py(name, word):
            return f"def {name}(value):\n    total = value + len('{word}')\n    print(total)\n    return total\n"

        def ts(name, word):
            return f"export function {name}(value: string) {{\n  const total = value + '{word}';\n  log(total);\n}}\n"

        files = {}
        for path, make in (("room/a.py", py), ("web/tests/b.ts", ts)):
            first, second, third = make("first", "a"), make("second", "bb"), make("third", "ccc")
            files[path] = ("\n".join([first, second, third]), "\n".join([third, first, second]))
        result = compare(Source(files), **self.OPTIONS)
        self.assertEqual(model.check("StructuralComparison", result), [])
        for entry in result["files"]:
            self.assertEqual((entry["mode"], entry.get("reason")), ("structural", None))
            moved = next(unit for unit in entry["units"] if unit["name"] == "third")
            self.assertEqual((moved["change"], moved["head"]["startLine"]), ("moved", 1))
            self.assertEqual(moved["base"]["pin"], BASE)
            self.assertTrue(moved["calls"])
        self.assertEqual([group["label"] for group in result["groups"]], ["room", "Tests"])
        self.assertFalse(result["truncated"])

    def test_the_index_gives_units_calls_and_imports(self):
        service = semantic.Semantic(None, None, **self.OPTIONS)
        out = service.index([{"path": "a.py", "text": "import os\ndef go():\n    os.getcwd()\n"},
                             {"path": "bad.js", "text": "function ( {\n"}, {"path": "a.zz", "text": ""}])
        self.assertEqual(out["a.py"]["units"][0]["calls"], ["getcwd"])
        self.assertEqual(out["a.py"]["imports"], [{"spec": "os", "names": [], "line": 1}])
        self.assertEqual(out["bad.js"], {"status": "raw", "reason": "syntax error"})
        self.assertEqual(out["a.zz"], {"status": "raw", "reason": "unsupported language"})


if __name__ == "__main__":
    unittest.main()
