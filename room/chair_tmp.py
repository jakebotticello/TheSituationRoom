"""P23-269 (orch#500): a chair's own disposable temp root, outside every worktree, made by the room and swept by the room.

    prepare(chairs, chair, generation) -> {"root", "env"} or {"skipped": why}   made at each spawn; TEMP, TMP and TMPDIR point at <root>\\tmp
    retire(chairs, chair, generation)  -> True when a valid DONE.json is there  called where occupancy has PROVEN that generation's process ended
    sweep(chairs)                      -> (removed rows, kept rows)             removes only retired roots, 24 h quiet
    measure(root)                      -> {bytes, files, newest, links}         what a handoff reports (b2), never following a link
    inside_bt(path, chairs, chair, generation) -> True for <root>\\bt\\<name>     the only place an explicit --basetemp may name (b1)

The root is `<room home>\\chairs\\<chair>\\work\\tmp\\g<N>\\`. A chair's `work\\` is the one part of its folder that is not a secret
(resolve.py), so its own tools can name the root, and no `.git` sits above it, which Forge's temp guard demands. It follows tools/run_tmp.py's
ownership fences (room/ cannot import tools/; the shared checks are room/fence.py): exclusive create, OWNER and DONE carrying one nonce, plain
containment checked again right before a delete, and retired + proven-stop + 24 h quiet. One difference, on purpose: a respawn of the SAME generation (a daemon restart
resumes it) reuses its root, after the identity check; a root that has a DONE.json is never reused.
Nothing here raises into a spawn: a root that cannot be made is reported by name and the launch goes on without a redirect.

Named limit (f-r F1, orch 1431771): the delete is path-based and Windows rmtree does not resist a link swapped in under it, so these checks do not make
a delete immune to an adversarial concurrent swap of an ancestor. A chair is the owner's own process and ordinary work makes no junction in its temp root, so
nothing more is built until a real swap is seen in a live root (then: rename the root out of work\\ before the delete). The fence is the proven stop,
the plain chain checked twice, no link inside, and 24 h quiet.
"""
import os
import pathlib
import re
import secrets
import shutil
import stat
import time

from . import fence

TmpError = fence.FenceError
LEAF = ("work", "tmp")
GEN_MAX = 999999
CHAIR = re.compile(r"[A-Za-z0-9_-]{1,64}")
GEN_DIR = re.compile(rf"g([1-9][0-9]{{0,{len(str(GEN_MAX)) - 1}}})")
BT_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
RETAIN_S = 24 * 3600                                  # a retired root is ELIGIBLE this long after its newest write; a later pass takes it
MARKER_MAX = 4096
MARKERS = ("OWNER.json", "DONE.json")


def _generation(value):
    gen = 1 if value is None else value                  # a launch from before generations is g1, as spawn.py reads it
    if type(gen) is not int or not 1 <= gen <= GEN_MAX:
        raise TmpError(f"generation {value!r} is not a positive integer")
    return gen


def root_of(chairs, chair, generation):
    if not isinstance(chair, str) or not CHAIR.fullmatch(chair):
        raise TmpError(f"chair {chair!r} is not a chair id")
    return pathlib.Path(chairs) / chair / LEAF[0] / LEAF[1] / f"g{_generation(generation)}"


def env_of(root):
    return {key: str(pathlib.Path(root) / "tmp") for key in ("TEMP", "TMP", "TMPDIR")}


def _marker(path):
    return fence.marker(path, MARKER_MAX)


def _check(root, chairs, chair, generation, done=False, now=None):
    """Prove `root` is the root this module made for (chair, generation): the path is exactly that place under `chairs`, every part of the chain is a plain
    directory (the chairs folder included), and OWNER.json names the same chair, generation and nonce. `done` also requires a DONE.json with that
    nonce, outcome "retired" and a finish time not in the future. -> (nonce, finished or None). Raises TmpError."""
    root, want = pathlib.Path(root), root_of(chairs, chair, generation)
    if os.path.normcase(str(root)) != os.path.normcase(str(want)):
        raise TmpError(f"{root}: not the root of {chair} g{generation}")
    for part in (pathlib.Path(chairs), want.parents[2], want.parents[1], want.parents[0], want):
        fence.plain(part)
    gen = _generation(generation)
    owner = _marker(root / "OWNER.json")
    nonce = owner.get("nonce")
    if (owner.get("chair") != chair or owner.get("generation") != gen or type(nonce) is not str
            or not re.fullmatch(r"[0-9a-f]{32}", nonce)):
        raise TmpError(f"{root}: OWNER.json does not match the directory")
    if not done:
        return nonce, None
    mark = _marker(root / "DONE.json")
    finished = mark.get("finished")
    if (mark.get("nonce") != nonce or mark.get("chair") != chair or mark.get("generation") != gen
            or mark.get("outcome") != "retired" or type(finished) is not int or finished <= 0
            or finished > (time.time() if now is None else now) + 300):
        raise TmpError(f"{root}: DONE.json does not match OWNER.json")
    return nonce, finished


def _git_above(path):
    for folder in (path, *path.parents):
        if os.path.lexists(folder / ".git"):
            return folder
    return None


def prepare(chairs, chair, generation):
    """Make (or, for the same generation's respawn, re-find) the chair's root. -> {"root", "env"}, or {"skipped": why}; never raises."""
    try:
        root = root_of(chairs, chair, generation)
        fence.plain(pathlib.Path(chairs))
        above = _git_above(root)
        if above is not None:
            return {"skipped": f"a .git sits above the root ({above}); a test guard refuses such a temp root"}
        for part in (root.parents[2], root.parents[1], root.parents[0]):
            part.mkdir(exist_ok=True)
            fence.plain(part)
        try:
            root.mkdir()                                             # the first maker of this generation's folder; nothing else is checked here
        except FileExistsError:
            _check(root, chairs, chair, generation)                  # a respawn of this generation: only the same proven owner reuses it
            if os.path.lexists(root / "DONE.json"):
                return {"skipped": f"{root} is retired (it has a DONE.json) and is never reused"}
        else:
            fence.write(root / "OWNER.json", {"chair": chair, "generation": _generation(generation), "nonce": secrets.token_hex(16),
                                              "started": int(time.time())})
        (root / "tmp").mkdir(exist_ok=True)                          # a respawn whose tmp\ the chair removed gets it back (f-r F7)
        fence.plain(root / "tmp")
        return {"root": str(root), "env": env_of(root)}
    except (OSError, TmpError) as err:
        return {"skipped": f"{type(err).__name__}: {err}"}


def retire(chairs, chair, generation):
    """That generation's process is proven ended: mark the root done. Idempotent; True only when a VALID marker is there after the call (an
    existing DONE.json that does not match its OWNER.json is not one), False when there is no root to mark (a chair that never had one) or
    it failed the identity check."""
    try:
        root = root_of(chairs, chair, generation)
        if not os.path.lexists(root):
            return False
        nonce, _ = _check(root, chairs, chair, generation)
        if os.path.lexists(root / "DONE.json"):
            _check(root, chairs, chair, generation, done=True)
        else:
            fence.write(root / "DONE.json", {"chair": chair, "generation": _generation(generation), "nonce": nonce,
                                             "outcome": "retired", "finished": int(time.time())})
        return True
    except (OSError, TmpError):
        return False


def measure(root, chain=True):
    """{bytes, files, newest, links}: names and sizes by lstat only, nothing opened, no link followed (a link or junction is counted in
    `links` and its target is never walked). A folder that will not list is counted in `unreadable`. The canonical chain is checked first, as _check does
    (the root, tmp, work, the chair folder and the chairs folder, each a plain directory); a link or a missing part answers links=1 with nothing walked.
    `chain=False` is a folder that is not a chair root (a session scratchpad, found link-safe by handoff_temp): only its own top is checked."""
    total = files = links = unreadable = 0
    newest = 0.0
    root = pathlib.Path(root)
    try:
        for part in (root, *root.parents[:4]) if chain else (root,):
            fence.plain(part)
    except (OSError, TmpError):
        return {"bytes": 0, "files": 0, "newest": 0.0, "links": 1, "unreadable": 0}
    pending = [str(root)]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            unreadable += 1
            continue
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                unreadable += 1
                continue
            newest = max(newest, st.st_mtime)
            if fence.is_link(st):
                links += 1
            elif stat.S_ISDIR(st.st_mode):
                pending.append(entry.path)
            else:
                files, total = files + 1, total + st.st_size
    return {"bytes": total, "files": files, "newest": newest, "links": links, "unreadable": unreadable}


def size_text(n):
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{n} B"


def describe(place):
    """One measured place (handoff_temp's {kind, path, bytes, files, newest, links, unreadable}) as one line: the handoff's Temp block and a
    released board row's summary say it the same way."""
    when = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(place["newest"])) if place["newest"] else "no files"
    why = "".join(f", {n} {w}" for n, w in ((place["links"], "link(s) not followed"), (place["unreadable"], "unreadable")) if n)
    return f"{place['kind']} {place['path']} · {size_text(place['bytes'])} in {place['files']} files · newest {when}{why}"


def _delete(root):
    """Everything under the root except the two markers first (tmp\\, bt\\, anything else), then the markers, then the empty folder. A delete that fails
    on a held file stops before the markers go, so the root is still recognised and a later pass tries it again (f-r F5)."""
    with os.scandir(root) as it:
        payload = [e for e in it if e.name not in MARKERS]
    for entry in payload:
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, onexc=fence.clear_readonly)
        else:
            try:
                os.remove(entry.path)
            except PermissionError as err:
                fence.clear_readonly(os.remove, entry.path, err)
    for name in MARKERS:
        os.remove(pathlib.Path(root) / name)
    os.rmdir(root)


def _remove_one(root, chairs, chair, generation, now):
    """One retired root: prove it, measure it, delete it. -> the removed row, or None while it is not yet quiet. Raises OSError or TmpError
    for anything refused (a foreign marker, a link, an unreadable entry, a delete that left the folder behind)."""
    _check(root, chairs, chair, generation, done=True, now=now)
    before = measure(root)
    if before["links"] or before["unreadable"]:
        raise TmpError(f"{root}: holds {before['links']} link(s) and {before['unreadable']} unreadable entr(ies); not removed")
    if before["newest"] > now - RETAIN_S:
        return None
    _check(root, chairs, chair, generation, done=True, now=now)       # again, right before the delete
    _delete(root)
    if os.path.lexists(root):
        raise TmpError(f"{root}: still present after the delete")
    return {"chair": chair, "generation": generation, "bytes": before["bytes"], "files": before["files"]}


def sweep(chairs, now=None):
    """-> (removed, kept): rows {chair, generation, bytes, files} and {path, why}. A root goes only when it is a plain generation folder with a
    matching OWNER and DONE (retired), its newest write is older than RETAIN_S, and the checks pass again right before the delete. Anything
    else (unmarked, not retired, foreign, newer, a link) is kept with its reason and never touched. One bad root does not stop the rest."""
    now = time.time() if now is None else now
    removed, kept = [], []
    try:
        fence.plain(pathlib.Path(chairs))
        chair_names = sorted(e.name for e in os.scandir(chairs) if CHAIR.fullmatch(e.name))
    except (OSError, TmpError):
        return removed, kept
    for chair in chair_names:
        try:
            tmp = pathlib.Path(chairs) / chair / LEAF[0] / LEAF[1]
            names = sorted(e.name for e in os.scandir(tmp) if GEN_DIR.fullmatch(e.name))
        except OSError:
            continue
        for name in names:
            root, generation = tmp / name, int(name[1:])
            try:
                row = _remove_one(root, chairs, chair, generation, now)
            except (OSError, TmpError) as err:
                kept.append({"path": str(root), "why": str(err)})
            else:
                if row is None:
                    kept.append({"path": str(root), "why": "retired, not yet quiet for 24 h"})
                else:
                    removed.append(row)
    return removed, kept


def inside_bt(path, chairs, chair, generation):
    """b1: True only for `<chair's own root>\\bt\\<name>` or a path below it, as written AND as resolved (both must agree, so a link that leaves
    the root fails closed). The root itself, its tmp\\, OWNER.json and every other path are False."""
    try:
        root = root_of(chairs, chair, generation)
    except TmpError:
        return False
    if not isinstance(path, str) or not path or "\0" in path or not os.path.isabs(path):
        return False
    bt = root / "bt"

    def under(candidate):
        candidate = os.path.normcase(os.path.normpath(candidate))
        base = os.path.normcase(os.path.normpath(str(bt)))
        rest = candidate[len(base) + 1:].split(os.sep) if candidate.startswith(base + os.sep) else None
        return bool(rest) and BT_NAME.fullmatch(rest[0]) is not None

    return under(path) and under(os.path.realpath(path))
