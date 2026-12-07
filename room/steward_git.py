"""orch#144 S7a: this room's own git state, read for the Steward (the `git` read kind of steward_export).

    out = steward_git.view(repo, bound=None, git=None, only=None)

Read-only: `worktree list`, `status` and `for-each-ref` through projectmap._Git (argv, never a shell, GIT_OPTIONAL_LOCKS=0 so a read never
writes the index), each under the one deadline taken at the start (the bindings read inside worktrees.bound takes its own). It names only the
repo's own worktrees, as the Project map's git view names them; a caller's `only` is matched against those names, never used as a path. It serves exactly the fields the S7b per-op `expect` contract compares (design r5, section 2): full oids, a capped dirty
inventory with its truncation flag, and a digest of the whole inventory. Names and status codes only: never a diff or file content.
"""
import hashlib
import pathlib
import time

from . import projectmap, worktrees

INVENTORY_CAP = 200
WORKTREE_CAP = 30
BRANCH_CAP = 100
MAIN = "main"


def _digest(lines):
    return hashlib.sha256("\0".join(lines).encode("utf-8")).hexdigest()      # NUL cannot be in a path, so two inventories never share a digest


def _inventory(marks):
    """-> (the first INVENTORY_CAP entries, truncated, sha256 over the WHOLE sorted inventory). A truncated list still carries the true digest."""
    entries = sorted(marks.items())
    return ([{"path": path, "xy": xy} for path, xy in entries[:INVENTORY_CAP]], len(entries) > INVENTORY_CAP,
            _digest([f"{xy} {path}" for path, xy in entries]))


def _worktree(row, where, bound, git_for, errors, status=True):
    """One worktree's record: the git view's row plus its dirty inventory and its bound chair (None when unbound). `status` False leaves the
    dirty fields out, the same as a failed status does."""
    out = {"path": row["path"], "branch": row["branch"], "head": row["head"], "detached": row["detached"], "flags": row["flags"],
           "bound_chair": bound.get(row["path"])}
    if not status:
        return out
    try:
        marks = projectmap._status(git_for(where)("status", "--porcelain=v1", "-z", "--untracked-files=all"))
    except projectmap.GitError as e:
        errors.append(f"{row['path']}: {e}")
        return out
    out["dirty_count"] = len(marks)
    out["inventory"], out["inventory_truncated"], out["inventory_sha"] = _inventory(marks)
    return out


def view(repo, bound=None, git=None, only=None):
    """-> {main_tip, prunable_sha, worktrees: [...], branches: [...], branches_truncated, errors: [...]} for `repo`. `bound`: {worktree path:
    chair} (default: worktrees.bound(repo)); `git`: a callable (directory) -> an _Git-like callable (a test's). A git failure is named in
    `errors`, never guessed over; the part it would have filled is left out.
    `only` None is the DISPLAY read: the first WORKTREE_CAP worktrees (with their status) and BRANCH_CAP branches, the cut named. `only` a list
    of worktree paths is the JUDGING read: every worktree with its bound chair, every branch, and `git status` only in the listed ones (their
    rows carry the dirty fields; the rest do not), so a bound tree or a branch past the display caps is still seen and a repo of hundreds of
    worktrees is not scanned for dirt."""
    root, deadline = pathlib.Path(repo), time.monotonic() + projectmap.BUDGET       # the deadline every git call below shares
    git_for = git or (lambda directory: projectmap._Git(directory, deadline))
    full = only is not None
    errors, out = [], {"worktrees": [], "branches": []}
    try:
        owners = worktrees.bound(repo, strict=True) if bound is None else bound      # strict: an unreadable bindings file is an error, never "nobody is bound"
    except worktrees.WorktreeError as e:
        owners = {}
        errors.append(f"bindings: {e}")
    try:
        rows = projectmap._worktrees(git_for(repo)("worktree", "list", "--porcelain", "-z"), root)      # this view's worktree read
    except projectmap.GitError as e:
        out["errors"] = errors + [str(e)]
        return out
    rows.sort(key=lambda r: (r["path"] != ".", r["path"]))
    shown = rows if full else rows[:WORKTREE_CAP]
    out["worktrees"] = [_worktree(r, root / r["path"], owners, git_for, errors, status=not full or r["path"] in only)     # a path outside the repo stays absolute
                        for r in shown]
    if len(shown) < len(rows):
        errors.append(f"{len(rows) - len(shown)} more worktrees than the {WORKTREE_CAP} served")
    out["prunable_sha"] = _digest(sorted(r["path"] for r in rows if "prunable" in r["flags"]))
    try:
        main = git_for(repo)("rev-parse", "--verify", "--quiet", f"refs/heads/{MAIN}").strip()
        out["main_tip"] = main or None
        merged = set(git_for(repo)("branch", "--merged", MAIN, "--format=%(refname:short)").split())
        lines = git_for(repo)("for-each-ref", "--format=%(refname:short)%09%(objectname)", "refs/heads").splitlines()
        for line in lines if full else lines[:BRANCH_CAP]:
            name, _, tip = line.partition("\t")
            out["branches"].append({"name": name, "tip": tip, "merged_into_main": name in merged})
        out["branches_truncated"] = len(out["branches"]) < len(lines)
    except projectmap.GitError as e:
        errors.append(str(e))
    out["errors"] = errors
    return out
