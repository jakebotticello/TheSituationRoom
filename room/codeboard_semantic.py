"""Structural code understanding (P52-4): the daemon's side of the semantic worker.

    Semantic(compare_raw, read_many, node=, runtime=)       compare_raw and read_many are the source service's own
                                                            compare.raw handler and batched whole-file read
    .handlers() -> {"compare.structural": fn(ctx, args)}
    .structural(ctx, args, cancel=None) -> StructuralComparison
    .index(files, cancel=None) -> {path: {"status": "ok", "units", "imports"} | {"status": "raw", "reason"}}
    .close()
    language_of(path) -> the parser language, or None

The file list and every hunk id come from the raw comparison before anything is parsed, so coverage does not depend on
the worker: a file it did not answer for (cancelled, over budget, crashed, no runtime) stays mode "raw" with the reason.

`node` and `runtime` come from the installed runtime and are never looked up on PATH. `runtime` is the directory that
holds the worker (a built worker.mjs with its .wasm beside it, or the source worker.ts); `modules` names a node_modules
directory for a source run outside the package. When node or the worker is absent, the reason names each missing file.
"""
import fnmatch
import json
import pathlib
import posixpath
import queue
import subprocess
import tempfile
import threading
import time

from . import codeboard_model as model

LANGUAGES = {".py": "python", ".pyi": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
             ".jsx": "javascript", ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
             ".json": "json", ".html": "html", ".htm": "html", ".css": "css"}
BUDGET_S = 20.0
FILE_CHARS = 1 << 20
INPUT_CHARS = 16 << 20
OUTPUT_BYTES = 32 << 20
SLOTS = 2
# (label, patterns over the repo path), first match wins; anything else groups by its top directory
GROUPS = (
    ("Tests", ("tests/*", "*/tests/*", "test/*", "*/test/*", "test_*.py", "*/test_*.py", "*_test.py", "*.test.*",
               "*.spec.*")),
    ("Docs", ("docs/*", "*/docs/*", "*.md")),
    ("Generated", ("*.min.js", "*.min.css", "*lock.json", "dist/*", "*/dist/*", "generated/*", "*/generated/*",
                   "vendor/*", "*/vendor/*")),
)
_STOPPED = ("cancelled", "time budget", "size budget", "output budget", "busy")


def language_of(path):
    return LANGUAGES.get(posixpath.splitext(path)[1].lower())


class _Stop:
    """When one request has to give up: its deadline, its caller's cancel event, or the service closing."""

    def __init__(self, budget_s, cancel, closed):
        self.deadline, self.cancel, self.closed = time.monotonic() + budget_s, cancel, closed

    def why(self):
        if self.closed.is_set() or (self.cancel is not None and self.cancel.is_set()):
            return "cancelled"
        return "time budget" if time.monotonic() >= self.deadline else None

    def left_ms(self):
        return max(0, int((self.deadline - time.monotonic()) * 1000))


class Semantic:
    def __init__(self, compare_raw, read_many, *, node=None, runtime=None, modules=None, groups=GROUPS,
                 budget_s=BUDGET_S, slots=SLOTS):
        self.compare_raw, self.read_many = compare_raw, read_many
        self.node, self.runtime, self.modules = node, runtime, modules
        self.groups, self.budget_s = groups, budget_s
        self._slots = threading.BoundedSemaphore(slots)
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._live = set()

    def handlers(self):
        return {"compare.structural": self.structural}

    def close(self):
        """Stop every running worker; later requests answer raw."""
        self._closed.set()
        with self._lock:
            live = list(self._live)
        for proc in live:
            proc.kill()

    # ---- compare.structural ----

    def structural(self, ctx, args, cancel=None):
        stop = _Stop(self.budget_s, cancel, self._closed)
        raw = self.compare_raw(ctx, dict(args))
        worker, absent = self._worker()
        files, wanted = [], []
        for diff in raw["files"]:
            entry = {"path": diff["path"], "status": diff["status"], "mode": "raw", "units": [],
                     "hunks": [hunk["id"] for hunk in diff["hunks"]]}
            if "oldPath" in diff:
                entry["oldPath"] = diff["oldPath"]
            language = language_of(diff["path"])
            if language:
                entry["language"] = language
            files.append(entry)
            if diff["binary"] or diff["tooLarge"]:
                entry["reason"] = "binary file" if diff["binary"] else "file too large"
            elif not language:
                entry["reason"] = "unsupported language"
            elif absent:
                entry["reason"] = absent
            else:
                wanted.append((diff, entry))
        paths = [_paths(diff) for diff, _ in wanted]
        reads = {side: self.read_many(ctx, args[side], [at[side] for at in paths if side in at])
                 for side in ("base", "head")}           # each reads on demand: nothing once the request has stopped
        request, waiting, size = [], {}, 0
        for (diff, entry), at in zip(wanted, paths):
            reason = stop.why()
            if not reason:
                sides, reason = _sides({side: next_answer(reads[side], path) for side, path in at.items()})
            if not reason:
                length = sum(len(text) for text in sides if text is not None)
                reason = "size budget" if size + length > INPUT_CHARS else None
            if reason:
                entry["reason"] = reason
                continue
            size += length
            waiting[entry["path"]] = entry
            request.append({"path": entry["path"], "language": entry["language"], "hunks": diff["hunks"],
                            "baseText": sides[0], "headText": sides[1],
                            **({"oldPath": entry["oldPath"]} if "oldPath" in entry else {})})
        if request:
            answered = set()
            unfinished = self._run(worker, {"op": "compare", "pins": {"base": args["base"], "head": args["head"]},
                                            "files": request}, stop, lambda line: self._take(line, waiting, answered))
            for path, entry in waiting.items():
                if path not in answered:
                    entry["reason"] = unfinished or "the structural worker did not answer"
        return {"base": raw["base"], "head": raw["head"], "files": files, "groups": self._group(files),
                "truncated": raw["truncated"] or any(entry.get("reason") in _STOPPED for entry in files)}

    def _take(self, line, waiting, answered):
        """Fold one worker line into the file it names. A unit that breaks the contract leaves its file raw."""
        entry = waiting.get(line.get("path"))
        if entry is None:
            return
        if line["type"] == "file":
            answered.add(entry["path"])
            if line["mode"] != "structural":
                entry["reason"] = str(line.get("reason") or "not analyzed")
                return
            problems = [p for unit in line["units"] for p in model.check("CodeUnit", unit, "unit")]
            if not problems and not _claimed(line["units"]) <= set(entry["hunks"]):
                problems = ["unit: claims a hunk the file does not have"]
            if problems:
                _refuse(entry, problems[0])
                return
            entry["mode"], entry["units"] = "structural", line["units"]
        elif line["type"] == "moved":
            for unit in _units(entry["units"]):
                if unit["id"] == line["id"]:
                    unit.update(change="moved", base=line["base"], head=line["head"])
                    unit.pop("summary", None)
                    problems = model.check("CodeUnit", unit, "unit")
                    if problems:
                        _refuse(entry, problems[0])

    def _group(self, files):
        grouped = {}
        for entry in files:
            if not entry["units"]:
                continue
            path = entry["path"]
            label = next((name for name, patterns in self.groups if any(fnmatch.fnmatchcase(path, p) for p in patterns)),
                         path.split("/")[0] if "/" in path else "Top level")
            grouped.setdefault(label, []).extend(unit["id"] for unit in entry["units"])
        return [{"id": f"g{n}", "label": label, "unitIds": ids} for n, (label, ids) in enumerate(grouped.items(), 1)]

    # ---- the symbol and call index ----

    def index(self, files, cancel=None, budget_s=None):
        """`files` is [{path, text}] -> {path: its definitions (with calls) and imports, or why it is raw}."""
        stop = _Stop(budget_s or self.budget_s, cancel, self._closed)
        worker, absent = self._worker()
        out, request, size = {}, [], 0
        for item in files:
            language = language_of(item["path"])
            if not language:
                reason = "unsupported language"
            elif absent:
                reason = absent
            elif len(item["text"]) > FILE_CHARS:
                reason = "file too large"
            elif size + len(item["text"]) > INPUT_CHARS:
                reason = "size budget"
            else:
                size += len(item["text"])
                request.append({"path": item["path"], "language": language, "text": item["text"]})
                continue
            out[item["path"]] = {"status": "raw", "reason": reason}
        if request:
            def take(line):
                if line["type"] == "index":
                    out[line["path"]] = {key: value for key, value in line.items() if key not in ("type", "path")}

            unfinished = self._run(worker, {"op": "index", "files": request}, stop, take)
            for item in request:
                out.setdefault(item["path"], {"status": "raw",
                                              "reason": unfinished or "the structural worker did not answer"})
        return out

    # ---- the child process ----

    def _worker(self):
        """-> (the worker script, None), or (None, why none can run)."""
        if not (self.node and self.runtime):
            return None, "unavailable: no semantic runtime"
        built, source = (pathlib.Path(self.runtime) / name for name in ("worker.mjs", "worker.ts"))
        worker = next((path for path in (built, source) if path.is_file()), None)
        missing = [str(path) for path, there in ((self.node, pathlib.Path(self.node).is_file()), (built, worker)) if not there]
        if missing:
            return None, f"unavailable: no semantic runtime (missing {', '.join(missing)})"
        return worker, None

    def _run(self, worker, request, stop, take):
        """Run `worker` over `request`, handing each answer line to take(). -> None when it finished, else why not."""
        while not self._slots.acquire(timeout=0.05):
            if stop.why():
                return "cancelled" if stop.why() == "cancelled" else "busy"
        try:
            if stop.why():
                return stop.why()
            request = {**request, "budgetMs": stop.left_ms(), **({"modules": str(self.modules)} if self.modules else {})}
            with tempfile.TemporaryFile() as errors:
                try:
                    proc = subprocess.Popen([str(self.node), str(worker)], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=errors,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except OSError as err:
                    return f"unavailable: the semantic runtime did not start ({self.node}: {err.strerror})"
                with self._lock:
                    self._live.add(proc)
                try:
                    stopped = self._converse(proc, json.dumps(request, ensure_ascii=False).encode(), stop, take)
                finally:
                    proc.kill()
                    proc.wait()
                    with self._lock:
                        self._live.discard(proc)
                if stopped is None:
                    return None
                if stopped:
                    return stopped
                if stop.why():
                    return stop.why()
                errors.seek(0)
                tail = errors.read()[-300:].decode("utf-8", "replace").strip()
                return f"the structural worker failed: {tail or 'it stopped early'}"
        finally:
            self._slots.release()

    def _converse(self, proc, payload, stop, take):
        """-> None once the worker says done, a reason when this side gave up, "" when the worker's output just ended."""
        lines = queue.Queue()

        def feed():
            try:
                proc.stdin.write(payload)
                proc.stdin.close()
            except OSError:
                pass                                        # the worker died; its output ending says so

        def drain():
            total = 0
            try:
                for line in iter(lambda: proc.stdout.readline(OUTPUT_BYTES), b""):
                    total += len(line)
                    if total > OUTPUT_BYTES:
                        lines.put("output budget")
                        return
                    lines.put(line)
            finally:
                lines.put(None)

        threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=drain, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            while True:
                # what the worker has already written is kept, even past the deadline
                try:
                    line = lines.get(timeout=0.05)
                except queue.Empty:
                    if stop.why():
                        return stop.why()
                    continue
                if line is None:
                    return ""
                if isinstance(line, str):
                    return line
                if stop.why() == "cancelled":
                    return "cancelled"
                try:
                    message = json.loads(line)
                    if message["type"] == "done":
                        return None
                    take(message)
                except (ValueError, KeyError, TypeError, RecursionError):
                    return "the structural worker answered something unreadable"
        finally:
            proc.kill()
            for thread in threads:
                thread.join(timeout=2)
            proc.stdout.close()


def _paths(diff):
    """{side: the path to read there} for one raw file; a side the file is not on is left out."""
    sides = {}
    if diff["status"] not in ("added", "untracked"):
        sides["base"] = diff.get("oldPath", diff["path"])
    if diff["status"] != "deleted":
        sides["head"] = diff["path"]
    return sides


def next_answer(reads, path):
    """The answer in read_many's next (path, answer), which must be `path`'s: out of step, one file's text would be
    shown as another's."""
    got_path, got = next(reads)
    if got_path != path:
        raise model.CodeboardError("unavailable", f"the batched read answered '{got_path}' where '{path}' was asked")
    return got


def _sides(reads):
    """{side: what read_many answered} -> ((base text | None, head text | None), None), or (None, why the file stays
    raw)."""
    texts = []
    for side in ("base", "head"):
        got = reads.get(side)
        if got is None:
            texts.append(None)
            continue
        if isinstance(got, model.CodeboardError):
            return None, f"{side} source unavailable: {got.detail}"
        if got["status"] != "ok":
            return None, f"{side} source is {got['status']}"
        if got.get("startLine", 1) > 1 or got.get("endLine", got.get("totalLines", 0)) < got.get("totalLines", 0):
            return None, f"{side} source is incomplete"
        if len(got.get("text", "")) > FILE_CHARS:
            return None, "file too large"
        texts.append(got.get("text", ""))
    return tuple(texts), None


def _refuse(entry, problem):
    entry.update(mode="raw", units=[], reason=f"invalid worker answer: {problem}")


def _units(units):
    for unit in units:
        yield unit
        yield from _units(unit.get("children", []))


def _claimed(units):
    return {hunk for unit in _units(units) for hunk in unit.get("hunks", [])}
