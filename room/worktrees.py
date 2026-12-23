"""Worktree ownership (oc#148): which chair a builder worktree belongs to, written by the Desk when it cuts one.

    worktrees.bind(repo, worktree, chair, by)   record the owner -> {"worktree", "chair", "by"}; a NEW binding must sit directly under root()
    worktrees.unbind(repo, worktree)            drop it -> True when there was one
    worktrees.owner(repo, worktree)             the bound chair, or None when unbound or stale
    worktrees.bound(repo)                       {worktree path: chair} for every worktree that has a live binding
    worktrees.roots_of(chair, repo)             the resolved paths of the worktrees live-bound to `chair`; [] when it has none
    worktrees.key_of(path)                      the key a binding is stored under (the resolved path); no git listing
    worktrees.bound_by_key(repo)                {key: chair} for every live binding
    worktrees.drop(key)                         pop the binding at `key` after its directory was removed (P54-39); the caller holds FENCE
    worktrees.root()                            where this room's builder worktrees live, canonical (see below)
    worktrees.marked(room_home)                 whether a room's home holds the sibling-root marker

A room's worktrees root is <project>/_scratch/wt, unless its home holds wt_root.json exactly {"sibling": true}: then it is the ONE
computed sibling <parent of project>/<project folder>-wt. The marker names no path. A marker or sibling that cannot be proven (bad
content, a link or reparse point as the marker, a link or junction on the sibling, an absent room home, an overlap with a room home, the
Steward's home, a product secret folder or another project, an unreadable registry) raises
WorktreeRootError; callers fail closed and never fall back to _scratch/wt.

`worktree` is the path in the Project map's git view, or that directory written relative to the repo (../<project>-wt/<name>
for a sibling root, whose view path is absolute). Every call checks it against a fresh `git worktree list`, so a path
that is not one of the repo's worktrees is refused; DISTRO_REPO's linked worktrees directly under the worktrees root count as the
repo's own (_dirs). A binding also keeps the worktree's gitdir stamp (the creation time of
.git/worktrees/<name>/gitdir), so a worktree removed and cut again at the same path, on any branch or detached, has a new
stamp and reads as unbound until the Desk binds it again. The owner is only ever what the Desk wrote: never a commit
subject, a blame line or the requester. The main checkout is nobody's builder worktree and is refused.
"""
import contextlib
import datetime
import json
import os
import pathlib
import stat
import threading

from . import config, jsonstore, projectmap, registry, resolve

PATH = config.STATE / "worktree_owners.json"
SIBLING_MARKER = "wt_root.json"
NO_ROOT = "\0"               # a root nothing is inside: what a caller uses when root() raised, so every test against it fails closed
_lock = threading.Lock()
# R16: bind and unbind hold FENCE across validation and write; the Steward's git ops hold it from the bound read through git's end.
# Lock order is steward_gitops._LOCK, then FENCE, then _lock; bind never takes steward_gitops._LOCK.
FENCE = threading.RLock()
BIND_WAIT_S = 300.0          # a policy cap on waiting for FENCE, not a promise to outwait a multi-step Steward op
DISTRO_REPO = "C:/projects/distro/TSaR"      # the release repo: its linked worktrees under this room's worktrees root are bindable too


class WorktreeError(ValueError):
    """A binding the room will not make, and why: the tool and the route answer with it."""


class WorktreeRootError(WorktreeError):
    """A room's worktrees root that cannot be proven: named, never read as the old layout."""


def _marker(room_home):
    """-> (path, present): the marker's path and whether it exists, after proving the room home is there (P46-7 F1: a home that is
    absent or unreadable is refused, never read as "no marker") and the marker is no link or reparse point (F2). A home that exists
    with no marker is the unmarked layout."""
    home = pathlib.Path(room_home)
    try:
        isdir = stat.S_ISDIR(home.stat().st_mode)
    except OSError as e:
        raise WorktreeRootError(f"the room home cannot be read ({type(e).__name__}), so {SIBLING_MARKER} cannot be judged")
    if not isdir:
        raise WorktreeRootError(f"the room home is not a folder, so {SIBLING_MARKER} cannot be judged")
    marker = home / SIBLING_MARKER
    try:
        info = marker.lstat()
    except FileNotFoundError:
        return marker, False
    except OSError as e:
        raise WorktreeRootError(f"{SIBLING_MARKER} cannot be read ({type(e).__name__})")
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise WorktreeRootError(f"{SIBLING_MARKER} is a link or reparse point")
    return marker, True


def marked(room_home):
    """Whether `room_home` holds the sibling-root marker (valid or not). WorktreeRootError when the home or the marker cannot be read or
    the marker is a link."""
    return _marker(room_home)[1]


def root(project_dir=None, room_home=None, registry_path=None):
    """The canonical root (the resolve.real form) of this room's builder worktrees. No marker: <project>/_scratch/wt, exactly the
    literal every judging site used before. Marker: the one computed sibling, after proving no link or junction on it and no
    overlap with another project's folder, any room home, the Steward's home or a product secret folder. WorktreeRootError names what failed."""
    project = pathlib.Path(project_dir or config.PROJECT_DIR)
    marker, present = _marker(room_home or config.ROOM_HOME)
    if not present:
        return resolve.real(str(project / "_scratch" / "wt"))
    try:
        text = marker.read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        raise WorktreeRootError(f"{SIBLING_MARKER} cannot be read ({type(e).__name__})")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):                        # F4: a deeply nested marker is a refusal, not a crash
        data = None
    if not (isinstance(data, dict) and set(data) == {"sibling"} and data["sibling"] is True):      # `is True`: 1 == True would pass
        raise WorktreeRootError(f'{SIBLING_MARKER} must be exactly {{"sibling": true}}; it names no path')
    parent, _, name = resolve.real(str(project)).rpartition("/")
    if not parent or not name:
        raise WorktreeRootError(f"{project} has no parent folder to hold a sibling worktrees root")
    sibling = f"{parent}/{name}-wt"
    if resolve.same_forms(sibling) is None:
        raise WorktreeRootError(f"{sibling} or a folder on its path is a link or junction")
    try:
        rows = registry.load(registry_path)
        others = ([resolve.real(r["project_dir"]) for r in rows.values()] + [resolve.real(h) for h in registry.homes(registry_path)]
                  + list(resolve.steward_homes()) + list(resolve.secret_roots()))               # F3: the rowless Steward home and the product's secret folders
    except (registry.RegistryError, OSError, KeyError, TypeError) as e:
        raise WorktreeRootError(f"the registry cannot be read to prove {sibling} overlaps nothing ({type(e).__name__})")
    own = resolve.real(str(project))
    for other in others:
        if other != own and (resolve.inside(sibling, other) or resolve.inside(other, sibling)):
            raise WorktreeRootError(f"{sibling} overlaps a registered room's folder or home: {other}")
    return sibling


def _dirs(repo):
    """projectmap.dirs(repo), plus the DISTRO_REPO worktrees that are direct, link-free children of this room's worktrees root,
    keyed as the project's own are. The distro main checkout and a distro worktree anywhere else are never listed; a key both
    repos list is refused. No distro repo, or a root that cannot be proven, adds nothing (the project's own listing stands)."""
    found = projectmap.dirs(repo)
    extra = pathlib.Path(DISTRO_REPO)
    if not (extra / ".git").is_dir():
        return found
    try:
        wts = root()
    except WorktreeRootError:
        return found
    for path in projectmap.dirs(extra).values():
        forms = resolve.same_forms(str(path))
        if not forms or forms[0] != forms[1] or forms[1].rpartition("/")[0] != wts:
            continue
        key = projectmap._rel(str(path), pathlib.Path(repo))
        if key in found:
            raise WorktreeError(f"{key} is listed by both the project repo and {DISTRO_REPO}")
        found[key] = path
    return found


def _where(repo, worktree):
    """The listed directory `worktree` names: its Project map key, or a path to it relative to `repo`, never to the process's folder.
    Only a directory of this fresh listing is ever returned."""
    try:
        found = _dirs(repo)
    except projectmap.GitError as e:
        raise WorktreeError(f"cannot list the repo's worktrees: {e}")
    if isinstance(worktree, str):
        if worktree in found:
            return found[worktree]
        if worktree and not os.path.splitdrive(worktree)[0]:          # a drive form (C:x reads the process's folder) is a key or nothing
            named = resolve.real(os.path.join(repo, worktree))
            for where in found.values():
                if resolve.real(str(where)) == named:
                    return where
    raise WorktreeError(f"{worktree!r} is not a worktree of this repo")


def _stamp(where):
    """The gitdir stamp of a linked worktree; WorktreeError for the main checkout (its .git is a directory)."""
    dot_git = where / ".git"
    try:
        gitdir = pathlib.Path(dot_git.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip())
        return str((gitdir / "gitdir").stat().st_ctime_ns)
    except (OSError, ValueError):
        raise WorktreeError(f"{where} is not a linked worktree with a readable gitdir stamp (the main checkout has no builder to bind)")


def _key(where):
    return where.resolve().as_posix()


@contextlib.contextmanager
def _fenced():
    """Hold FENCE for a bind or unbind, waiting at most BIND_WAIT_S. A Steward git op that never returns (an inherited pipe
    keeps its subprocess.run from ending) would otherwise hold every Desk bind forever; the refusal comes BEFORE any
    validation or write, so a refused bind never lands later. The running op is not cancelled."""
    if not FENCE.acquire(timeout=BIND_WAIT_S):
        raise WorktreeError(f"a Steward git op has held the worktree fence for {BIND_WAIT_S:g} s; nothing was bound or unbound, "
                            "retry once it ends")
    try:
        yield
    finally:
        FENCE.release()


def _under_root(worktree, where):
    """A NEW binding only: `where` is a direct child of this room's worktrees root (root()), the one place the rules' start and stop rows
    and _registered_worktree look. A root that cannot be proven raises WorktreeRootError, so nothing is written. unbind, owner, bound and
    roots_of never ask this, so a binding made off the root before this check can still be read and cleaned up."""
    wts = root()
    forms = resolve.same_forms(str(where))
    if not forms or forms[0] != forms[1] or forms[1].rpartition("/")[0] != wts:
        raise WorktreeError(f"{worktree!r} is not directly under this room's worktrees root {wts}; cut it there (`worktree` op root names it) "
                            "and bind it again")


def bind(repo, worktree, chair, by, path=None):
    with _fenced():                  # validation and write in one hold: a Steward worktree op cannot run between them (R16)
        where = _where(repo, worktree)
        _under_root(worktree, where)
        record ={"chair": chair, "by": by, "stamp": _stamp(where),
                  "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
        with _lock:
            owners = _owners(path or PATH, True)            # F5: an unreadable bindings file refuses; it never reads {} and is then overwritten
            owners[_key(where)] = record
            jsonstore.write_atomic(path or PATH, owners)
    return {"worktree": worktree, "chair": chair, "by": by}


def _pop(key, path):
    with _lock:
        owners = _owners(path or PATH, True)
        if owners.pop(key, None) is None:
            return False
        jsonstore.write_atomic(path or PATH, owners)
    return True


def unbind(repo, worktree, path=None):
    with _fenced():
        return _pop(_key(_where(repo, worktree)), path)


def drop(key, path=None):
    """Pop the binding stored under `key` (see key_of), for a caller that has just removed the directory and holds FENCE: unbind
    resolves its path through a fresh git listing, which no longer holds a removed tree. -> True when there was one."""
    return _pop(key, path)


UNVERIFIED = "(binding not verifiable)"      # what a reader that asks for it gets for a binding whose stamp cannot be read


def _live(record, where, unverified=False):
    try:
        return record["chair"] if record["stamp"] == _stamp(where) else None
    except (KeyError, TypeError, WorktreeError):
        return UNVERIFIED if unverified and isinstance(record, dict) else None


def owner(repo, worktree, path=None):
    where = _where(repo, worktree)
    return _live(jsonstore.load(path or PATH).get(_key(where)), where)


def _owners(path, strict):
    """The bindings file. `strict` (a caller that must fail closed): a file never written reads as {}, but one that cannot be read or parsed
    (a Windows sharing violation during the Desk's atomic write included) raises WorktreeError instead of reading as "nothing is bound"."""
    if not strict:
        return jsonstore.load(path)
    try:
        return jsonstore.load(path, strict=True)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise WorktreeError(f"the bindings file cannot be read: {type(e).__name__}")


def _live_dirs(repo, path=None, strict=False, unverified=False):
    """{project-map key: (chair, directory)} for every listed worktree with a live binding, from ONE fresh listing. A
    listing that fails raises WorktreeError: no caller can read an error as "nothing is bound"."""
    owners = _owners(path or PATH, strict)
    try:
        found = _dirs(repo)
    except projectmap.GitError as e:
        raise WorktreeError(f"cannot list the repo's worktrees: {e}")
    live ={rel: (_live(owners.get(_key(where)), where, unverified), where) for rel, where in found.items()}
    return {rel: pair for rel, pair in live.items() if pair[0]}


def bound(repo, path=None, strict=False):
    return {rel: chair for rel, (chair, _) in _live_dirs(repo, path, strict).items()}


def roots_of(chair, repo, path=None):
    return [resolve.real(str(where)) for owner, where in _live_dirs(repo, path).values() if owner == chair]


def key_of(path):
    """The key a worktree's binding is stored under: its resolved path. No git listing, so it works on a tree about to be removed."""
    return _key(pathlib.Path(path))


def bound_by_key(repo, path=None, strict=False, unverified=False):
    """{key: chair}. `unverified` (the reaper): a binding whose stamp cannot be read appears under UNVERIFIED instead of vanishing."""
    return {_key(where): chair for chair, where in _live_dirs(repo, path, strict, unverified).values()}
