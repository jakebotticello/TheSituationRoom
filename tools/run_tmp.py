"""One disposable temp root per test run, removed after the run reports (P23-265, orch#496). Used by tools/seam_run.py.

    root = make("seam")            BASE/<kind>-<UTC stamp>-<run id[:8]>/, with tmp/ and sb/ and OWNER.json; unique, never reused
    route(root)                    TEMP, TMP and TMPDIR -> <root>/tmp, and tempfile's cached dir reset, so every later mkdtemp lands inside
    problem = finish(root, outcome)   writes DONE.json; a green run's root is then removed. -> None, or one line saying what did not complete
    removed, kept = sweep()        removes COMPLETED roots (DONE.json present) more than RETAIN_S old; nothing else, however old

BASE is `<profile>/AppData/Local/Temp/tsar-seam`, short and outside every repo (so git never finds a checkout above a test's folder and a
repo workspace holds no secret root), never a caller's path or the inherited TEMP. Roots an earlier build left in `_scratch/run_tmp` are
not swept here. A root is only ever deleted after its path, its directory name,
its OWNER.json and (for a sweep) its DONE.json agree on one run id, and the same checks run again immediately before the delete. A root
with no DONE.json (a run still going, or killed) is never touched here. A removal that fails keeps the root and says so; it never changes
a test result.
"""
import json
import os
import pathlib
import re
import secrets
import shutil
import stat
import tempfile
import time
from collections import namedtuple


def profile_temp():
    """The user profile's own Temp, from USERPROFILE and never from the inherited TEMP, so the base sits outside every repo and a
    chair's own temp root (P23-274 G3, G4). It is not shorter than the old base, so it does not fix G2's path-length failures."""
    return pathlib.Path(os.path.expanduser("~")) / "AppData" / "Local" / "Temp"


ANCHOR = profile_temp()
BASE = ANCHOR / "tsar-seam"
RETAIN_S = 24 * 3600                                   # a completed root is ELIGIBLE this long after it finished; the next sweep takes it
KIND = re.compile(r"[a-z]{1,16}")
RUN_ID = re.compile(r"[0-9a-f]{32}")
NAME = re.compile(r"(?P<kind>[a-z]{1,16})-\d{8}T\d{6}-(?P<tail>[0-9a-f]{8})")
OUTCOMES = ("green", "red", "error")
MARKER_MAX = 4096
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)

Root = namedtuple("Root", "path run_id")


class RunTmpError(ValueError):
    pass


def _plain(path, directory):
    """lstat `path`: it must exist, be a directory (or a regular file), and be no symlink, junction or other reparse point."""
    try:
        st = os.lstat(path)
    except OSError as err:
        raise RunTmpError(f"{path}: cannot inspect ({err.strerror or type(err).__name__})") from None
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & _REPARSE:
        raise RunTmpError(f"{path}: a link or junction")
    if not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)):
        raise RunTmpError(f"{path}: not a {'directory' if directory else 'regular file'}")
    return st


def _marker(path):
    st = _plain(path, False)
    if st.st_size > MARKER_MAX:
        raise RunTmpError(f"{path}: marker over {MARKER_MAX} bytes")
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise RunTmpError(f"{path}: unreadable marker ({type(err).__name__})") from None
    if not isinstance(data, dict):
        raise RunTmpError(f"{path}: marker is not an object")
    return data


def _write(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _int(value, what):
    if type(value) is not int or value <= 0:
        raise RunTmpError(f"{what} is not a positive integer")
    return value


def _check(path, run_id=None, completed=False, now=None):
    """Prove `path` is a run root this tool made: a direct child of BASE with a good name, plain directories all the way (ANCHOR, BASE, the
    root), and an OWNER.json whose run id fills the name's tail (and equals `run_id` when given). `completed` also requires a DONE.json
    carrying that same run id, a known outcome and a finish time not in the future. -> (run id, finish time or None). Raises RunTmpError."""
    path = pathlib.Path(path)
    match = NAME.fullmatch(path.name)
    if match is None or os.path.normcase(str(path.parent)) != os.path.normcase(str(BASE)):
        raise RunTmpError(f"{path}: not a run root under {BASE}")
    _plain(ANCHOR, True), _plain(BASE, True), _plain(path, True)
    owner = _marker(path / "OWNER.json")
    rid = owner.get("run_id")
    if type(rid) is not str or not RUN_ID.fullmatch(rid) or rid[:8] != match["tail"] or owner.get("kind") != match["kind"]:
        raise RunTmpError(f"{path}: OWNER.json does not match the directory")
    if run_id is not None and rid != run_id:
        raise RunTmpError(f"{path}: OWNER.json run id is not this run's")
    _int(owner.get("started"), "started")
    if not completed:
        return rid, None
    done = _marker(path / "DONE.json")
    if done.get("run_id") != rid or done.get("outcome") not in OUTCOMES:
        raise RunTmpError(f"{path}: DONE.json does not match OWNER.json")
    finished = _int(done.get("finished"), "finished")
    if finished > (time.time() if now is None else now) + 300:
        raise RunTmpError(f"{path}: DONE.json finish time is in the future")
    return rid, finished


def _clear_readonly(func, path, error):
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _delete(path, run_id, completed, now=None):
    """The checks again, immediately before the delete, then the delete. rmtree unlinks a link or junction inside the tree and never follows it."""
    _check(path, run_id, completed, now)
    shutil.rmtree(path, onexc=_clear_readonly)
    if os.path.lexists(path):
        raise RunTmpError(f"{path}: still present after the delete")


def make(kind):
    """-> Root. A fresh directory under BASE; ANCHOR and BASE must be plain directories (BASE is created when absent)."""
    if not isinstance(kind, str) or not KIND.fullmatch(kind):
        raise RunTmpError("kind is 1-16 lowercase letters")
    _plain(ANCHOR, True)
    BASE.mkdir(exist_ok=True)
    _plain(BASE, True)
    run_id = secrets.token_hex(16)
    path = BASE / f"{kind}-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{run_id[:8]}"
    path.mkdir()                                                    # exist_ok False: a name is never reused
    try:
        (path / "tmp").mkdir()
        (path / "sb").mkdir()
        _write(path / "OWNER.json", {"run_id": run_id, "kind": kind, "started": int(time.time()), "pid": os.getpid()})
    except OSError:
        shutil.rmtree(path, ignore_errors=True)                     # only the directory this call just made
        raise
    return Root(path, run_id)


def env(root):
    return {key: str(root.path / "tmp") for key in ("TEMP", "TMP", "TMPDIR")}


def route(root):
    """Point this process and every child at the root's tmp/. tempfile caches its dir on first use, so the cache is reset as well."""
    os.environ.update(env(root))
    tempfile.tempdir = None


def finish(root, outcome):
    """Mark the run done, and remove a green run's root. Never raises; -> None, or the one line saying what did not complete (the root stays)."""
    try:
        if outcome not in OUTCOMES:
            raise RunTmpError(f"outcome {outcome!r} is not one of {OUTCOMES}")
        _check(root.path, root.run_id)
        _write(root.path / "DONE.json", {"run_id": root.run_id, "outcome": outcome, "finished": int(time.time())})
        if outcome == "green":
            _delete(root.path, root.run_id, True)
    except (OSError, RunTmpError) as err:
        return f"{type(err).__name__}: {err}; the root stays at {root.path}"
    return None


def sweep(now=None):
    """-> (removed names, [(name, reason)] kept). One bad root never stops the rest. An unmarked root is kept with its reason, never removed."""
    removed, kept = [], []
    now = time.time() if now is None else now
    try:
        names = sorted(e.name for e in os.scandir(BASE) if NAME.fullmatch(e.name))
    except FileNotFoundError:
        return removed, kept
    for name in names:
        path = BASE / name
        try:
            rid, finished = _check(path, completed=True, now=now)
            if finished > now - RETAIN_S:
                kept.append((name, "completed, not yet eligible"))
                continue
            _delete(path, rid, True, now)
            removed.append(name)
        except (OSError, RunTmpError) as err:
            kept.append((name, str(err)))
    return removed, kept
