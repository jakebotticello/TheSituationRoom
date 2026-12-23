"""P52-3: pinned source. Reads a project's repository at one revision, a commit or a captured working snapshot, and
never at "whatever is checked out now". The repository and its root come from the caller's project alone.

    source = codeboard_source.Source(boards, project)        # project(ctx) -> (repo name, repository root)
    source.handlers()                                        # source.tree, source.read, source.search, compare.raw
    source.read_many(ctx, rev, paths)                        # source.read of many whole files, for the daemon itself
    source.quote(ctx, sources)                               # the Boards quote seam

A caller names the repository only to be checked against its project's; no call takes a root. Git runs as argv with
no index lock, no fsmonitor program, no external diff or textconv, and no lazy fetch: an object the repository does not
hold is refused, never fetched. A path a caller reads directly is refused by name
when it is a credential file or a room secret (files.check_path), and search results are filtered by the same fence.

compare.raw's hunks are git's own, over temporary copies of the loaded bytes in the room's scratch, with nothing
configured on the box or in a repository applied to them."""
import hashlib
import os
import re
import subprocess
import tempfile
import time
from typing import NamedTuple

from . import codeboard_model as model, config, files, registry, resolve
from .writes import RoomError

TIMEOUT_S = 20
OUTPUT_CAP = 64 * 1024 * 1024
FILE_CAP = 2 * 1024 * 1024
READ_CHUNK = 30                       # read_many's paths per git batch: all at FILE_CAP still fit under OUTPUT_CAP
TREE_CAP = 2000
MATCHES, MATCHES_MAX, MATCH_WIDTH = 200, 1000, 400
DIFF_FILES, DIFF_LINES = 500, 20000
BATCH_BYTES = 8 * 1024 * 1024         # file bytes compare reads in one git batch, or hands one git diff
CONTEXT = 3
GIT = ("git", "--no-pager", "--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false")
DIFF = ("diff", "--no-index", "--no-renames", "--text", "--no-color", "--no-ext-diff", "--no-textconv",
        "--diff-algorithm=myers", "--indent-heuristic", f"-U{CONTEXT}", "--inter-hunk-context=0")
DIFF_SETTINGS = ("-c", f"core.attributesFile={os.devnull}")      # the per-user attributes file is read without any config
HUNK = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
LANGUAGES = {".py": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".ts": "typescript",
             ".tsx": "tsx", ".json": "json", ".html": "html", ".css": "css", ".md": "markdown"}


def refuse(code, detail):
    raise model.CodeboardError(code, detail)


def git(root, *args, stdin=b"", ok=(0,), settings=(), env=None):
    """One argv git in `root` -> stdout bytes. A failure is refused as unavailable, with git's own words. `settings` are
    -c pairs ahead of the command; `env` stands in for the daemon's own environment."""
    try:
        done = subprocess.run([*GIT, *settings, *args], cwd=root, input=stdin, capture_output=True, timeout=TIMEOUT_S,
                              env={**(os.environ if env is None else env), "GIT_OPTIONAL_LOCKS": "0",
                                   "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"})
    except (OSError, subprocess.SubprocessError) as e:
        refuse("unavailable", f"git {args[0]}: {type(e).__name__}")
    if done.returncode not in ok:
        refuse("unavailable", f"git {args[0]} exited {done.returncode}: "
                              f"{done.stderr[-300:].decode('utf-8', 'replace').strip()}")
    if len(done.stdout) > OUTPUT_CAP:
        refuse("unavailable", f"git {args[0]}: output over {OUTPUT_CAP} bytes")
    return done.stdout


def path_form(path):
    """The name of a form a repository path may not take, or None. The contract's path rule lets these through."""
    if path.startswith("-"):
        return "an option-like path"
    if "*" in path or "?" in path:                       # "[" is a real file name (app/[id]/); git gets paths literally
        return "a glob pattern"
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        return "a path holding a control character"
    if any(part.rstrip(" .").casefold() in (".git", "git~1") for part in path.split("/")):
        return "a path into .git"
    return None


def _fence_took(spent, began):
    """Add the time since `began` to the fence's sum in `spent`, a caller's own dict; None: no sum is kept."""
    if spent is not None:
        spent["fence_nested_s"] += time.monotonic() - began


def fence(root, path, roots=None, spent=None):
    """Refuse a path of a refused form, and one that is a credential or a room secret, as written or as its links
    resolve now. Every path a caller or a repository supplies passes here before git or the disk sees it. `roots` is
    files.check_path's; `spent` is _fence_took's."""
    form = path_form(path)
    if form:
        refuse("invalid", f"{path!r} is {form}")
    began = time.monotonic()
    try:
        files.check_path(os.path.join(os.path.abspath(root), path), roots)
    except RoomError as e:
        refuse("forbidden", f"{path!r}: {e}")
    finally:
        _fence_took(spent, began)


def readable(root, path):
    try:
        fence(root, path)
    except model.CodeboardError:
        return False
    return True


def commit_id(root, name):
    """The full commit id `name` resolves to here, or None."""
    out = git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}", ok=(0, 1, 128))
    return out.decode("ascii", "replace").strip() or None


class View(NamedTuple):
    """One revision: a commit, and for a snapshot the entries that differ from it. An entry is {sha256, size} (stored
    content), {size} (over the cap, not stored), {detail} (not captured, and why) or None (deleted)."""
    root: str
    commit: str
    files: dict = {}
    untracked: frozenset = frozenset()
    blob: object = None             # sha256 -> the stored content of an entry


class Loaded(NamedTuple):
    status: str                     # SourceFile's: ok | binary | too_large | deleted | absent
    data: bytes = b""
    detail: str = ""


def _uncaptured(view, path):
    """Whether a snapshot names this path as changed but holds none of it: it is neither there nor deleted."""
    return "detail" in (view.files.get(path) or {})


def _unheld(view, paths):
    """Those of `paths`, all of which git called missing, that the commit's tree does list: the repository does not hold
    their object (a partial clone), which is not an absent file. A submodule's commit is never expected here."""
    if not paths:
        return []
    listed = git(view.root, "ls-tree", "-r", "-t", "-z", "--full-tree", view.commit)     # whole: no argv limit to pass
    held = {name.decode("utf-8", "replace") for meta, _, name in (r.partition(b"\t") for r in listed.split(b"\0") if r)
            if meta.split()[1] != b"commit"}
    return [path for path in paths if path in held]


def _judged(data):
    if b"\0" in data[:8000]:
        return Loaded("binary", data)
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return Loaded("binary", data, "not UTF-8 text")
    return Loaded("ok", data)


def lines_of(loaded):
    """The file's lines, each with its newline when it has one: git's own idea of a line."""
    return re.findall(r"[^\n]*\n|[^\n]+$", loaded.data.decode("utf-8"))


def _bare(line):
    return line.rstrip("\r\n")


def _range(ref):
    return ref["path"], ref["startLine"], ref["endLine"]


def _cited(loaded, ref):
    """-> (the lines `ref` cites in the file `loaded`, without newlines, None), or (None, why they cannot be read)."""
    if loaded.status != "ok":
        return None, f"'{ref['path']}' is {loaded.status} at that revision"
    lines = lines_of(loaded)
    if ref["endLine"] > len(lines):
        return None, f"'{ref['path']}' has {len(lines)} lines, not {ref['endLine']}"
    return [_bare(line) for line in lines[ref["startLine"] - 1:ref["endLine"]]], None


def _file(args, loaded):
    """source.read's answer for the file `loaded` at args' revision and path."""
    path = args["path"]
    out = {"rev": args["rev"], "path": path, "status": loaded.status}
    if loaded.detail:
        out["detail"] = loaded.detail
    if loaded.status != "ok":
        return out
    lines = lines_of(loaded)
    start, end = args.get("startLine", 1), min(args.get("endLine", len(lines)), len(lines))
    if start > max(len(lines), 1) or ("endLine" in args and args["endLine"] < start):
        refuse("invalid", f"'{path}' has {len(lines)} lines; the range asked for is not in it")
    out.update(startLine=start, endLine=end, totalLines=len(lines), text="".join(lines[start - 1:end]))
    language = LANGUAGES.get(os.path.splitext(path)[1].lower())
    return dict(out, language=language) if language else out


def _diff_env(ceiling):
    """git's environment over copies of source bytes, so that nothing configured runs on them or rewrites them: no
    inherited GIT_*, no system or global config, no system attributes, no search for a repository above `ceiling`."""
    kept = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    return dict(kept, GIT_CEILING_DIRECTORIES=ceiling, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                GIT_ATTR_NOSYSTEM="1")


def _patch(pairs):
    """git's unified diff of [(path, old bytes, new bytes)] over copies named a/<n> and b/<n>, in a folder made for this
    run (owner-only) under the room's own scratch and removed on the way out. A repository path never names a file."""
    if not registry.ID.fullmatch(config.PROJECT):
        refuse("unavailable", f"{config.PROJECT!r} is not a room id to keep compare copies under")
    base = os.path.realpath(config.SCRATCH / "codeboard-diff" / config.PROJECT)
    try:
        os.makedirs(base, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="run-", dir=base) as run:
            for side in "ab":
                os.mkdir(os.path.join(run, side))
            for n, (_, old, new) in enumerate(pairs):
                for side, data in (("a", old), ("b", new)):
                    with open(os.path.join(run, side, str(n)), "wb") as copy:
                        copy.write(data)
            return git(run, *DIFF, "a", "b", ok=(0, 1), settings=DIFF_SETTINGS, env=_diff_env(base))
    except OSError as e:
        refuse("unavailable", f"compare copies: {type(e).__name__}")


def hunks(pairs):
    """The unified hunks of [(path, old bytes, new bytes)], one list per pair in their order, with ids that hold while
    the hunk's content and place do. git computes them in its own process, so a long file neither takes minutes nor
    holds the daemon's other threads."""
    found, lines = [[] for _ in pairs], None
    for line in _patch(pairs).split(b"\n"):
        if line.startswith(b"diff --git "):             # no line of a hunk starts so: each begins " ", "-", "+" or "\"
            n, lines = int(line.rsplit(b"/", 1)[1]), None
        elif header := HUNK.match(line):
            lines = []
            found[n].append((tuple(int(count or 1) for count in header.groups()), lines))     # git omits a count of 1
        elif lines is not None and line[:1] in (b" ", b"-", b"+"):
            lines.append(line.decode("utf-8").rstrip("\r\n"))
    for (path, old, new), mine in zip(pairs, found):
        if old != new and not mine:                     # git exits 1 for some failures too
            refuse("unavailable", f"git diff: no hunk for '{path}', whose two sides differ")
    return [[_hunk(path, *one) for one in mine] for (path, _, _), mine in zip(pairs, found)]


def _hunk(path, where, lines):
    ident = hashlib.sha256("\0".join((path, str(where), *lines)).encode("utf-8")).hexdigest()[:16]
    return dict(zip(("oldStart", "oldLines", "newStart", "newLines"), where), id=ident, lines=lines)


def _runs(items, size):
    """`items` in order, cut into lists whose size(item)s come to at most BATCH_BYTES, each holding at least one."""
    run, total = [], 0
    for item in items:
        cost = size(item)
        if run and total + cost > BATCH_BYTES:
            yield run
            run, total = [], 0
        run.append(item)
        total += cost
    if run:
        yield run


def _fill(texts, size, sides):
    """Gives the entries of [(entry, old path, new path)] their hunks in order, one git diff to a run of them by the
    bytes `size` says each holds, until the comparison's DIFF_LINES hunk lines are spent: that entry and every later one
    is tooLarge, and nothing more is read or run. `sides` gives a run's [(path, old bytes, new bytes)]. -> whether they
    ran out."""
    budget = DIFF_LINES
    for run in _runs(texts, size):
        found = hunks(sides(run)) if budget >= 0 else [[]] * len(run)
        for (entry, _, _), mine in zip(run, found):
            budget -= sum(len(one["lines"]) for one in mine)
            if budget < 0:
                entry["tooLarge"] = True
            else:
                entry["hunks"] = mine
    return budget < 0


class Source:
    def __init__(self, boards, project):
        self.boards, self.project = boards, project

    def handlers(self):
        return {"source.tree": self.tree, "source.read": self.read, "source.search": self.search,
                "compare.raw": self.compare}

    # ---- revisions --------------------------------------------------------------------------
    def checkout(self, ctx, repo):
        """The absolute checkout directory of `repo`, which must be the caller's project's repository."""
        name, root = self.project(ctx)
        if repo != name:
            refuse("not_found", f"this project's repository is '{name}', not '{repo}'")
        return os.path.abspath(root)

    def view(self, ctx, rev):
        repo, root = rev["repo"], self.checkout(ctx, rev["repo"])
        if "commit" in rev:
            if commit_id(root, rev["commit"]) is None:
                refuse("not_found", f"commit {rev['commit']} is not in '{repo}'")
            return View(root, rev["commit"])
        manifest = self.boards.snapshot(ctx, rev["snapshot"])["manifest"]
        if commit_id(root, manifest["base"]) is None:
            refuse("not_found", f"snapshot {rev['snapshot']}: its base commit {manifest['base']} is not in '{repo}'")
        return View(root, manifest["base"], manifest["files"], frozenset(manifest["untracked"]), self.boards.blob)

    def load(self, view, paths, refused=None, spent=None):
        """{path: Loaded} at one revision, in two git calls however many paths, and a third when git calls one missing.
        Every path passes the fence. A path refused (by the fence, its stored content, or an object the repository does
        not hold) raises; with `refused`, a dict, its error is put there and the others are still read."""
        out, held = self._find(view, paths, refused, spent)
        out.update(self._read(view, held, held, refused))
        return out

    def _find(self, view, paths, refused=None, spent=None):
        """load() short of the bytes: -> ({path: Loaded} of those with none to read, {path: (size, stored sha256 or
        None, git object id or None)} of the rest). Every path passes the fence here."""
        out, held, wanted = {}, {}, []
        # reading the secret roots costs far more than judging a path by them: once for this call, again for the next
        began = time.monotonic()
        roots = resolve.Roots(None)
        _fence_took(spent, began)
        for path in paths:
            try:
                fence(view.root, path, roots, spent)
                if path not in view.files:
                    wanted.append(path)
                    continue
                entry = view.files[path]
                if entry is None:
                    out[path] = Loaded("deleted")
                elif "sha256" in entry:
                    held[path] = (entry.get("size", FILE_CAP), entry["sha256"], None)
                elif "detail" in entry:
                    out[path] = Loaded("absent", detail=entry["detail"])
                else:
                    out[path] = Loaded("too_large", detail=f"{entry['size']} bytes")
            except model.CodeboardError as err:
                if refused is None:
                    raise
                refused[path] = err
        if not wanted:
            return out, held
        asked = "".join(f"{view.commit}:{path}\n" for path in wanted).encode("utf-8")
        missing = []
        for path, line in zip(wanted, git(view.root, "cat-file", "--batch-check", stdin=asked).split(b"\n")):
            fields = line.decode("utf-8", "replace").split(" ")
            if fields[-1] == "missing":
                out[path] = Loaded("absent")
                missing.append(path)
            elif fields[1] != "blob":
                out[path] = Loaded("absent", detail=f"a {'directory' if fields[1] == 'tree' else 'submodule'}")
            elif int(fields[2]) > FILE_CAP:
                out[path] = Loaded("too_large", detail=f"{fields[2]} bytes")
            else:
                held[path] = (int(fields[2]), None, fields[0])
        for path in _unheld(view, missing):
            del out[path]
            err = model.CodeboardError("unavailable", f"{path!r} at {view.commit}: its object is not in the local "
                                                      "repository, and the room fetches nothing")
            if refused is None:
                raise err
            refused[path] = err
        return out, held

    def _read(self, view, held, paths, refused=None):
        """{path: Loaded} for `paths`, each one _find left in `held`: stored content by its sha256, the rest in one git
        batch by object id. It takes no id from anywhere else, so it reads nothing the fence has not passed."""
        out, blobs = {}, []
        for path in paths:
            _, stored, oid = held[path]
            if stored is None:
                blobs.append((path, oid))
                continue
            try:
                out[path] = _judged(view.blob(stored))
            except model.CodeboardError as err:
                if refused is None:
                    raise
                refused[path] = err
        if blobs:
            stream = git(view.root, "cat-file", "--batch", stdin="".join(f"{oid}\n" for _, oid in blobs).encode())
            at = 0
            for path, _ in blobs:
                end = stream.index(b"\n", at)
                size = int(stream[at:end].rsplit(b" ", 1)[1])
                out[path] = _judged(stream[end + 1:end + 1 + size])
                at = end + 1 + size + 1
        return out

    # ---- source.tree / source.read / source.search -------------------------------------------
    def tree(self, ctx, args, spent=None):
        view = self.view(ctx, args["rev"])
        under = ""
        if "path" in args:
            fence(view.root, args["path"], spent=spent)
            under = args["path"] + "/"
        entries = {}
        listed = git(view.root, "ls-tree", "-z", "-l", view.commit, "--", *((under,) if under else ()))
        for record in listed.split(b"\0"):
            if not record:
                continue
            meta, path = record.decode("utf-8", "replace").split("\t", 1)
            mode, kind, _, size = meta.split()
            kind = "link" if mode == "120000" else "file" if kind == "blob" else "dir"
            entries[path] = {"path": path, "type": kind, **({"size": int(size)} if kind == "file" else {})}
        for path, entry in view.files.items():
            if not path.startswith(under):
                continue
            head, deeper, _ = path[len(under):].partition("/")
            child = under + head
            if deeper:
                if entry is not None:
                    entries.setdefault(child, {"path": child, "type": "dir"})
            elif entry is None:
                entries.pop(child, None)
            else:
                entries[child] = {"path": child, "type": "file", **({"size": entry["size"]} if "size" in entry else {})}
        if under and not entries:
            refuse("not_found", f"no directory '{args['path']}' at that revision")
        ordered = sorted(entries.values(), key=lambda e: (e["type"] != "dir", e["path"]))
        return {"rev": args["rev"], "entries": ordered[:TREE_CAP], "truncated": len(ordered) > TREE_CAP}

    def read(self, ctx, args):
        """The whole file, or exactly the range asked for. A file over the cap is too_large, never partly returned."""
        path = args["path"]
        return _file(args, self.load(self.view(ctx, args["rev"]), [path])[path])

    def read_many(self, ctx, rev, paths, spent=None):
        """Yields (path, answer) in the order of `paths`: read()'s whole-file answer, or the CodeboardError that kept the
        path from being read. Git runs per READ_CHUNK paths, when the first of them is asked for, so a caller that stops
        asking stops the reading. A revision that cannot be viewed is the answer for every path, and a git failure while
        loading is the answer for every path of its chunk."""
        if not paths:
            return
        try:
            view = self.view(ctx, rev)
        except model.CodeboardError as err:
            yield from ((path, err) for path in paths)
            return
        for at in range(0, len(paths), READ_CHUNK):
            chunk, loaded, refused = paths[at:at + READ_CHUNK], {}, {}
            try:
                loaded = self.load(view, chunk, refused, spent)
            except model.CodeboardError as err:
                refused = dict.fromkeys(chunk, err)
            for path in chunk:
                yield path, refused[path] if path in refused else _file({"rev": rev, "path": path}, loaded[path])

    def search(self, ctx, args):
        view = self.view(ctx, args["rev"])
        query, under = args["query"], args.get("path")
        limit = min(args.get("limit", MATCHES), MATCHES_MAX)
        if under:
            fence(view.root, under)
        try:
            pattern = re.compile(query if args.get("regex") else re.escape(query))
        except re.error as e:
            refuse("invalid", f"not a regular expression: {e}")
        found = []
        out = git(view.root, "grep", "-n", "-z", "-I", "--no-color", "--no-textconv",
                  "-P" if args.get("regex") else "-F", "-e", query, view.commit,
                  "--", *((under,) if under else ()), ok=(0, 1))
        for record in out.split(b"\n"):
            if record:
                name, line, text = record.split(b"\0", 2)
                path = name.decode("utf-8", "replace").split(":", 1)[1]
                if path not in view.files:
                    found.append((path, int(line), text.decode("utf-8", "replace")))
        changed = [p for p in view.files if (not under or p == under or p.startswith(under + "/")) and readable(view.root, p)]
        for path, loaded in self.load(view, changed).items():
            if loaded.status == "ok":
                found += [(path, n, _bare(text)) for n, text in enumerate(lines_of(loaded), 1)
                          if pattern.search(text.rstrip("\n"))]        # the line as git grep matches it: CR kept
        allowed = {path: readable(view.root, path) for path in {f[0] for f in found}}
        found = sorted(f for f in found if allowed[f[0]])
        return {"rev": args["rev"], "truncated": len(found) > limit,
                "matches": [{"path": p, "line": n, "text": t[:MATCH_WIDTH]} for p, n, t in found[:limit]]}

    # ---- compare.raw --------------------------------------------------------------------------
    def changed_paths(self, old, new):
        """[(old path, new path)] that may differ between two revisions: git's own renames between the commits, the
        snapshots' entries, and an exact-content move between those."""
        pairs, seen = [], set()
        fields = git(old.root, "diff", "--raw", "-z", "--find-renames", "--no-ext-diff", "--no-textconv",
                     old.commit, new.commit, "--").split(b"\0")
        at = 0
        while at + 1 < len(fields):
            status = fields[at].split()[-1]
            two = status[:1] in (b"R", b"C")
            names = [f.decode("utf-8", "replace") for f in fields[at + 1:at + (3 if two else 2)]]
            pairs.append((names[0], names[-1]))
            seen.update(names)
            at += len(names) + 1
        return pairs + [(p, p) for p in sorted(set(old.files) | set(new.files)) if p not in seen]

    def compare(self, ctx, args):
        old, new = self.view(ctx, args["base"]), self.view(ctx, args["head"])
        if old.root != new.root:
            refuse("invalid", "the two revisions are of different repositories")
        wanted = args.get("paths")
        for path in wanted or ():
            fence(old.root, path)
        pairs, truncated = [], False
        for pair in self.changed_paths(old, new):
            if wanted and not any(name == w or name.startswith(w + "/") for name in pair for w in wanted):
                continue
            if all(readable(old.root, name) for name in pair) and not _uncaptured(old, pair[0]) \
                    and not _uncaptured(new, pair[1]):
                pairs.append(pair)
            else:
                truncated = True            # a withheld or uncaptured file: the comparison says it is partial
        before, old_held = self._find(old, [a for a, _ in pairs])
        after, new_held = self._find(new, [b for _, b in pairs])
        for view, facts, held in ((old, before, old_held), (new, after, new_held)):
            for run in _runs(held, lambda path: held[path][0]):
                for path, loaded in self._read(view, held, run).items():
                    # from here `data` is a digest, b"" for no bytes: all that renames and equality compare
                    facts[path] = loaded._replace(data=hashlib.sha256(loaded.data).digest() if loaded.data else b"")

        def size(text):
            _, a, b = text
            return sum(held[path][0] for held, path in ((old_held, a), (new_held, b)) if path in held)

        def sides(run):
            """[(path, old bytes, new bytes)] of a run _fill diffs, read again by what _find took behind the fence: an
            object id or a stored sha256, neither of which can change."""
            got = []
            for view, held, paths in ((old, old_held, [a for _, a, _ in run]), (new, new_held, [b for _, _, b in run])):
                read = self._read(view, held, [path for path in paths if path in held])
                got.append([read[path].data if path in read else b"" for path in paths])
            return [(b, old_data, new_data) for (_, _, b), old_data, new_data in zip(run, *got)]

        gone = ("absent", "deleted")
        moved = {before[a].data: a for a, b in pairs
                 if a == b and after[b].status in gone and before[a].status in ("ok", "binary") and before[a].data}
        renamed = {b: moved[after[b].data] for a, b in pairs
                   if a == b and before[a].status in gone and after[b].data in moved}
        out, texts = [], []
        for a, b in pairs:
            if a == b and a in renamed.values() and after[b].status in gone:
                continue
            a = renamed.get(b, a)
            left, right = before[a], after[b]
            if left.status in gone and right.status in gone:
                continue
            if left.status == right.status and left.status in ("ok", "binary") and left.data == right.data and a == b:
                continue
            if len(out) == DIFF_FILES:
                truncated = True
                break
            status = ("untracked" if b in new.untracked else "added") if left.status in gone else \
                "deleted" if right.status in gone else "renamed" if a != b else "modified"
            binary = "binary" in (left.status, right.status)
            large = "too_large" in (left.status, right.status)
            entry = {"path": b, "status": status, "binary": binary, "tooLarge": large, "hunks": []}
            if a != b:
                entry["oldPath"] = a
            out.append(entry)
            if not binary and not large:
                texts.append((entry, a, b))                           # an absent or deleted side holds no bytes
        truncated = _fill(texts, size, sides) or truncated
        return {"base": args["base"], "head": args["head"], "files": out, "truncated": truncated}

    # ---- source anchors -----------------------------------------------------------------------
    def span(self, view, ref):
        """-> (the referenced lines without newlines, None), or (None, why they cannot be read)."""
        return _cited(self.load(view, [ref["path"]])[ref["path"]], ref)

    def _spans(self, view, refs):
        """span() of every ref at one revision, with git run per READ_CHUNK paths and not per ref: -> {(path, start,
        end): its answer, or the CodeboardError that refuses its path}."""
        asked = {}
        for ref in refs:
            asked.setdefault(ref["path"], []).append(ref)
        paths, out = list(asked), {}
        for at in range(0, len(paths), READ_CHUNK):
            chunk, refused = paths[at:at + READ_CHUNK], {}
            loaded = self.load(view, chunk, refused)
            for path in chunk:
                for ref in asked[path]:
                    out[_range(ref)] = refused[path] if path in refused else _cited(loaded[path], ref)
        return out

    def quote(self, ctx, sources):
        """ReceiptQuotes read back from each reference's pin. A reference its author wrote must resolve, and any quote
        it asserts must be what is there. A repinned one whose revision opens but whose lines can't be read there, or
        no longer say its quote, is left unquoted: the retarget report names it. A revision or a path that is itself
        refused still raises, at the first reference in order that meets it."""
        out, spans = [], {}                                       # by pin: what its references' lines are
        for source in sources:
            ref, owner, pin = source["ref"], source["owner"], tuple(sorted(source["pin"].items()))
            if pin not in spans:
                spans[pin] = self._spans(self.view(ctx, source["pin"]),
                                         [s["ref"] for s in sources if tuple(sorted(s["pin"].items())) == pin])
            found = spans[pin][_range(ref)]
            if isinstance(found, model.CodeboardError):
                raise found
            lines, why = found
            if lines is not None:
                read = {"first": lines[0], "last": lines[-1]}
                if "quote" in ref and ref["quote"] != read:
                    lines, why = None, f"'{ref['path']}': the quote given is not what lines {ref['startLine']}-" \
                                       f"{ref['endLine']} say"
            if lines is None:
                if source["repinned"]:
                    continue
                refuse("invalid", f"block '{owner}': {why}")
            out.append({"owner": owner, "ref": ref, "pin": source["pin"], **read})
        return out
