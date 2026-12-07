"""The Project map's file tree and git views (oc#58, oc#62, P6-4), read from git on every request. Read-only.

    projectmap.view("tree", repo) -> {"files": [{"path", "mark"}], "count", "changed", "errors": [str]}
    projectmap.view("git", repo)  -> {"worktrees": [{"path", "branch", "detached", "flags", "head",
                                                   "subject", "time"}], "graph": str, "errors": [str]}
    projectmap.view("diff", repo, worktree) -> one worktree's `diff HEAD` by file and hunk, with the added lines a
                                               comment can anchor on (see _diffview)

tree: tracked plus untracked-not-ignored files (`ls-files --cached --others --exclude-standard`), each marked with its
`status --porcelain=v1` code ("M", "??", "R", ...; "" when clean). It reads git, not the disk, because a walk would pull
in _scratch's worktrees. git: every worktree (`worktree list --porcelain`) with its head's subject and commit time,
newest first after this repo's own checkout, plus git's own `log --graph` over HEAD and the local branches.

Path-bearing output is NUL-delimited (-z), so a space or a rename can't shift the tree/status join. BUDGET seconds is
ONE budget for the whole request, not per call, and each call's stdout is capped at CAP bytes. A git call that fails,
runs out of budget or overflows is named in `errors` and the rest of the view still returns, so a broken read never
looks like a clean repo. The server resolves the selected project's repo before calling this module.
"""
import hashlib
import os
import pathlib
import re
import subprocess
import tempfile
import threading
import time

VIEWS = ("tree", "git", "diff")
BUDGET = 15.0
CAP = 4 * 1024 * 1024
GRAPH_N = 60
SUBJECT_W = 120
MAX_FILES = 200
MAX_LINES = 4000                       # diff lines returned; the rest is named as truncated


class GitError(Exception):
    pass


class _Git:
    """argv git (never a shell) in one repo, all calls sharing one deadline."""

    def __init__(self, repo, deadline=None):
        self.repo = str(repo)
        self.deadline = deadline or time.monotonic() + BUDGET

    def __call__(self, *args):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise GitError(f"git {args[0]}: the {BUDGET:g} s request budget ran out before it started")
        fired = []
        with tempfile.TemporaryFile() as err:             # a file, not a pipe: a chatty stderr can't stall stdout
            try:
                proc = subprocess.Popen(["git", "--no-pager", *args], cwd=self.repo, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=err,
                                        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})   # status must not write the index
            except OSError as e:
                raise GitError(f"git {args[0]}: {e}")
            timer = threading.Timer(left, lambda: (fired.append(1), proc.kill()))
            timer.start()
            try:
                with proc:
                    out = proc.stdout.read(CAP + 1)
                    if len(out) > CAP:
                        proc.kill()
            finally:
                timer.cancel()
            if fired:
                raise GitError(f"git {args[0]}: killed at the {BUDGET:g} s request budget")
            if len(out) > CAP:
                raise GitError(f"git {args[0]}: output over {CAP} bytes, not read")
            if proc.returncode:
                err.seek(0)
                tail = err.read()[-400:].decode("utf-8", "replace").strip()
                raise GitError(f"git {args[0]} exited {proc.returncode}: {tail}")
        return out.decode("utf-8", "replace")


def _status(text):
    """`status --porcelain=v1 -z` -> {path: code}. A rename or copy carries its source path in the next field."""
    marks, fields, i = {}, text.split("\0"), 0
    while i < len(fields):
        f = fields[i]
        i += 1
        if len(f) < 4:
            continue
        xy = f[:2]
        marks[f[3:]] = xy.strip() if xy != "??" else "??"
        if "R" in xy or "C" in xy:
            i += 1
    return marks


def _tree(git):
    errors, paths, marks = [], [], {}
    try:
        paths = [p for p in git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0") if p]
    except GitError as e:
        errors.append(str(e))
    try:
        marks = _status(git("status", "--porcelain=v1", "-z", "--untracked-files=all"))
    except GitError as e:
        errors.append(str(e))
    files = [{"path": p, "mark": marks.get(p, "")} for p in sorted(set(paths) | set(marks))]  # a staged delete is only in status
    return {"files": files, "count": len(files), "changed": sum(1 for f in files if f["mark"]), "errors": errors}


def _rel(path, repo):
    try:
        return pathlib.Path(path).resolve().relative_to(repo.resolve()).as_posix()
    except (OSError, ValueError):
        return path


def _worktrees(text, repo):
    rows, cur = [], None
    for field in text.split("\0") + [""]:
        if not field:                                     # a blank field ends one worktree's record
            if cur:
                rows.append(cur)
            cur = None
            continue
        key, _, val = field.partition(" ")
        if key == "worktree":
            cur = {"path": _rel(val, repo), "branch": "", "detached": False, "flags": [], "head": "",
                   "subject": "", "time": None}
        elif cur is None:
            continue
        elif key == "HEAD":
            cur["head"] = val
        elif key == "branch":
            cur["branch"] = val.removeprefix("refs/heads/")
        elif key == "detached":
            cur["detached"] = True
        elif key in ("bare", "locked", "prunable"):
            cur["flags"].append(key)
    return rows


def _gitview(git, repo):
    errors, rows, graph = [], [], ""
    try:
        rows = _worktrees(git("worktree", "list", "--porcelain", "-z"), repo)
    except GitError as e:
        errors.append(str(e))
    heads = sorted({r["head"] for r in rows if r["head"]})
    if heads:
        try:
            info = {}
            for rec in git("log", "--no-walk=unsorted", "-z", "--format=%H%x1f%ct%x1f%s", *heads).split("\0"):
                sha, ct, subject = (rec.split("\x1f", 2) + ["", ""])[:3]
                info[sha.strip()] = {"subject": subject, "time": int(ct) if ct.isdigit() else None}
            for r in rows:
                r.update(info.get(r["head"], {}))
        except GitError as e:
            errors.append(str(e))
    rows.sort(key=lambda r: (r["path"] != ".", -(r["time"] or 0)))
    try:
        graph = git("log", "--graph", f"--format=%h%d %<({SUBJECT_W},trunc)%s", "--decorate=short", "--date-order",
                    "--color=never", f"-n{GRAPH_N}", "HEAD", "--branches")    # subjects here run to 2000+ chars
    except GitError as e:
        errors.append(str(e))
    return {"worktrees": rows, "graph": graph, "errors": errors}


def dirs(repo, git=None):
    """{path as the git view's rows name it ("." is this checkout): its absolute directory}, from a fresh
    `worktree list`. GitError when git cannot say."""
    text = (git or _Git(repo))("worktree", "list", "--porcelain", "-z")
    return {_rel(f.partition(" ")[2], pathlib.Path(repo)): pathlib.Path(f.partition(" ")[2])
            for f in text.split("\0") if f.startswith("worktree ")}


def locate(repo, worktree, git=None):
    """The absolute directory of `worktree`. ValueError when it is not one of the repo's worktrees."""
    found = dirs(repo, git)
    if not isinstance(worktree, str) or worktree not in found:
        raise ValueError(f"{worktree!r} is not a worktree of this repo")
    return found[worktree]


_UNQUOTE = re.compile(rb'\\([0-7]{3}|.)', re.S)
_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}


def _gitpath(name):
    """A path from a diff's ---/+++ or Binary line, minus its "a/" or "b/" prefix, as the real filename. Git C-quotes a
    name holding a quote, a backslash, a control character or non-ASCII ("\\303\\251" is one UTF-8 byte), and follows an
    unquoted name that holds a space with a tab."""
    if not name.startswith('"'):
        return name.rstrip("\t")[2:]
    raw = name.rstrip("\t")[1:-1].encode("utf-8", "surrogateescape")
    fixed = _UNQUOTE.sub(lambda m: bytes([int(m[1], 8)]) if len(m[1]) == 3 else _ESCAPES.get(m[1], m[1]), raw)
    return fixed.decode("utf-8", "replace")[2:]


def _diff_files(text):
    """`git diff HEAD --no-renames` -> ([{"path", "binary", "hunks": [{"header", "lines": [{"k", "n", "t"}]}]}], truncated).
    k is "+" (n = its line in the new file), " " (context, n likewise) or "-" (n None: it has no line in the new file)."""
    files, cur, hunk, new, used = [], None, None, 0, 0
    for raw in text.split("\n"):
        if raw.startswith("diff --git "):
            if len(files) >= MAX_FILES:
                return files, True
            cur, hunk = {"path": "", "binary": False, "hunks": []}, None
            files.append(cur)
        elif cur is None:
            continue
        elif hunk is None and raw.startswith("--- "):
            if raw != "--- /dev/null":
                cur["path"] = _gitpath(raw[4:])              # "--- a/<path>": a deleted file's only name
        elif hunk is None and raw.startswith("+++ "):
            if raw != "+++ /dev/null":
                cur["path"] = _gitpath(raw[4:])
        elif raw.startswith("Binary files "):
            cur["binary"] = True
            cur["path"] = cur["path"] or _gitpath(raw.removesuffix(" differ").rsplit(" and ", 1)[-1])
        elif raw.startswith("@@ "):
            new = int(raw.split("+", 1)[1].split(",", 1)[0].split(" ", 1)[0])
            hunk = {"header": raw, "lines": []}
            cur["hunks"].append(hunk)
        elif hunk is not None and raw[:1] in ("+", " ", "-"):
            if used >= MAX_LINES:
                return files, True
            used += 1
            kind = raw[0]
            hunk["lines"].append({"k": kind, "n": new if kind != "-" else None, "t": raw[1:]})
            new += kind != "-"
    return files, False


def _diffview(repo, worktree):
    git = _Git(repo)
    where = locate(repo, worktree, git)
    wgit = _Git(where, git.deadline)                         # one budget for the whole request
    out = {"worktree": worktree, "snapshot": "", "files": [], "untracked_omitted": 0, "truncated": False, "errors": []}
    try:
        text = wgit("diff", "HEAD", "--no-color", "--no-ext-diff", "--no-renames", "-U3")
        out["snapshot"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        out["files"], out["truncated"] = _diff_files(text)
    except GitError as e:
        out["errors"].append(str(e))
    try:
        out["untracked_omitted"] = len([p for p in wgit("ls-files", "-z", "--others", "--exclude-standard").split("\0") if p])
    except GitError as e:
        out["errors"].append(str(e))
    return out


def added(diff):
    """The lines a comment can anchor on, from a diff view: {(path, new line number): text}, added lines only."""
    return {(f["path"], l["n"]): l["t"] for f in diff["files"] for h in f["hunks"] for l in h["lines"] if l["k"] == "+"}


class _Flight:
    def __init__(self):
        self.done, self.out, self.err = threading.Event(), None, None


_flights, _flights_lock = {}, threading.Lock()


def view(name, repo, worktree=None):
    """One Project map view, read now. A name outside VIEWS is a ValueError, which the server answers as a 400; so is a
    `worktree` (the diff view's, required there) that is not one of the repo's. Single-flight (oc#91, oc#156): a read
    asked while the same (view, repo, worktree) is being read waits for that read and shares its answer, so repeated
    Redraws, pop-outs and a second window cost one set of git reads. Each caller gets its own top-level dict."""
    if name not in VIEWS:
        raise ValueError(f"view must be one of {', '.join(VIEWS)}, got {name!r}")
    key = (name, str(repo), worktree)
    with _flights_lock:
        flight = _flights.get(key)
        leader = flight is None
        if leader:
            flight = _flights[key] = _Flight()
    if leader:
        try:
            flight.out = _read(name, repo, worktree)
        except BaseException as e:
            flight.err = e
        finally:
            with _flights_lock:
                del _flights[key]
            flight.done.set()
    else:
        flight.done.wait()
    if flight.err is not None:
        raise flight.err
    return dict(flight.out)


def _read(name, repo, worktree):
    repo = pathlib.Path(repo)
    if name == "diff":
        try:
            return _diffview(repo, worktree)
        except GitError as e:
            raise ValueError(f"cannot list the repo's worktrees: {e}")
    if worktree is not None:
        raise ValueError(f"worktree belongs to the diff view, not {name}")
    git = _Git(repo)
    return _tree(git) if name == "tree" else _gitview(git, repo)
