"""P52-8: the repository overview. A fake source service over a dict of files; the parsing is the real semantic worker
where its packages are present."""
import json
import os
import pathlib
import shutil
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from room import codeboard_index
from room import codeboard_model as model
from room import codeboard_semantic as semantic

ROOT = pathlib.Path(__file__).resolve().parents[2]
NODE = shutil.which("node")                                  # tests only: the product is handed its runtime's node
MODULES = next((path for path in (os.environ.get("CODEBOARD_NODE_MODULES"), ROOT / "codeboard" / "node_modules",
                                  ROOT.parent / "p52-shell" / "codeboard" / "node_modules")
                if path and (pathlib.Path(path) / "web-tree-sitter").is_dir()), None)
REV = {"repo": "demo", "commit": "b" * 40}
CTX = model.Ctx("HARNESS_demo", {"kind": "chair", "id": "engi1"})

GENERIC = {
    "app/__init__.py": "",
    "app/main.py": ("import sqlite3\nimport requests\nfrom app.util import helper\n\n\n"
                    "class Server:\n    def serve(self):\n        return helper()\n"),
    "app/util.py": "def helper():\n    return 1\n",
    "web/page.js": "import { get } from './api';\nimport React from 'react';\nexport function page() { get(); }\n",
    "web/api.ts": "export function get(): number { return 1; }\n",
    "web/index.html": "<html><body><script src=\"page.js\"></script></body></html>\n",
    "README.md": "# demo\n",
    "node_modules/left-pad/index.js": "module.exports = 1;\n",
}


class Source:
    def __init__(self, files, broken=()):
        self.files, self.broken, self.calls = files, broken, []

    def tree(self, ctx, args, spent=None):
        path = args.get("path", "")
        self.calls.append(("tree", path))
        if path in self.broken:
            raise model.CodeboardError("unavailable", "cannot list")
        prefix = f"{path}/" if path else ""
        entries = {}
        for name, text in self.files.items():
            if name.startswith(prefix):
                head, _, rest = name[len(prefix):].partition("/")
                entries[prefix + head] = {"path": prefix + head, "type": "dir"} if rest else \
                    {"path": prefix + head, "type": "file", "size": len(text)}
        return {"rev": args["rev"], "entries": list(entries.values()), "truncated": False}

    def read(self, ctx, args):
        self.calls.append(("read", args["path"]))
        return {"rev": args["rev"], "path": args["path"], "status": "ok", "text": self.files[args["path"]]}

    def read_many(self, ctx, rev, paths, spent=None):
        for path in paths:
            yield path, self.read(ctx, {"rev": rev, "path": path})


def maps(source, index, **options):
    return codeboard_index.MapIndex(source.tree, source.read_many, index, lambda ctx: REV, **options)


def no_runtime():
    return semantic.Semantic(None, None).index


def parsed(imports):
    """A parser that answers for every file, with the given import specs per path."""
    def index(batch, cancel=None, budget_s=None):
        return {item["path"]: {"status": "ok", "units": [], "imports": [
            {"spec": spec, "line": 1, "names": []} for spec in imports.get(item["path"], ())]} for item in batch}
    return index


class Shape:
    def __init__(self, answer):
        self.answer = answer
        block, = answer["document"]["blocks"]
        self.elements = {item["id"]: item for item in block["elements"]}
        self.relations = block["relations"]

    def trail(self, ident):
        item = self.elements[ident]
        return (self.trail(item["parent"]) + "/" if "parent" in item else "") + item["label"]

    def named(self, trail):
        return next(item for ident, item in self.elements.items() if self.trail(ident) == trail)

    def related(self, label):
        return {(self.trail(r["from"]), self.trail(r["to"])) for r in self.relations if r["label"] == label}


class WithoutParsers(unittest.TestCase):
    def test_the_tree_is_still_explorable_and_says_what_was_not_parsed(self):
        answer = model.dispatch(maps(Source(GENERIC), no_runtime()).handlers(), CTX, "map.overview", {})
        self.assertEqual(model.check("MapOverviewResult", answer), [])
        self.assertEqual(answer["document"]["pins"], {"head": REV})
        shape = Shape(answer)
        self.assertEqual(shape.named("demo/app/main.py")["refs"][0]["path"], "app/main.py")
        self.assertEqual(shape.named("demo/app/main.py")["coverage"], "partial")
        self.assertEqual(shape.relations, [])
        self.assertEqual(answer["coverage"]["status"], "partial")
        notes = " | ".join(answer["coverage"]["notes"])
        self.assertIn("unavailable: no semantic runtime", notes)
        self.assertIn("1 dependency or build directories skipped", notes)
        self.assertNotIn("demo/node_modules", {shape.trail(ident) for ident in shape.elements})

    def test_a_directory_that_cannot_be_listed_is_counted_and_a_root_that_cannot_is_refused(self):
        answer = maps(Source(GENERIC, broken=("web",)), no_runtime()).overview(CTX, {})
        self.assertIn("1 directories unavailable (unavailable)", answer["coverage"]["notes"])
        refused = model.dispatch(maps(Source(GENERIC, broken=("",)), no_runtime()).handlers(), CTX, "map.overview", {})
        self.assertEqual(refused["error"], "unavailable")

    def test_a_finished_reading_is_kept_for_its_revision_and_a_cancelled_one_is_not(self):
        source = Source(GENERIC)
        service = maps(source, parsed({}))
        cancel = threading.Event()
        cancel.set()
        cut = service.overview(CTX, {"rev": REV}, cancel)
        self.assertIn("cancelled", " ".join(cut["coverage"]["notes"]))
        whole = service.overview(CTX, {})
        seen = len(source.calls)
        self.assertEqual(service.overview(CTX, {"rev": REV}), whole)
        self.assertEqual(len(source.calls), seen)

    def test_a_batched_read_out_of_step_is_refused_by_name(self):
        source = Source(GENERIC)

        def shifted(ctx, rev, paths, **more):
            return source.read_many(ctx, rev, paths[1:])

        service = codeboard_index.MapIndex(source.tree, shifted, parsed({}), lambda ctx: REV)
        refused = model.dispatch(service.handlers(), CTX, "map.overview", {})
        self.assertEqual(refused["error"], "unavailable")
        self.assertRegex(refused["detail"], "the batched read answered '.+' where '.+' was asked")

    def test_the_caps_cut_definitions_and_calls_before_stores_and_packages_and_count_each_once(self):
        def unit(name, calls=(), children=()):
            return {"name": name, "kind": "function", "startLine": 1, "endLine": 1, "calls": list(calls),
                    "children": list(children)}

        def index(batch, cancel=None, budget_s=None):
            specs = {"main.py": ("util", "util", "sqlite3", "requests"), "util.py": ("sqlite3",)}
            units = {"main.py": [unit("a", ["b"]), unit("b", ["a"]), unit("c", children=[unit("d")])], "util.py": []}
            return {item["path"]: {"status": "ok", "units": units[item["path"]], "imports": [
                {"spec": spec, "line": line, "names": []} for line, spec in enumerate(specs[item["path"]], 1)]}
                    for item in batch}

        def overview(**caps):
            with mock.patch.multiple(codeboard_index, **caps):
                answer = maps(Source({"main.py": "", "util.py": ""}), index).overview(CTX, {})
            return Shape(answer), answer["coverage"]["notes"]

        shape, notes = overview(ELEMENTS=7, TOP_RESERVE=2, RELATIONS=3)
        self.assertEqual(shape.related("uses"), {("demo/main.py", "SQLite"), ("demo/util.py", "SQLite")})
        self.assertEqual(shape.related("imports"), {("demo/main.py", "requests")})
        self.assertEqual(shape.related("calls (matched by name)"), set())
        self.assertIn("2 code elements over the cap", notes)
        self.assertIn("1 imports relations over the cap", notes)
        self.assertIn("2 calls (matched by name) relations over the cap", notes)
        _, notes = overview(ELEMENTS=3, TOP_RESERVE=0)       # a store two files import is dropped once
        self.assertIn("1 store elements over the cap", notes)
        self.assertIn("4 code elements over the cap", notes)

    def test_a_reading_something_failed_in_is_not_kept(self):
        for source, index in ((Source(GENERIC), no_runtime()), (Source(GENERIC, broken=("web",)), parsed({}))):
            service = maps(source, index)
            self.assertIsNot(service.overview(CTX, {}), service.overview(CTX, {}))

    def test_a_path_no_board_can_cite_is_skipped_and_an_unresolved_own_import_is_counted(self):
        files = {"app/__init__.py": "", "app/main.py": "", "web/page.js": "", "logs/10:00.txt": ""}
        imports = {"app/main.py": ["app.missing"], "web/page.js": ["perf_hooks"]}
        answer = maps(Source(files), parsed(imports)).overview(CTX, {})
        notes = answer["coverage"]["notes"]
        self.assertIn("1 entries with ':' or '\\' in the name skipped", notes)
        self.assertIn("1 imports that resolve to no listed file", notes)
        self.assertNotIn("external package", [item.get("description") for item in Shape(answer).elements.values()])


class CacheBudget(unittest.TestCase):
    def test_cached_bytes_are_detached_from_the_returned_answer(self):
        source = Source({"main.py": "x"})
        service = maps(source, parsed({}))
        answer = service.overview(CTX, {})
        want = json.loads(json.dumps(answer))
        answer["coverage"]["notes"].append("caller mutation")
        calls = len(source.calls)
        self.assertEqual(service.overview(CTX, {}), want)
        self.assertEqual(len(source.calls), calls)
        self.assertTrue(all(type(value) is bytes for value in service._cache.values()))

    def test_oversized_answer_is_returned_whole_but_not_retained(self):
        source = Source({"main.py": "x"})
        service = maps(source, parsed({}))
        with mock.patch.object(codeboard_index, "CACHE_BYTES", 1):
            first = service.overview(CTX, {})
            calls = len(source.calls)
            self.assertEqual(service.overview(CTX, {}), first)
        self.assertGreater(len(source.calls), calls)
        self.assertEqual(model.check("MapOverviewResult", first), [])
        self.assertEqual((service._cache, service._cached_bytes), ({}, 0))

    def test_byte_budget_evicts_the_least_recently_used_before_the_count_cap(self):
        source = Source({"main.py": "x"})
        service = maps(source, parsed({}))
        revs = [{"repo": "demo", "commit": str(n) * 40} for n in (1, 2, 3)]
        service.overview(CTX, {"rev": revs[0]})
        one = service._cached_bytes
        with mock.patch.object(codeboard_index, "CACHE_BYTES", one * 2):
            service.overview(CTX, {"rev": revs[1]})
            service.overview(CTX, {"rev": revs[0]})       # make revision 1 the most recently read
            service.overview(CTX, {"rev": revs[2]})
            self.assertEqual(len(service._cache), 2)
            self.assertEqual(service._cached_bytes, sum(map(len, service._cache.values())))
            self.assertLessEqual(service._cached_bytes, one * 2)
            calls = len(source.calls)
            service.overview(CTX, {"rev": revs[0]})
            self.assertEqual(len(source.calls), calls)
            service.overview(CTX, {"rev": revs[1]})
            self.assertGreater(len(source.calls), calls)

    def test_concurrent_same_revision_replacement_does_not_double_charge_bytes(self):
        gate = threading.Barrier(2)
        parse = parsed({})

        def index(batch, **kwargs):
            gate.wait(timeout=5)
            return parse(batch)

        service = maps(Source({"main.py": "x"}), index)
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda _: service.overview(CTX, {}), range(2)))
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(len(service._cache), 1)
        self.assertEqual(service._cached_bytes, len(next(iter(service._cache.values()))))


class OnAFakedClock(unittest.TestCase):
    """The overview's clocks read self.now: the wall as it is, the thread's CPU at half and the process's at twice."""

    def setUp(self):
        self.now = 0.0
        patched = mock.patch.object(codeboard_index, "time", types.SimpleNamespace(
            monotonic=lambda: self.now, thread_time=lambda: self.now / 2, process_time=lambda: self.now * 2))
        patched.start()
        self.addCleanup(patched.stop)


class CutByTheBudget(OnAFakedClock):
    """What is kept of a reading when the time budget runs out."""

    def setUp(self):
        super().setUp()
        self.head, self.source = REV, Source(GENERIC)

    def service(self, relates=True, first="time budget", cancels=None, **options):
        def index(batch, cancel=None, budget_s=None):
            self.now += codeboard_index.BUDGET_S
            if cancels:
                cancels.set()
            answers = {item["path"]: {"status": "raw", "reason": "time budget" if number else first}
                       for number, item in enumerate(batch)}
            if relates:                                      # one file read in time, and its import is a relation
                answers[batch[1]["path"]] = {"status": "ok", "units": [],
                                             "imports": [{"spec": "sqlite3", "line": 1, "names": []}]}
            return answers
        return codeboard_index.MapIndex(self.source.tree, self.source.read_many, index, lambda ctx: self.head, **options)

    def test_each_cut_reading_reports_what_the_time_budget_cut(self):
        told = []
        service = self.service(relates=False, report=lambda ctx, receipt: told.append(receipt))
        service.overview(CTX, {})
        service.overview(CTX, {})
        self.assertEqual([(r["cache"], r["outcome"], r["cut"], r["listing_cut"], r["files_cut"], r["relations"], r["kept"])
                          for r in told], [("miss", "cut", "time budget", None, 6, 0, False)] * 2)

    def test_a_cut_reading_that_relates_something_is_kept_for_its_revision_and_only_for_it(self):
        service = self.service()
        cut = service.overview(CTX, {})
        self.assertEqual((cut["document"]["pins"], cut["coverage"]["status"]), ({"head": REV}, "partial"))
        self.assertIn("files not parsed (time budget)", " | ".join(cut["coverage"]["notes"]))
        self.assertTrue(Shape(cut).relations)
        seen = len(self.source.calls)
        self.assertEqual(service.overview(CTX, {}), cut)
        self.assertEqual(len(self.source.calls), seen)
        self.head = {"repo": "demo", "commit": "c" * 40}     # a moved head is read anew, under its own pins
        self.assertEqual(service.overview(CTX, {})["document"]["pins"], {"head": self.head})
        self.assertGreater(len(self.source.calls), seen)
        self.assertEqual(service.overview(CTX, {"rev": REV}), cut)

    def test_a_cut_reading_that_was_also_cancelled_or_failed_is_read_again(self):
        cancel = threading.Event()
        service = self.service(cancels=cancel)
        cancelled = service.overview(CTX, {}, cancel)
        self.assertIsNot(service.overview(CTX, {}), cancelled)
        service = self.service(first="busy")
        self.assertIsNot(service.overview(CTX, {}), service.overview(CTX, {}))

    def test_a_cut_reading_that_relates_nothing_is_read_again_by_the_next_request(self):
        service = self.service(relates=False)
        cut = service.overview(CTX, {})
        self.assertEqual(Shape(cut).relations, [])
        self.assertIn("files not parsed (time budget)", " | ".join(cut["coverage"]["notes"]))
        seen = len(self.source.calls)
        self.assertIsNot(service.overview(CTX, {}), cut)
        self.assertGreater(len(self.source.calls), seen)
        service.index = parsed({"app/main.py": ["sqlite3"]})     # a later request gets through, and that one is kept
        whole = service.overview(CTX, {})
        self.assertTrue(Shape(whole).relations)
        self.assertEqual(service.overview(CTX, {}), whole)

    def test_a_reading_cut_while_listing_that_relates_nothing_is_read_again(self):
        source = Source({"app/main.py": ""})

        def tree(ctx, args, **more):
            self.now += codeboard_index.BUDGET_S
            return source.tree(ctx, args)

        service = codeboard_index.MapIndex(tree, source.read_many, parsed({}), lambda ctx: REV)
        cut = service.overview(CTX, {})
        self.assertIn("1 directories were not listed: time budget", cut["coverage"]["notes"])
        self.assertIsNot(service.overview(CTX, {}), cut)

    def test_a_whole_reading_that_relates_nothing_is_kept_though_the_clock_ran_out_after_it(self):
        answers = parsed({})

        def index(batch, **options):
            self.now += codeboard_index.BUDGET_S
            return answers(batch, **options)

        told = []
        service = maps(self.source, index, report=lambda ctx, receipt: told.append(receipt))
        whole = service.overview(CTX, {})
        self.assertEqual(Shape(whole).relations, [])
        self.assertNotIn("time budget", " | ".join(whole["coverage"]["notes"]))
        self.assertEqual(service.overview(CTX, {}), whole)
        self.assertEqual((told[0]["outcome"], told[0]["cut"], told[0]["kept"]), ("ok", None, True))

    def test_a_reading_a_size_cap_cut_is_kept_though_it_relates_nothing(self):
        service = self.service()
        with mock.patch.object(codeboard_index, "READ_CHARS", 0):
            cut = service.overview(CTX, {})
            self.assertEqual(Shape(cut).relations, [])
            self.assertIn("files not parsed (size budget)", " | ".join(cut["coverage"]["notes"]))
            self.assertEqual(service.overview(CTX, {}), cut)


class Receipt(OnAFakedClock):
    """What each overview reports of its own cost: once per call, after the work, in times and counts."""

    def setUp(self):
        super().setUp()
        self.told = []
        self.source = Source({"app/main.py": "", "app/util.py": "", "README.md": ""})

    def service(self, tree=None):
        def listing(ctx, args, spent):
            self.now += 2
            spent["fence_nested_s"] += 0.5
            return self.source.tree(ctx, args)

        def reading(ctx, rev, paths, spent):
            for answer in self.source.read_many(ctx, rev, paths):
                self.now += 3
                spent["fence_nested_s"] += 0.25
                yield answer

        def index(batch, **options):
            self.now += 5
            return parsed({"app/main.py": ["sqlite3"]})(batch, **options)

        def head(ctx):
            self.now += 1                                    # outside every phase: it shows as unaccounted
            return REV

        service = codeboard_index.MapIndex(tree or listing, reading, index, head,
                                           report=lambda ctx, receipt: self.told.append((ctx, receipt)))
        self.answering(service, lambda: setattr(self, "now", self.now + 7))
        return service

    def answering(self, service, first):
        """Run first() as the answer is put together, after the listing, the reads and the parser are done."""
        real = service._answer

        def answer(ctx, built):
            first()
            return real(ctx, built)
        service._answer = answer

    def test_a_read_reports_its_phases_once_and_the_kept_repeat_reports_a_hit(self):
        service = self.service()
        answer = service.overview(CTX, {})
        self.assertEqual(service.overview(CTX, {}), answer)
        self.assertEqual(maps(self.source, parsed({"app/main.py": ["sqlite3"]})).overview(CTX, {}), answer)   # unreported
        thread = threading.current_thread()
        who = {"thread_name": thread.name, "thread_native_id": thread.native_id,
               "off_main_thread": thread is not threading.main_thread()}
        (ctx, read), (_, hit) = self.told
        self.assertIs(ctx, CTX)
        self.assertEqual(read, {
            "head": REV, "cache": "miss", "outcome": "ok", "cut": None, "listing_cut": None, "kept": True,
            "total_s": 23, "walk_s": 4, "reads_s": 6, "parse_invoke_wait_s": 5, "place_connect_answer_s": 7,
            "unaccounted_s": 1, "fence_nested_s": 1.5, "fence_in_walk_nested_s": 1.0, "thread_cpu_s": 11.5,
            "process_cpu_s": 46, "dirs": 2, "files": 3, "reads": 2, "parse_calls": 1, "parse_files": 2, "files_cut": 0,
            "relations": 1, **who})
        self.assertEqual(hit, {"head": REV, "cache": "hit", "total_s": 1, **who})

    def test_cancellation_is_reported_where_it_cut_and_not_where_it_came_after(self):
        before, after = threading.Event(), threading.Event()
        before.set()
        self.service().overview(CTX, {}, before)
        service = self.service()
        self.answering(service, after.set)
        service.overview(CTX, {}, after)
        self.assertEqual([(r["outcome"], r["cut"], r["listing_cut"], r["kept"]) for _, r in self.told],
                         [("cut", "cancelled", "cancelled", False), ("ok", None, None, False)])

    def test_a_read_that_raises_reports_failed_and_raises_the_same_thing(self):
        refusal = model.CodeboardError("unavailable", "cannot list")

        def tree(ctx, args, spent):
            self.now += 2
            raise refusal

        with self.assertRaises(model.CodeboardError) as caught:
            self.service(tree=tree).overview(CTX, {})
        self.assertIs(caught.exception, refusal)
        (_, receipt), = self.told
        self.assertEqual((receipt["cache"], receipt["outcome"], receipt["walk_s"], receipt["total_s"]),
                         ("miss", "failed", 2, 3))
        self.assertNotIn("cannot list", str(receipt))


@unittest.skipUnless(NODE and MODULES, "node or the tree-sitter packages are not installed")
class Discovered(unittest.TestCase):
    def test_a_generic_repository_drills_to_symbols_with_substantiated_relations(self):
        index = semantic.Semantic(None, None, node=NODE, runtime=ROOT / "codeboard" / "src" / "semantic",
                                  modules=MODULES).index
        answer = maps(Source(GENERIC), index).overview(CTX, {})
        self.assertEqual(model.check("MapOverviewResult", answer), [])
        shape = Shape(answer)
        self.assertEqual(shape.named("demo/app")["level"], "container")
        serve = shape.named("demo/app/main.py/Server/serve")
        self.assertEqual((serve["level"], serve["refs"][0]["startLine"], serve["refs"][0]["endLine"]), ("code", 7, 8))
        self.assertEqual(shape.related("imports"), {
            ("demo/app/main.py", "demo/app/util.py"), ("demo/app/main.py", "requests"),
            ("demo/web/page.js", "demo/web/api.ts"), ("demo/web/page.js", "react"),
            ("demo/web/index.html", "demo/web/page.js")})
        self.assertEqual(shape.related("uses"), {("demo/app/main.py", "SQLite")})
        self.assertEqual(shape.named("SQLite")["level"], "store")
        self.assertEqual(shape.related("calls (matched by name)"), {
            ("demo/app/main.py/Server/serve", "demo/app/util.py/helper")})
        self.assertIn("1 files listed without a parser", answer["coverage"]["notes"])


if __name__ == "__main__":
    unittest.main()
