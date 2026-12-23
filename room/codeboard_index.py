"""The repository overview (P52-8): one unsaved software map of a pinned revision, discovered from its own files.

    MapIndex(source_tree, read_many, index, head)      source_tree and read_many are the source service's source.tree
                                                       handler and batched whole-file read; index is Semantic.index;
                                                       head(ctx) -> the project's current Rev, read-only
    MapIndex(..., report=fn(ctx, receipt))             told once per overview what it cost: the revision, times and
                                                       counts, never a path or a body. source_tree and read_many are
                                                       handed the receipt as `spent`, for the fence's sum inside theirs
    .handlers() -> {"map.overview": fn(ctx, args) -> {"document", "coverage"}}

Discovery is the same for every project: the tree gives the system, its directories and files; the parsers give the code
inside a file; import statements give the relations, the external packages and the data stores; a call is related only
when its name is defined in the same file or imported from one. Every discovered file and definition cites its pinned
lines. Whatever was skipped, capped or could not be resolved is said in the coverage notes. Nothing is saved here: a map
is kept only through board.create.
"""
import collections
import contextlib
import hashlib
import json
import posixpath
import sys
import threading
import time

from . import codeboard_model as model
from . import codeboard_semantic as semantic

DIRECTORIES = 1500
FILES = 5000
ELEMENTS = 9000
RELATIONS = 5000
EXTERNALS = 40
EVIDENCE = 5
BATCH_CHARS = 4 << 20
READ_CHARS = 48 << 20
BUDGET_S = 60.0
CACHED = 4
CACHE_BYTES = 16 << 20
_TIMED_OUT, _CANCELLED = "time budget", "cancelled"      # why a reading stopped before its end
_PHASES = ("walk_s", "reads_s", "parse_invoke_wait_s", "place_connect_answer_s")   # a receipt's phases, none in another
_SUMS = (*_PHASES, "fence_nested_s", "fence_in_walk_nested_s", "dirs", "reads", "parse_calls", "parse_files")
SKIPPED_DIRS = frozenset((".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "vendor"))
STDLIB = frozenset(sys.stdlib_module_names)
# client libraries whose import is evidence of a data store
STORES = {"sqlite3": "SQLite", "aiosqlite": "SQLite", "better-sqlite3": "SQLite", "node:sqlite": "SQLite",
          "psycopg": "PostgreSQL", "psycopg2": "PostgreSQL", "asyncpg": "PostgreSQL", "pg": "PostgreSQL",
          "redis": "Redis", "ioredis": "Redis", "pymongo": "MongoDB", "mongodb": "MongoDB", "mongoose": "MongoDB",
          "pymysql": "MySQL", "mysql2": "MySQL"}
TOP_RESERVE = EXTERNALS + len(set(STORES.values()))   # element slots definitions leave for the stores and packages
NODE_BUILTINS = frozenset(("assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants",
                           "crypto", "dgram", "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2",
                           "https", "inspector", "module", "net", "os", "path", "perf_hooks", "process", "punycode",
                           "querystring", "readline", "repl", "stream", "string_decoder", "timers", "tls",
                           "trace_events", "tty", "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib"))
# how a parse reason starts when the run failed, not the file: asking again may answer
RUN_FAILURES = ("unavailable", "the structural worker", "busy", "output budget")
SCRIPT_ENDINGS =("", ".ts", ".tsx", ".js", ".mjs", ".jsx", "/index.ts", "/index.tsx", "/index.js")
_CODE = ("python", "javascript", "typescript", "tsx")


def _id(prefix, text):
    return prefix + hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]


def _ref(path, start, end=None):
    return {"path": path, "side": "head", "startLine": start, "endLine": max(start, end or start)}


@contextlib.contextmanager
def _clocked(receipt, name):
    """Add the wall time spent inside to receipt[name], raised out of or not."""
    began = time.monotonic()
    try:
        yield
    finally:
        receipt[name] += time.monotonic() - began


# ---- import resolution ----

def python_targets(spec, names, path, files):
    """-> (repo files one Python import statement lands on, whether it points inside the repository)."""
    level = len(spec) - len(spec.lstrip("."))
    parts = [part for part in spec[level:].split(".") if part]
    here = path.split("/")[:-1]
    if level:
        roots = [here[:len(here) - (level - 1)]] if level - 1 <= len(here) else []
    else:                                                    # the repo root, a src layout, then the importer's own tree
        roots = [[], ["src"]] + [here[:n] for n in range(len(here), 0, -1)]

    def module(base):
        stem = "/".join(base)
        return next((found for found in (f"{stem}.py", f"{stem}/__init__.py") if stem and found in files), None)

    for root in roots:
        whole = module(root + parts)
        found = {}
        for name in names:
            target = module(root + parts + [name]) or whole
            if target:
                found[name] = target
        if found:
            return found, True
        if whole:
            return {"": whole}, True
    return {}, bool(level)


def linked_target(spec, path, files, bare_is_relative):
    """The repo file a script, markup or style reference lands on, or None."""
    spec = spec.split("?")[0].split("#")[0]
    if spec.startswith("/"):
        stem = spec.lstrip("/")
    elif spec.startswith(".") or bare_is_relative:
        stem = posixpath.join(posixpath.dirname(path), spec)
    else:
        return None
    stem = posixpath.normpath(stem)
    found = next((stem + ending for ending in SCRIPT_ENDINGS if stem + ending in files), None)
    if found:
        return found
    if stem.endswith(".js"):                                 # TypeScript sources import their built names
        return next((found for found in (stem[:-3] + ".ts", stem[:-3] + ".tsx") if found in files), None)
    return None


def package_of(spec):
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") else parts[0]


# ---- the overview ----

class _Overview:
    def __init__(self, rev, receipt):
        self.rev, self.receipt = rev, receipt
        self.elements, self.relations = {}, {}
        self.notes, self.counts = [], collections.Counter()
        self.dropped = {}                                    # each element or relation a cap refused, by id -> its note
        self.failed = False                                  # something failed that another reading may get
        self.listing_cut = None                              # why the listing was stopped with directories still waiting

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def element(self, ident, label, level, parent=None, **extra):
        if ident not in self.elements:
            if len(self.elements) >= ELEMENTS - (TOP_RESERVE if level == "code" else 0):
                self.dropped[ident] = f"{level} elements over the cap"
                return None
            self.elements[ident] = {"id": ident, "label": label or "?", "level": level, "provenance": "discovered",
                                    **({"parent": parent} if parent else {}), **extra}
        return ident

    def relate(self, source, target, label, ref):
        if source == target or source not in self.elements or target not in self.elements:
            return
        ident = _id("r", f"{source}\0{target}\0{label}")
        held = self.relations.get(ident)
        if held is None:
            if len(self.relations) >= RELATIONS:
                self.dropped[ident] = f"{label} relations over the cap"
                return
            held = self.relations[ident] = {"id": ident, "from": source, "to": target, "label": label,
                                            "provenance": "discovered", "refs": []}
        if len(held["refs"]) < EVIDENCE and ref not in held["refs"]:
            held["refs"].append(ref)


class MapIndex:
    def __init__(self, source_tree, read_many, index, head, *, budget_s=BUDGET_S, report=lambda ctx, receipt: None):
        self.source_tree, self.read_many, self.index, self.head = source_tree, read_many, index, head
        self.budget_s, self.report = budget_s, report
        self._lock = threading.Lock()
        self._cache = collections.OrderedDict()
        self._cached_bytes = 0

    def handlers(self):
        return {"map.overview": self.overview}

    def overview(self, ctx, args, cancel=None):
        began, cpu = time.monotonic(), (time.thread_time(), time.process_time())
        receipt = {"head": args.get("rev"), "cache": "miss", "outcome": "failed"}     # what a read that raises reports
        try:
            rev = receipt["head"] = args.get("rev") or self.head(ctx)
            key = json.dumps([ctx.arc, rev], sort_keys=True)
            with self._lock:
                cached = self._cache.get(key)
                if cached is not None:
                    self._cache.move_to_end(key)
            if cached is not None:
                receipt = {"head": rev, "cache": "hit"}
                return json.loads(cached)
            receipt.update(dict.fromkeys(_SUMS, 0))
            return self._read(ctx, rev, key, cancel, receipt)
        finally:
            self._tell(ctx, receipt, began, cpu)

    def _tell(self, ctx, receipt, began, cpu):
        """Report one overview, its closing times added. The phases do not make up the total: what lies between them is
        unaccounted_s. The CPU is this thread's and this whole process's; the parser's child processes are in neither."""
        total, thread = time.monotonic() - began, threading.current_thread()
        if receipt["cache"] == "miss":
            receipt.update(unaccounted_s=total - sum(receipt.get(name, 0) for name in _PHASES),
                           thread_cpu_s=time.thread_time() - cpu[0], process_cpu_s=time.process_time() - cpu[1])
        receipt.update(total_s=total, thread_name=thread.name, thread_native_id=thread.native_id,
                       off_main_thread=thread is not threading.main_thread())
        self.report(ctx, {name: round(value, 3) if isinstance(value, float) else value
                          for name, value in receipt.items()})

    def _keep(self, key, answer):
        """Cache `answer` as JSON bytes within CACHED and CACHE_BYTES -> False when it alone is over the byte budget."""
        # surrogatepass: a lone surrogate in a repository's own names must not fail the reading; json.loads takes it
        encoded = json.dumps(answer, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass")
        if len(encoded) > CACHE_BYTES:
            return False
        with self._lock:
            previous = self._cache.pop(key, None)
            if previous is not None:
                self._cached_bytes -= len(previous)
            self._cache[key] = encoded
            self._cached_bytes += len(encoded)
            while len(self._cache) > CACHED or self._cached_bytes > CACHE_BYTES:
                _, evicted = self._cache.popitem(last=False)
                self._cached_bytes -= len(evicted)
        return True

    def _read(self, ctx, rev, key, cancel, receipt):
        """-> the revision read now, kept under `key` where it is worth keeping; the receipt is filled as it goes."""
        deadline = time.monotonic() + self.budget_s

        def stopped():
            if cancel is not None and cancel.is_set():
                return _CANCELLED
            return _TIMED_OUT if time.monotonic() >= deadline else None

        built = _Overview(rev, receipt)
        with _clocked(receipt, "walk_s"):
            files = self._walk(ctx, built, stopped)
        receipt["fence_in_walk_nested_s"] = receipt["fence_nested_s"]
        facts = self._parse(ctx, built, files, stopped, cancel, deadline)
        with _clocked(receipt, "place_connect_answer_s"):
            self._place(built, files, facts)
            self._connect(built, files, facts)
            answer = self._answer(ctx, built)
        reasons = [fact.get("reason") for fact in facts.values()]
        cut = next((why for why in (_CANCELLED, _TIMED_OUT) if why == built.listing_cut or why in reasons), None)
        timed_out = built.listing_cut == _TIMED_OUT or _TIMED_OUT in reasons
        # a revision never changes, so a reading is kept as it stands, notes and all, whole or partial. Not kept, because
        # asking again may answer better: a cancelled or failed one, and one the time budget cut that relates nothing
        kept = not (built.failed or stopped() == _CANCELLED or (timed_out and not built.relations))
        if kept:
            kept = self._keep(key, answer)
        receipt.update(outcome="failed" if built.failed else "cut" if cut else "ok", cut=cut,
                       listing_cut=built.listing_cut, kept=kept, files=len(files), files_cut=reasons.count(_TIMED_OUT),
                       relations=len(built.relations))
        return answer

    def _walk(self, ctx, built, stopped):
        """-> {path: size} for the revision's files, breadth first."""
        files, waiting, listed = {}, collections.deque([None]), 0
        while waiting:
            why = stopped()
            if why or listed >= DIRECTORIES or len(files) >= FILES:
                built.listing_cut = why
                built.note(f"{len(waiting)} directories were not listed: {why or 'tree cap'}")
                break
            path = waiting.popleft()
            built.receipt["dirs"] += 1
            try:
                got = self.source_tree(ctx, {"rev": built.rev, **({"path": path} if path else {})}, spent=built.receipt)
            except model.CodeboardError as err:
                if path is None:
                    raise
                built.counts[f"directories unavailable ({err.code})"] += 1
                built.failed = True
                continue
            listed += 1
            if got["truncated"]:
                built.note(f"the listing of {path or 'the root'} was cut short")
            for entry in got["entries"]:
                name = entry["path"].rsplit("/", 1)[-1]
                if ":" in name or "\\" in name:              # a board cannot cite such a path
                    built.counts["entries with ':' or '\\' in the name skipped"] += 1
                elif entry["type"] == "link":
                    built.counts["links not followed"] += 1
                elif entry["type"] == "file":
                    files[entry["path"]] = entry.get("size", 0)
                elif name in SKIPPED_DIRS:
                    built.counts["dependency or build directories skipped"] += 1
                else:
                    waiting.append(entry["path"])
        return files

    def _parse(self, ctx, built, files, stopped, cancel, deadline):
        """-> {path: {"lines", "status", "units", "imports" | "reason"}} for the files a parser covers. Source code comes
        first, tests after it, data and markup last, so a budget cuts the least of the structure."""
        def rank(path):
            tests = any(part in ("test", "tests") for part in path.split("/")[:-1])
            return (semantic.language_of(path) not in _CODE, tests, path.count("/"), path)

        facts, batch, held, total = {}, [], 0, 0

        def flush():
            nonlocal batch, held
            if batch:
                left = max(1.0, deadline - time.monotonic())
                built.receipt["parse_calls"] += 1
                built.receipt["parse_files"] += len(batch)
                with _clocked(built.receipt, "parse_invoke_wait_s"):
                    answers = self.index(batch, cancel=cancel, budget_s=left)
                for path, answer in answers.items():
                    facts[path].update(answer)
                    if answer["status"] != "ok" and answer["reason"].startswith(RUN_FAILURES):
                        built.failed = True
            batch, held = [], 0

        ordered = sorted((path for path in files if semantic.language_of(path)), key=rank)
        reads = self.read_many(ctx, built.rev, [path for path in ordered if files[path] <= semantic.FILE_CHARS],
                               spent=built.receipt)
        for path in ordered:
            reason = stopped()
            if not reason and (files[path] > semantic.FILE_CHARS):
                reason = "file too large"
            if not reason and total >= READ_CHARS:
                reason = "size budget"
            text = None
            if not reason:
                with _clocked(built.receipt, "reads_s"):         # the reading itself: read_many is lazy
                    got = semantic.next_answer(reads, path)
                built.receipt["reads"] += 1
                if isinstance(got, model.CodeboardError):
                    reason, built.failed = got.code, True
                elif got["status"] == "ok":
                    text = got.get("text", "")
                else:
                    reason = got["status"]
            if reason:
                facts[path] = {"lines": 1, "status": "raw", "reason": reason}
                continue
            facts[path] = {"lines": max(1, len(text.splitlines())), "status": "raw", "reason": "not analyzed"}
            batch.append({"path": path, "text": text})
            held += len(text)
            total += len(text)
            if held >= BATCH_CHARS:
                flush()
        flush()
        return facts

    def _place(self, built, files, facts):
        name = built.rev["repo"].replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        built.element("system", name, "system")

        def directory(path):
            if not path:
                return "system"
            above = directory(posixpath.dirname(path))
            if above is None:
                return None
            return built.element(_id("d", path), path.rsplit("/", 1)[-1], "container" if above == "system" else "component",
                                 above, description=path)

        def code(path, units, parent, stem):
            for number, unit in enumerate(units):
                qual = f"{stem}{unit['name']}#{number}"
                ident = built.element(_id("s", f"{path}\0{qual}"), unit["name"], "code", parent, technology=unit["kind"],
                                      coverage="full", refs=[_ref(path, unit["startLine"], unit["endLine"])])
                if ident:
                    unit["element"] = ident
                code(path, unit["children"], ident, f"{qual}.")  # under a refused one too, so the note counts them

        # every file before any definition, so the cap takes definitions before files; definitions also leave room
        # for the stores and external packages _connect adds after them
        parsed = []
        for path in sorted(files):
            parent = directory(posixpath.dirname(path))
            fact = facts.get(path)
            full = bool(fact) and fact["status"] == "ok"
            reason = None if full else fact["reason"] if fact else "no parser for this file type"
            ident = parent and built.element(
                _id("f", path), path.rsplit("/", 1)[-1], "component", parent, coverage="full" if full else "partial",
                description=path if full else f"{path} (not parsed: {reason})",
                refs=[_ref(path, 1, fact["lines"] if fact else 1)],
                **({"technology": semantic.language_of(path)} if semantic.language_of(path) else {}))
            if fact and not full:
                built.counts[f"files not parsed ({reason})"] += 1
            elif not fact:
                built.counts["files listed without a parser"] += 1
            if ident and full:
                parsed.append((path, fact, ident))
        for path, fact, ident in sorted(parsed, key=lambda item: semantic.language_of(item[0]) not in _CODE):
            code(path, fact["units"], ident, "")

    def _connect(self, built, files, facts):
        tops = {path.split("/")[0].removesuffix(".py") for path in files}
        external = collections.defaultdict(list)             # package -> [(file element, evidence)]
        links, callers = [], []                              # related after the stores and packages: the cap cuts last
        for path, fact in facts.items():
            if fact["status"] != "ok":
                continue
            source = _id("f", path)
            language = semantic.language_of(path)
            imported = {}                                    # a name this file imports -> the repo file defining it
            for item in fact["imports"]:
                ref, spec = _ref(path, item["line"]), item["spec"]
                if language == "python":
                    found, inside = python_targets(spec, item["names"], path, files)
                    imported.update({name: target for name, target in found.items() if name})
                    targets, package = set(found.values()), spec.split(".")[0]
                    inside = inside or (package in tops and package not in STDLIB)   # ours, even if unresolved
                    outside = not inside and package not in STDLIB
                else:
                    target = linked_target(spec, path, files, language in ("html", "css"))
                    targets, package = {target} if target else set(), package_of(spec)
                    inside = spec.startswith((".", "/")) or language in ("html", "css")
                    outside = not inside and ":" not in spec and package not in NODE_BUILTINS
                links += [(source, _id("f", target), ref) for target in targets]
                store = STORES.get(spec if spec in STORES else package)
                if store and not targets:
                    ident = built.element(_id("t", store), store, "store", description="a client library is imported")
                    if ident:
                        built.relate(source, ident, "uses", ref)
                elif not targets and outside:
                    external[package].append((source, ref))
                elif not targets and inside and "://" not in spec:
                    built.counts["imports that resolve to no listed file"] += 1
            callers.append((path, fact["units"], imported))
        ranked = sorted(external.items(), key=lambda item: (-len(item[1]), item[0]))
        for package, uses in ranked[:EXTERNALS]:
            ident = built.element(_id("x", package), package, "system", description="external package")
            for source, ref in uses if ident else ():
                built.relate(source, ident, "imports", ref)
        if len(ranked) > EXTERNALS:
            built.note(f"{len(ranked) - EXTERNALS} less used external packages are not shown")
        for source, target, ref in links:                    # file imports next, calls last
            built.relate(source, target, "imports", ref)
        for path, units, imported in callers:
            self._calls(built, path, units, imported, facts)

    def _calls(self, built, path, units, imported, facts):
        local = {unit["name"]: unit for unit in units}

        def definition(name):
            if name in local:
                return local[name]
            target = facts.get(imported.get(name), {})
            return next((unit for unit in target.get("units", ()) if unit["name"] == name), None)

        waiting = list(units)
        while waiting:
            unit = waiting.pop()
            waiting.extend(unit["children"])
            for name in unit["calls"]:
                called = definition(name)
                if called and "element" in unit and "element" in called:
                    built.relate(unit["element"], called["element"], "calls (matched by name)",
                                 _ref(path, unit["startLine"], unit["endLine"]))

    def _answer(self, ctx, built):
        counts = built.counts + collections.Counter(built.dropped.values())
        notes = built.notes + [f"{count} {what}" for what, count in sorted(counts.items())]
        partial = bool(notes)
        notes.append("calls are related only by name, within a file or through a Python import; "
                     "people are not discoverable")
        system = built.elements.get("system")
        if system:
            system["coverage"] = "partial" if partial else "full"
        document = {"schema": model.SCHEMA, "id": _id("overview-", json.dumps([ctx.arc, built.rev], sort_keys=True)),
                    "project": {"arc": ctx.arc, "repo": built.rev["repo"]}, "title": "Overview",
                    "target": {"kind": "plan"}, "pins": {"head": built.rev},
                    "blocks": [{"id": "map", "kind": "software_map", "title": "Repository",
                                "elements": list(built.elements.values()), "relations": list(built.relations.values())}],
                    "lenses": []}
        model.read_board(document)
        return {"document": document, "coverage": {"status": "partial" if partial else "full", "notes": notes}}
