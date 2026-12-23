"""P54-39: a landed builder worktree removes itself (design: _scratch/engi8/p54-39/design.md r4).

    reap(repo, execute=..., limit=...)      one pass over the project repo's own worktrees -> a report dict
    Reaper(...).pass_()                     the daemon's poller: reap when main moved, and every PERIOD_S regardless
    python -m room.worktree_reap [--execute] [--max N] [--tree NAME]     the Desk's sweep; a dry run unless --execute

A tree is LANDED when every path it changed (committed since the merge base, dirty or untracked) holds, in each of HEAD, the index and the
working tree, either its merge-base state or a blob that path took in the first-parent history of base..main (the working file only
a blob of that history), or is absent and absent from current main. One path that is not removes nothing: the whole tree stays. A
tree with no changed path carries no evidence of a landing and stays until the Desk names it (--tree). Never touched: the main
checkout, a tree any chair is bound to (the Desk unbinds a tree it has landed, once the chair has finished and no writer or test
runs in it), a tree whose binding cannot be verified, a `.keep` file's tree, a locked tree, a tree outside the worktrees root, a tree with an assume-unchanged or skip-worktree path.

A removal runs under steward_gitops._LOCK and worktrees.FENCE from the final check through the binding drop, so no bind or Steward
git op lands between them. The CLI holds those locks in its own process only and never writes the bindings file; a removed tree's
stale key is ignored by the live listing.
"""
import argparse
import contextlib
import json
import os
import stat
import subprocess
import sys
import time

from . import config, resolve, steward_gitops, worktrees

MAIN = "main"
EVENT = "worktree_reaped"
SUMMARY = "worktree_reap_run"
CHUNK = 150                     # paths per git call: the Windows command line stops at 32 K
TIMEOUT_S = 120
POLL_S = 30.0                   # how often the daemon looks at main
LIMIT = 10                      # removals per daemon pass: a mistake costs this many trees, not the folder
PERIOD_S = 15 * 60              # a chair going idle moves nothing in main, so the pass also runs on the clock
KEEP_MARKER = ".keep"
ZERO = "0" * 40
DETAIL = 10                     # kept trees named in a report


class ReapError(Exception):
    """A read or a removal that failed. The run stops: nothing further is removed."""


def run_git(cwd, *args):
    """git in `cwd`, text out (NUL separators kept). ReapError on a non-zero exit, a timeout or a git that will not start."""
    env = {**steward_gitops._env(), "GIT_LITERAL_PATHSPECS": "1", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        done = subprocess.run(["git", "--no-pager", "-C", str(cwd), *args], capture_output=True, env=env, timeout=TIMEOUT_S,
                              stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise ReapError(f"git {args[0]}: {type(e).__name__}") from None
    if done.returncode:
        raise ReapError(f"git {args[0]} exited {done.returncode}: {done.stderr.decode('utf-8', 'replace').strip()[-160:]}")
    return done.stdout.decode("utf-8", "replace")


def listing(text):
    """`git worktree list --porcelain -z` -> [{path, head, branch, flags}] in git's order (the main checkout first)."""
    rows, cur = [], None
    for field in text.split("\0") + [""]:
        if not field:
            if cur:
                rows.append(cur)
            cur = None
            continue
        key, _, val = field.partition(" ")
        if key == "worktree":
            cur = {"path": val, "head": "", "branch": "", "flags": []}
        elif cur is None:
            continue
        elif key == "HEAD":
            cur["head"] = val
        elif key == "branch":
            cur["branch"] = val.removeprefix("refs/heads/")
        elif key in ("locked", "prunable", "bare"):
            cur["flags"].append(key)
    return rows


def _chunks(items):
    for i in range(0, len(items), CHUNK):
        yield items[i:i + CHUNK]


def changed_paths(tree, base, git):
    """-> (paths, unmerged): every path the tree differs on, committed since `base`, dirty or untracked (ignored files are caches,
    not work). A rename is a delete plus an add. `unmerged` is True when the index holds a conflict."""
    paths = {p for p in git(tree, "diff", "--name-only", "-z", "--no-renames", base, "HEAD").split("\0") if p}
    parts, unmerged = git(tree, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all").split("\0"), False
    for part in parts:
        if len(part) > 3:
            paths.add(part[3:])
            unmerged = unmerged or "U" in part[:2] or part[:2] in ("AA", "DD")
    return sorted(paths), unmerged


def tree_state(tree, path):
    """"file", None (absent), "link" or "other" (a folder or a submodule) for `path` as the tree holds it now."""
    try:
        mode = os.lstat(os.path.join(tree, path)).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None                                        # only these prove absence: any other read failure keeps the tree
    except OSError:
        return "other"
    if stat.S_ISLNK(mode):
        return "link"
    return "file" if stat.S_ISREG(mode) else "other"


def hash_files(tree, files, git):
    """The blob id git would store for each file, in order (the tree's own filters apply, as at `git add`)."""
    out = []
    for chunk in _chunks(files):
        shas = [s for s in git(tree, "hash-object", "--", *chunk).split("\n") if s]
        if len(shas) != len(chunk):
            raise ReapError("git hash-object answered a different count than it was asked")
        out += shas
    return out


def stored_blobs(tree, rev, paths, git):
    """{path: blob} for the paths `rev` (a commit, or "" for the index) holds; a path it does not hold is left out."""
    out = {}
    for chunk in _chunks(paths):
        text = git(tree, "ls-files", "-s", "-z", "--", *chunk) if not rev else git(tree, "ls-tree", "-r", "-z", rev, "--", *chunk)
        for entry in text.split("\0"):
            meta, _, path = entry.partition("\t")
            fields = meta.split()
            if path and len(fields) >= 3:
                out[path] = fields[1] if not rev else fields[2]            # ls-files: mode blob stage; ls-tree: mode type blob
    return out


def hidden_paths(tree, git):
    """The tracked paths git is told not to look at (assume-unchanged, skip-worktree): `status` never shows an edit to one."""
    return [e[2:] for e in git(tree, "ls-files", "-v", "-z").split("\0") if e and (e[0].islower() or e[0] == "S")]


def main_history(repo, base, paths, git):
    """{path: {blob}}: every blob each path took in the first-parent history of base..main (what main itself held), one batched log.
    A deletion adds nothing."""
    out = {}
    for chunk in _chunks(paths):
        parts = git(repo, "log", f"{base}..{MAIN}", "--first-parent", "--raw", "--no-abbrev", "--no-renames", "-m", "--format=", "-z",
                    "--", *chunk).split("\0")
        for i, meta in enumerate(parts[:-1]):
            if meta.startswith(":") and parts[i + 1]:
                fields = meta[1:].split()                  # old mode, new mode, old blob, new blob, status
                if len(fields) >= 5 and fields[3] != ZERO:
                    out.setdefault(parts[i + 1], set()).add(fields[3])
    return out


def main_has(repo, paths, git):
    """The subset of `paths` current main's tree holds."""
    held = set()
    for chunk in _chunks(paths):
        held.update(p for p in git(repo, "ls-tree", "-r", "-z", "--name-only", MAIN, "--", *chunk).split("\0") if p)
    return held


def judge(repo, tree, git):
    """-> (kind, category, detail, n): "landed", "empty" (no changed path) or "kept" with the first reason; n = paths judged."""
    base = git(tree, "merge-base", MAIN, "HEAD").strip()
    paths, unmerged = changed_paths(tree, base, git)
    if unmerged:
        return "kept", "unmerged paths", "", len(paths)
    hidden = hidden_paths(tree, git)
    if hidden:
        return "kept", "a path git is told not to watch", hidden[0], len(paths)
    if not paths:
        return "empty", "no work recorded", "", 0
    state = {p: tree_state(tree, p) for p in paths}
    odd = [p for p, s in state.items() if s in ("link", "other")]
    if odd:
        return "kept", "a link or folder", odd[0], len(paths)
    files, gone = [p for p in paths if state[p] == "file"], [p for p in paths if state[p] is None]
    blobs = dict(zip(files, hash_files(tree, files, git)))
    history, present = main_history(repo, base, paths, git), main_has(repo, paths, git)
    for p in files:
        if blobs[p] not in history.get(p, ()):
            return "kept", "bytes not in main", p, len(paths)
    for p in gone:
        if p in present:
            return "kept", "deleted here, still in main", p, len(paths)
    start, head, index = stored_blobs(tree, base, paths, git), stored_blobs(tree, "HEAD", paths, git), stored_blobs(tree, "", paths, git)
    for p in paths:                                            # the commit and the index too: the branch is deleted with the tree
        for label, held in (("HEAD", head), ("index", index)):
            got = held.get(p)
            if got != start.get(p) and (p in present if got is None else got not in history.get(p, ())):
                return "kept", f"{label} holds bytes not in main", p, len(paths)
    return "landed", "", "", len(paths)


def tree_bytes(path):
    total = 0
    for root, _, files in os.walk(path):                  # a link is not followed
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def _name(w):
    return os.path.basename(w["path"].rstrip("/\\"))


def direct_child(path, root):
    """Whether `path` is a link-free direct child of the worktrees root (the test worktrees._dirs applies to distro trees)."""
    forms = resolve.same_forms(path)
    return bool(forms) and forms[0] == forms[1] and forms[1].rpartition("/")[0] == root


@contextlib.contextmanager
def _hold():
    with steward_gitops._LOCK:
        with worktrees._fenced():
            yield


def reap(repo, *, execute=False, limit=LIMIT, only=None, owners=None, busy=None, git=run_git, root=None, fence=_hold,
         drop=None, record=None):
    """One pass. `owners()` -> {binding key: chair}; `busy(chair)` -> why a bound chair's tree stays (default: bound_busy, any binding);
    `only` names one tree (the Desk's release: it also frees a tree with no changed path, but not a bound one). A dry run removes
    nothing and lists what it would. -> {dry_run, main, trees, removed, would_remove, kept: {reason: n}, kept_detail, unregistered, failed}."""
    owners = owners or (lambda: {})
    busy = busy or bound_busy
    drop = drop or worktrees.drop
    report = {"dry_run": not execute, "main": None, "trees": 0, "removed": [], "would_remove": [], "kept": {}, "kept_detail": [],
              "unregistered": 0, "failed": None}

    def keep(name, category, detail=""):
        report["kept"][category] = report["kept"].get(category, 0) + 1
        if len(report["kept_detail"]) < DETAIL:
            report["kept_detail"].append([name, f"{category}: {detail}" if detail else category])

    try:
        root = root or worktrees.root()
        rows = listing(git(repo, "worktree", "list", "--porcelain", "-z"))
        report["main"] = git(repo, "rev-parse", MAIN).strip()
        main_dir, bound, candidates = resolve.real(str(repo)), owners(), []
        report["trees"] = max(0, len(rows) - 1)
        names = {_name(r) for r in rows}
        try:
            report["unregistered"] = sum(1 for e in os.scandir(root) if e.is_dir(follow_symlinks=False) and e.name not in names)
        except OSError:
            pass
        for w in rows:
            path, name = w["path"], _name(w)
            if resolve.real(path) == main_dir or (only and name != only):
                continue
            chair = bound.get(worktrees.key_of(path))
            why = _why(chair, busy)
            if not direct_child(path, root):
                keep(name, "not a link-free direct child of the worktrees root")
            elif "locked" in w["flags"] or "prunable" in w["flags"]:
                keep(name, "locked or prunable")
            elif os.path.lexists(os.path.join(path, KEEP_MARKER)):
                keep(name, "has a .keep marker")
            elif why:
                keep(name, "chair busy", why)
            elif resolve.real(git(path, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()) != resolve.real(os.path.join(repo, ".git")):
                keep(name, "another repo's tree")
            else:
                kind, category, detail, n = judge(repo, path, git)
                if kind == "landed" or (kind == "empty" and only):
                    candidates.append((w, n))
                else:
                    keep(name, category, detail)
        if not execute:
            report["would_remove"] = [_name(w) for w, _ in candidates[:limit]]
            return report
        for w, _ in candidates[:limit]:
            receipt = _remove(repo, w, report, git=git, fence=fence, owners=owners, busy=busy, only=only, drop=drop, keep=keep, root=root)
            if receipt:
                report["removed"].append(receipt)
                if record:
                    record(EVENT, receipt)
            if report["failed"]:                       # a branch that would not go: the tree is gone and receipted, nothing further is removed
                break
    except (ReapError, worktrees.WorktreeError, OSError) as e:
        report["failed"] = f"{type(e).__name__}: {e}"[:300]
    return report


def bound_busy(chair):
    """The default chair rule: a bound tree is a chair's, and stays. The Desk unbinds a tree it has landed, which is what frees it; `only`
    (the Desk's release of one named tree) does not skip it."""
    return "its binding cannot be verified" if chair == worktrees.UNVERIFIED else f"bound to {chair}; the Desk unbinds a landed tree"


def _why(chair, busy):
    """Why a bound chair's tree stays, or "" for an unbound tree."""
    return busy(chair) if chair else ""


def _identity(repo, tree, git):
    """(tip, branch, main) as the tree and the repo hold them now; branch is "" for a detached HEAD."""
    return (git(tree, "rev-parse", "HEAD").strip(), git(tree, "branch", "--show-current").strip(), git(repo, "rev-parse", MAIN).strip())


def _remove(repo, w, report, *, git, fence, owners, busy, only, drop, keep, root):
    """The final check and the removal of one tree, under the locks. -> its receipt, or None when the re-check kept it."""
    path, name = w["path"], _name(w)
    with fence():
        key = worktrees.key_of(path)
        chair = owners().get(key)
        why = _why(chair, busy)
        if why:
            keep(name, "chair busy", why)
            return None
        if not direct_child(path, root) or os.path.lexists(os.path.join(path, KEEP_MARKER)):
            keep(name, "no longer eligible", "a .keep marker or a path outside the worktrees root")
            return None
        before = _identity(repo, path, git)
        kind, category, detail, n = judge(repo, path, git)
        if not (kind == "landed" or (kind == "empty" and only)):
            keep(name, category, detail)
            return None
        size = tree_bytes(path)
        if _identity(repo, path, git) != before:               # the judgment above was of a tree that has moved on
            keep(name, "changed under the check")
            return None
        tip, branch, main = before
        git(repo, "worktree", "remove", "--force", path)
        receipt = {"tree": name, "path": path, "chair": chair, "branch": branch, "tip": tip, "main": main, "paths": n, "bytes": size,
                   "binding_dropped": False, "branch_deleted": False}
        problems = []
        try:
            receipt["binding_dropped"] = drop(key)
        except (worktrees.WorktreeError, OSError) as e:       # the tree is gone either way: the receipt must still be made
            problems.append(f"its binding stays: {e}")
        if branch and branch != MAIN:
            try:
                git(repo, "branch", "-D", branch)
                receipt["branch_deleted"] = True
            except ReapError as e:
                problems.append(f"its branch stays: {e}")
        if problems:
            report["failed"] = f"{name}: the tree is gone, {'; '.join(problems)}"[:300]
        return receipt


class Reaper:
    """The daemon's pass (a runtime poller): reap when main moved, and every PERIOD_S regardless. A failed run is raised, and raised
    again each cycle until a run succeeds, so the poller's error stays on the cockpit rather than clearing 30 s later."""

    def __init__(self, repo, *, owners, record, ready=lambda: True, git=run_git, now=time.monotonic):
        self.repo, self.owners, self.record, self.ready, self.git, self.now = str(repo), owners, record, ready, git, now
        self._mark, self._at, self._failed = None, None, None

    def _main_mark(self):
        marks = []
        for rel in ("logs/HEAD", "logs/refs/heads/main"):
            try:
                marks.append(os.stat(os.path.join(self.repo, ".git", *rel.split("/"))).st_mtime_ns)
            except OSError:
                marks.append(None)
        return tuple(marks)

    def pass_(self):
        if not self.ready():                 # not before the boot has settled
            return None
        mark, now = self._main_mark(), self.now()
        if mark == self._mark and self._at is not None and now - self._at < PERIOD_S:
            if self._failed:
                raise ReapError(self._failed)
            return None
        self._mark, self._at = mark, now
        report = reap(self.repo, execute=True, limit=LIMIT, owners=self.owners, git=self.git, record=self.record)
        self._failed = report["failed"]
        if report["removed"] or report["failed"]:
            self.record(SUMMARY, {k: report[k] for k in ("main", "trees", "kept", "kept_detail", "unregistered", "failed")}
                        | {"removed": [r["tree"] for r in report["removed"]]})
        if self._failed:
            raise ReapError(self._failed)
        return report


def _count(text):
    n = int(text)
    if n < 0:
        raise argparse.ArgumentTypeError(f"{text} is negative: a cap below zero would slice the candidates from the far end")
    return n


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m room.worktree_reap", description=__doc__.split("\n")[0])
    parser.add_argument("--execute", action="store_true", help="really remove (the default is a dry run that lists what would go)")
    parser.add_argument("--max", type=_count, default=LIMIT, help=f"trees removed per run (default {LIMIT})")
    parser.add_argument("--tree", metavar="NAME", help="judge this one tree only; it also frees a tree with no changed path (never a bound one)")
    args = parser.parse_args(argv)
    repo = str(config.PROJECT_DIR)
    report = reap(repo, execute=args.execute, limit=args.max, only=args.tree,
                  owners=lambda: worktrees.bound_by_key(repo, strict=True, unverified=True), drop=lambda key: False)   # never writes the bindings file
    print(json.dumps(report, sort_keys=True))
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
