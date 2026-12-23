"""Recoverable delete: any chair sweeps one named path from the room's project into the main checkout's trash/."""
import json
import datetime
import os
import pathlib
import re
import secrets
import stat
import tempfile
import time

from . import config, registry, resolve


class TrashError(ValueError):
    pass


def repo_of(path):
    """(kind, main_root) of the git repo holding `path`: "main" when the nearest .git is a directory, "worktree" when it is a
    pointer file, whose commondir names the main checkout, (None, None) when no repo holds it. Read from files alone, never
    a request field or a subprocess."""
    for parent in pathlib.Path(path).parents:
        dot = parent / ".git"
        if dot.is_dir():
            return "main", parent
        if dot.is_file():
            try:
                gitdir = pathlib.Path(dot.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip())
                common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
            except (OSError, ValueError):
                raise TrashError("the worktree's .git pointer is unreadable") from None
            if common.name != ".git" or not common.is_dir():
                raise TrashError("the worktree's .git pointer does not reach a main checkout")
            return "worktree", common.parent
    return None, None


def _config_surface_test():
    """The judge's own test for a resolved path being a live config surface, bound to the live room's files once (rules
    imports this module, so the import waits for the first call)."""
    from . import rules
    return rules.config_surface_test()


def reaches_protected(local, limit=None):
    """Why moving `local` would reach a protected path, or None: it is, or holds below it, a live config surface or a .git
    (a nested repo or a worktree pointer). With `limit`, a directory of more entries than that is refused unread."""
    _config_surface = _config_surface_test()
    if _config_surface(resolve.real(local)):
        return "a live config surface is not a delete source"
    if not os.path.isdir(local):
        return None

    def unreadable(error):
        raise TrashError(f"cannot inspect source directory: {error}")
    seen = 0
    for root, dirs, files in os.walk(local, onerror=unreadable):
        seen += len(dirs) + len(files)
        if limit is not None and seen > limit:
            return "a directory too large to inspect is not a delete source"
        for name in (*dirs, *files):
            if name.casefold() == ".git":
                return "a directory containing .git is not a delete source"
            # os.walk follows no link, so the joined spelling is the canonical one without a realpath per entry.
            if _config_surface(os.path.normcase(os.path.abspath(os.path.join(root, name))).replace("\\", "/")):
                return "a directory holding a live config surface is not a delete source"
    return None


def fenced(path, kind, main, lifted=False, delete=False):
    """Why `path` (canonical, as resolve.real writes it) may not be moved out of this repo, or None: anything inside .git; in
    main also the repo root, canon/ and room/ with their ancestors, and the trash itself. A worktree fences only .git.
    `lifted` (a Delete holder) drops the canon/ and room/ fences; their protected contents are still reaches_protected's.
    `delete` (a real delete, never a move) drops the trash fence alone: emptying the trash is a delete, not a move into it."""
    if ".git" in pathlib.PurePosixPath(path).parts:
        return ".git is not a delete source"
    if kind == "main":
        main = resolve.real(str(main))
        if path == main:
            return "the repo root is not a delete source"
        for name in (() if lifted else ("canon", "room")):
            if resolve.inside(path, f"{main}/{name}") or resolve.inside(f"{main}/{name}", path):
                return f"{name}/ is not a delete source"
        if not delete and resolve.inside(path, f"{main}/trash"):
            return "trash/ is already the trash"
    return None


def move(source, *, bound=(), project=None, lifted=False):
    """Move `source` into <main repo>/trash/<name>.<hex>. The room's project is the one repo it serves (config.PROJECT_DIR),
    never the caller's workspace or an input. The source must be inside a worktree in `bound` (the caller's live-bound roots,
    checked first) or in the project outside `_scratch/wt`; another chair's, an unbound or a stale worktree is refused, so
    main's prefix never reaches it. Secret roots, .git, live config surfaces and the other fences refuse before anything
    moves, and a refusal moves nothing (it may have created trash/ and its .gitignore). One residual: the source is stamped
    (mtime now) just before the rename, so a rename that then fails leaves the source with that fresh mtime (no rollback). `lifted`: the caller holds the Delete tick (roles.may_delete), so main's canon/ and
    room/ are open to it and so is the content of every worktree, bound or not. A worktree root is no source for anyone: it
    holds a .git, which reaches_protected refuses; a stale directory under _scratch/wt with none is an ordinary source to a holder."""
    local, path = _checked_source(source)
    project = resolve.real(str(project or config.PROJECT_DIR))
    owned = [resolve.real(str(root)) for root in bound]
    wts = f"{project}/_scratch/wt"
    if not any(resolve.inside(path, root) for root in owned):
        if resolve.inside(path, wts) and not lifted:
            raise TrashError("source is in a worktree that is not bound to this chair")
        if not resolve.inside(path, project):
            raise TrashError("source must be inside this room's project")
    if path in owned or (lifted and path == wts):
        raise TrashError("a worktree root is not a delete source")
    kind, main = repo_of(local)
    if kind is None:
        raise TrashError("source is not inside a git repo")
    if resolve.real(str(main)) != project:
        raise TrashError("nested repository: not this room's project")
    reason = fenced(path, kind, main, lifted) or reaches_protected(local)
    if reason:
        raise TrashError(reason)
    target = _into_trash(local, pathlib.Path(main) / "trash")
    return {"source": path, "destination": resolve.real(str(target))}


def _checked_source(source):
    """(local form, canonical path) of one exact absolute source that exists, sits behind no link or junction, and is no room secret."""
    if not isinstance(source, str) or not os.path.isabs(source) or ".." in pathlib.Path(source).parts:
        raise TrashError("source must be one exact absolute path without parent traversal")
    local = resolve.local_form(source)
    if local is None or not os.path.lexists(local):
        raise TrashError("source is missing or is not a local path")
    pair = resolve.same_forms(local)
    if pair is None:
        raise TrashError("source or an ancestor is a link or junction")
    path = pair[1]
    try:
        roots = resolve.Roots(None)
        if roots.secret(path) or roots.holds_secret(path):
            raise TrashError("source is, or holds, a room secret")
    except registry.RegistryError as e:
        raise TrashError(f"the room registry is unreadable ({e})") from None
    return local, path


CREATED = ".created"      # trash/.created/<entry>.json: the broker's own record that it moved a create-made folder (move_created)


def _into_trash(local, trash, manifest=None):
    """The one mover: prepare `trash` (a plain directory, its .gitignore), name `<name>.<hex>`, stamp the retention mtime, rename `local`
    into it. A `manifest` (a dict) is written to trash/.created/<entry>.json BEFORE the rename and removed again if the rename fails.
    -> the target path. Every refusal moves nothing."""
    if os.path.lexists(trash) and resolve.same_forms(str(trash)) is None:
        raise TrashError("trash/ is a link or junction")
    try:
        trash.mkdir(exist_ok=True)
        with (trash / ".gitignore").open("x", encoding="utf-8") as ignore:
            ignore.write("*\n")
    except FileExistsError:
        pass
    except OSError as e:
        raise TrashError(f"trash/ cannot be prepared; nothing moved: {e}") from e
    if not trash.is_dir():
        raise TrashError("trash/ is not a directory")
    entry = pathlib.Path(local).name + "." + secrets.token_hex(8)
    target = trash / entry
    if os.path.lexists(target):
        raise TrashError("trash destination collided; nothing moved")
    try:
        os.utime(local)            # the retention stamp (prune's clock), BEFORE the move: a failure leaves nothing moved, and a
    except OSError as e:           # new arrival never carries its old mtime. A rename failure below leaves only this fresh mtime.
        raise TrashError(f"retention stamp failed; nothing moved: {e}") from e
    note = None
    if manifest is not None:
        note = trash / CREATED / f"{entry}.json"
        try:
            note.parent.mkdir(exist_ok=True)
            with note.open("x", encoding="utf-8") as out:
                json.dump({**manifest, "entry": entry}, out)
        except OSError as e:
            note.unlink(missing_ok=True)
            raise TrashError(f"the move's record could not be written; nothing moved: {e}") from e
    try:
        os.rename(local, target)
    except OSError as e:
        if note is not None:
            note.unlink(missing_ok=True)
        raise TrashError(f"move failed; nothing moved, though the source's mtime was refreshed: {e}") from e
    return target


CREATED_LIMIT = 20000      # entries a create-made folder may hold to be inspected and moved; a larger one is refused unread


def _lstat(path):
    try:
        return os.lstat(path)
    except OSError as exc:
        raise TrashError(f"cannot inspect source directory: {exc}") from None


def _created_tree_reason(local, path):
    """Why the create-made folder `local` (canonical `path`) may not be moved, or None. Its own top-level .git directory is the one .git
    admitted: it, and all under it, are walked for links only, since the config-surface test names a repo's git entries. The scaffold's own files and drawers
    (scaffold_step.FILES, scaffold.DRAWERS, matched whole by their path from the folder root) are skipped by the surface test too: the real
    test names CLAUDE.md, AGENTS.md and .codex/rules, which the scaffold writes into every folder. Only the entry itself is skipped, so
    what sits inside .claude or .codex/rules still refuses. Everything else is reaches_protected's rules (a live config surface, a nested
    .git), and no link, junction or special file may sit anywhere inside, because the delete broker would refuse to list the entry."""
    from .scaffold import DRAWERS                 # lazily, as boot_stamp: neither module is the broker's to load at import
    from .scaffold_step import FILES
    scaffolded = {rel.casefold() for rel in (*FILES, *DRAWERS)}
    try:
        surface = _config_surface_test()
    except Exception as exc:                  # noqa: BLE001 - an unbound test can never prove "no config surface"
        raise TrashError(f"the config-surface test cannot bind ({type(exc).__name__}); nothing moved") from None
    if surface(path):
        return "a live config surface is not a delete source"
    top = os.path.join(local, ".git")
    if not os.path.isdir(top) or not _plain(_lstat(top), "d"):
        return "the folder is not its own git repo (no .git directory at its root)"

    def unreadable(error):
        raise TrashError(f"cannot inspect source directory: {error}")
    seen = 0
    for root, dirs, files in os.walk(local, onerror=unreadable):
        in_git = os.path.normcase(root) == os.path.normcase(top) or os.path.normcase(root).startswith(os.path.normcase(top) + os.sep)
        seen += len(dirs) + len(files)
        if seen > CREATED_LIMIT:
            return "a directory too large to inspect is not a delete source"
        for kind, names in (("d", dirs), ("f", files)):
            for name in names:
                here = os.path.join(root, name)
                if not _plain(_lstat(here), kind):
                    return "a folder holding a link, junction or special file is not a delete source"
                if in_git:
                    continue
                if name.casefold() == ".git" and not (kind == "d" and here == top):
                    return "a folder holding a nested .git is not a delete source"
                if name.casefold() == ".git" or os.path.relpath(here, local).replace("\\", "/").casefold() in scaffolded:
                    continue                  # the top .git itself (any other .git returned above) and a scaffold entry: the surface test names both
                if surface(os.path.normcase(os.path.abspath(here)).replace("\\", "/")):
                    return "a directory holding a live config surface is not a delete source"
    return None


def move_created(source, create_id, project):
    """Move a folder a Create made and Discard unwound into `project`'s trash/ (the trash the delete broker there lists), under a record
    the broker keeps so only this entry may later be listed and deleted despite its .git. `project` is the explicit root whose trash it is,
    never config.PROJECT_DIR. The broker itself proves the folder: canon/BOOT.md carries `create_id`, the folder is its own git root, it
    is not the project or inside or around it, holds no secret, no link, no nested .git and no config surface. The caller's provenance
    (scaffold new, no push, a clean discard) is its own to prove first. A refusal moves nothing; the rename never crosses a volume.
    -> {source, destination, entry}."""
    from .create_flow import CREATE_ID
    from .scaffold_step import boot_stamp         # lazily: scaffold_step imports far more than the broker needs
    if not isinstance(create_id, str) or not CREATE_ID.fullmatch(create_id):
        raise TrashError("create_id must be a 32-hex create id")
    local, path = _checked_source(source)
    if not os.path.isdir(local):
        raise TrashError("source is not a folder")
    project = resolve.real(str(project))
    if not os.path.isdir(project):
        raise TrashError("the destination project is missing")
    if resolve.inside(path, project) or resolve.inside(project, path):
        raise TrashError("source overlaps the project whose trash it would enter")
    if boot_stamp(path) != create_id:
        raise TrashError("source's canon/BOOT.md does not carry this create's stamp")
    reason = _created_tree_reason(local, path)
    if reason:
        raise TrashError(reason)
    target = _into_trash(local, pathlib.Path(project) / "trash", {"create_id": create_id, "source": path, "moved_at": time.time()})
    return {"source": path, "destination": resolve.real(str(target)), "entry": target.name}


def created_proof(trash, name):
    """The create_id of the move_created record for the trash/ entry `name`, but only while the entry still proves it: the record names exactly this
    entry, the entry is a plain directory whose own top-level .git is a plain directory, and its canon/BOOT.md still carries the recorded create_id.
    None for anything else (no record, a record for another entry, a changed stamp, a link). The delete broker lists a .git-holding entry only on this."""
    from .scaffold_step import boot_stamp
    try:
        note = json.loads((pathlib.Path(trash) / CREATED / f"{name}.json").read_text(encoding="utf-8"))
        entry = pathlib.Path(trash) / name
        created = note.get("create_id") if isinstance(note, dict) and note.get("entry") == name else None
        if not isinstance(created, str) or not _plain(os.lstat(entry), "d") or not _plain(os.lstat(entry / ".git"), "d"):
            return None
    except (OSError, ValueError):
        return None
    return created if boot_stamp(entry) == created else None


# ---- Temp route: a Delete holder stages idle test scratch from the real %TEMP% into trash/ (stage only; the owner's op=empty frees space) ----
TEMP_QUIET_S = 3600          # any write under the source (or, for a scratchpad, anywhere in the pad) newer than this refuses
TEMP_PAD_LIMIT = 100000      # entries the whole-pad liveness read may count; a bigger pad refuses unread
_TEMP_VAL = re.compile(r"val-[0-9a-f]{8,32}")
_TEMP_SEG = re.compile(r"[a-z0-9_-]{1,64}")
_TEMP_BT = re.compile(r"bt-[a-z0-9._-]{1,100}")
TEMP_NOTE = ("newest_write is read before the move; the destination's own mtime is the retention stamp set at the move; "
             "an owner idle over the quiet window may reopen the path (named residual); a scratchpad under claude/<seg>/ whose session "
             "segment is not a session id (the s/<digits> layout) gets no held-session check, only the quiet window")


def _temp_root(temp=None):
    return resolve.real(str(temp or tempfile.gettempdir()))


def temp_shape(path, temp=None):
    """The session segment ("" for a val-* dir) when canonical `path` is exactly TEMP/val-<hex> or
    TEMP/claude/<seg>/<session>/scratchpad/bt-<name> under the real Temp root, else None."""
    root = _temp_root(temp)
    if path == root or not resolve.inside(path, root):
        return None
    parts = path[len(root):].strip("/").split("/")
    if len(parts) == 1 and _TEMP_VAL.fullmatch(parts[0]):
        return ""
    if len(parts) == 5 and parts[0] == "claude" and parts[3] == "scratchpad" and all(_TEMP_SEG.fullmatch(p) for p in parts[1:3]) \
            and _TEMP_BT.fullmatch(parts[4]):
        return parts[2]
    return None


def is_temp_source(source, project=None, temp=None):
    """The one route test: `source` lies under the real Temp root and not inside the room's project (project first, so a project path
    that overlaps Temp keeps move()'s rules)."""
    if not isinstance(source, str) or not os.path.isabs(source) or resolve.local_form(source) is None:
        return False
    path = resolve.real(resolve.local_form(source))
    return resolve.inside(path, _temp_root(temp)) and not resolve.inside(path, resolve.real(str(project or config.PROJECT_DIR)))


PRUNE_DAYS = 30
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def _plain(st, kind):
    """`st` (an lstat) is a regular file (kind "f") or a directory ("d") that is no symlink, junction or other reparse point."""
    return (stat.S_ISREG if kind == "f" else stat.S_ISDIR)(st.st_mode) and not getattr(st, "st_file_attributes", 0) & _REPARSE


def _linked(st):
    """`st` (an lstat) is a symlink, junction or other reparse point."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


def _temp_chain(local):
    """Refuse a link or junction on `local` or on any ancestor up to the drive root: lstat each, because resolve.same_forms compares
    spellings, not reparse attributes."""
    here = pathlib.Path(local)
    for part in (here, *here.parents):
        if _linked(_lstat(part)):
            raise TrashError(f"a link or junction sits on the path at {part.name or part}")


def _scan(root, limit, strict, own=True):
    """{files, bytes, newest_ns, entries} of the folder `root`, by lstat, never through a link. `strict` (a source): a link, junction or
    special file anywhere inside refuses; otherwise (a liveness read) one is skipped, its own mtime still counted. `own` False leaves
    `root`'s own mtime out of newest_ns: a pad's mtime moves when a sibling is staged out of it, so only its children speak. An unreadable
    folder, or more than `limit` entries, refuses by name: a partial count never stands for the whole."""
    def unreadable(error):
        raise TrashError(f"cannot inspect {error.filename}: {error.strerror}")
    out = {"files": 0, "bytes": 0, "newest_ns": _lstat(root).st_mtime_ns if own else 0, "entries": 0}
    for here, dirs, names in os.walk(root, followlinks=False, onerror=unreadable):
        for name in (*dirs, *names):
            st = _lstat(os.path.join(here, name))
            out["newest_ns"] = max(out["newest_ns"], st.st_mtime_ns)
            if _linked(st) or not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                if strict:
                    raise TrashError("a folder holding a link, junction or special file is not a delete source")
                if name in dirs:
                    dirs.remove(name)
                continue
            out["entries"] += 1
            if out["entries"] > limit:
                raise TrashError(f"more than {limit} entries: too large to inspect")
            if stat.S_ISREG(st.st_mode):
                out["files"] += 1
                out["bytes"] += st.st_size
    return out


def move_temp(source, *, held=None, project=None, temp=None, now=None):
    """Stage one idle test-scratch folder from the daemon's own Temp root into <project>/trash/: TEMP/val-<hex> or
    TEMP/claude/<seg>/<session>/scratchpad/bt-<name>, nothing else. No caller sets the Temp root, the quiet window or the live sessions
    (`held`, the room's held session ids, comes from the daemon and matches only a segment that IS a session id: the s/<digits> layout's
    digits are not one, so those pads get the quiet window alone; `temp`, `project` and `now` are seams). Refuses, moving nothing, on: a
    link, junction or special file on the source, any ancestor or anything inside; a .git or config surface inside; a secret root; over
    CREATED_LIMIT entries; another volume than trash/ (a rename only, never a copy); a scratchpad whose session segment is in `held`, or
    whose held list is unreadable; any write within TEMP_QUIET_S under the source (a val-* dir) or anywhere in its whole pad. Staging only:
    a rename into trash/ frees no space, and the owner's op=empty is the one permanent delete. Evidence of life, not proof the owner is
    finished: an idle owner outside this room may reopen the path, a residual the Delete holder owns. -> the receipt."""
    local, path = _checked_source(source)
    session = temp_shape(path, temp)
    if session is None:
        raise TrashError("source is not a Temp delete shape (TEMP/val-<hex> or TEMP/claude/<seg>/<session>/scratchpad/bt-<name>)")
    project = resolve.real(str(project or config.PROJECT_DIR))
    if resolve.inside(path, project) or resolve.inside(project, path):
        raise TrashError("source overlaps the project: the project route judges it")
    _temp_chain(local)
    if not os.path.isdir(local):
        raise TrashError("source is not a folder")
    if _lstat(local).st_dev != _lstat(project).st_dev:
        raise TrashError("source is on another volume than trash/: nothing is copied, nothing moved")
    reason = reaches_protected(local, limit=CREATED_LIMIT)
    if reason:
        raise TrashError(reason)
    before = _scan(local, CREATED_LIMIT, strict=True)
    live = before
    if session:
        if held is None:
            raise TrashError("the room's live sessions cannot be read; nothing moved")
        if session in {str(s).casefold() for s in held}:
            raise TrashError("this scratchpad belongs to a session the room holds")
        live = _scan(os.path.dirname(local), TEMP_PAD_LIMIT, strict=False, own=False)
    age = (time.time() if now is None else now) - live["newest_ns"] / 1e9
    if age < TEMP_QUIET_S:
        raise TrashError(f"something under {'the scratchpad' if session else 'it'} was written {max(int(age), 0)} s ago, inside the "
                         f"{TEMP_QUIET_S} s quiet window: it may be in use")
    try:                                                       # before the move: a date out of range must not leave a moved folder with no receipt
        newest = datetime.datetime.fromtimestamp(before["newest_ns"] / 1e9).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        raise TrashError("the newest write time is outside the dates this machine reads; nothing moved") from None
    target = _into_trash(local, pathlib.Path(project) / "trash")
    receipt = {"source": path, "destination": resolve.real(str(target)), "files": before["files"], "bytes": before["bytes"],
               "newest_write": newest, "note": TEMP_NOTE}
    try:
        after = _scan(target, CREATED_LIMIT, strict=False)
        same = (after["files"], after["bytes"]) == (before["files"], before["bytes"])
        receipt["recount"] = "match" if same else f"MISMATCH: {after['files']} files, {after['bytes']} bytes at the destination"
    except TrashError as e:
        receipt["recount"] = f"not re-measured: {e}"
    return receipt


def prune(*, project=None, days=PRUNE_DAYS, execute=False, now=None):
    """Delete the regular files that have sat in this room's trash/ for `days`, or (the default) only count them. mtime is
    the clock: move() stamps the moved top-level entry, so a file counts only when its top-level entry AND the file itself are
    older than the cutoff (the entry's stamp is the arrival; a moved directory's children keep their own, older, times). A
    directory's own mtime also moves when an entry is added to or removed from it, so such a directory can shield its old
    files past `days`; that errs toward keeping. Only
    regular files are ever unlinked, each re-checked just before; links, junctions and other reparse points are never entered
    and are reported as skipped; directories (empty ones too), trash/ and its .gitignore stay. One cutoff per run.
    -> {dry_run, days, cutoff, candidates, deleted, kept_in_window, skipped, errors}, the last two as lists of text."""
    root = pathlib.Path(resolve.real(str(project or config.PROJECT_DIR))) / "trash"
    out = {"dry_run": not execute, "days": days, "cutoff": (time.time() if now is None else now) - days * 86400,
           "candidates": {"files": 0, "bytes": 0}, "deleted": {"files": 0, "bytes": 0}, "kept_in_window": 0, "skipped": [], "errors": []}
    if not os.path.lexists(root):
        return out
    if resolve.same_forms(str(root)) is None:
        raise TrashError("trash/ is a link or junction")
    if not root.is_dir():
        raise TrashError("trash/ is not a directory")
    cutoff, found = out["cutoff"], []

    def scan(path, st):          # the top-level entry is already past the cutoff; a file must be too
        if _plain(st, "f"):
            if st.st_mtime < cutoff:
                found.append((path, st.st_size))
        else:
            out["skipped"].append(f"{path}: link, junction or special file")

    def lstat(path):             # one child's failure is that child's error; its readable siblings still scan
        try:
            return os.lstat(path)
        except OSError as e:
            out["errors"].append(f"{path}: {e}")
            return None

    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError as e:
        raise TrashError(f"trash/ cannot be read: {e}") from e
    for entry in entries:
        if entry.name == ".gitignore":
            continue
        try:
            st = entry.stat(follow_symlinks=False)
            if st.st_mtime >= cutoff:
                out["kept_in_window"] += 1
            elif not _plain(st, "d"):
                scan(entry.path, st)
            else:
                for here, dirs, files in os.walk(entry.path, followlinks=False, onerror=lambda e: out["errors"].append(f"{e.filename}: {e}")):
                    for d in list(dirs):
                        st = lstat(os.path.join(here, d))
                        if st is None or not _plain(st, "d"):
                            dirs.remove(d)             # os.walk would enter a junction; never follow a reparse point (or one it cannot stat)
                            if st is not None:
                                out["skipped"].append(f"{os.path.join(here, d)}: link, junction or special file")
                    for name in files:
                        st = lstat(os.path.join(here, name))
                        if st is not None:
                            scan(os.path.join(here, name), st)
        except OSError as e:
            out["errors"].append(f"{entry.name}: {e}")
    out["candidates"] = {"files": len(found), "bytes": sum(size for _, size in found)}
    if not execute:
        return out
    real = resolve.real(str(root))
    for path, size in found:
        try:
            st = os.lstat(path)
            if not (_plain(st, "f") and st.st_mtime < cutoff and resolve.inside(resolve.real(path), real)):
                out["skipped"].append(f"{path}: changed since the scan")
                continue
            os.unlink(path)
            out["deleted"]["files"] += 1
            out["deleted"]["bytes"] += size
        except OSError as e:
            out["errors"].append(f"{path}: {e}")
    return out
