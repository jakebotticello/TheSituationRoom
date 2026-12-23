"""room.install: put one accepted main commit's runtime where every room can run from it (oc#302, P21-1).

    python -m room.install [<ref>]    install <ref> (default main) and select it
    python -m room.install [<ref>] --restart <room-id>    select it, then accept a verified activation
    python -m room.install --status   what is selected, and what is installed
    python -m room.install [<ref>] --start-host    install and select it, then ensure and start a stopped or absent Steward task
    ... --runtime-cache <dir>         the Code Map runtime's downloads, used as given and never fetched into (default
                                      %LOCALAPPDATA%\\TSaR\\cache\\codeboard-runtime, which the install fills itself)
    python -m room.install --reclaim --keep <rollback sha> [--keep ...] [--max N] [--pre-launcher] [--execute]    report (dry run), or
                                      with --execute remove, old installed releases; see reclaim() for what is kept and the one accepted residual
    A successful plain install or accepted --restart then runs that reclaim itself (_reclaim_after, P23-268), keeping the new and the
    previously selected version; a refusal or failure of it is reported in the result's "reclaim" and never fails the install.

Layout under %LOCALAPPDATA%\\TSaR\\app\\:
    <sha>\\        one complete version: the tracked PAYLOAD of that commit plus an INSTALLED_REF file (room.coderef reads it)
    current.txt   one line, the selected sha; the next launch uses it, a running daemon keeps the version it started from
    python.txt    one line, the path of the Python that ran this install; every launcher below reads it (no fallback: a missing or invalid
                  file is launcher exit 4), written before any of them is published
    tsar_launch.exe  the one launcher every task names (P49-24): room/launcher_src/TsarLaunch.cs compiled here with the in-box csc, its
                      --selftest run, before anything is stopped or published; published before the pointer moves. It runs a room, the
                      Steward, and both restart helpers, so a stock Windows needs no WSH, VBScript or PowerShell to launch. `python -m
                      room.install` then moves a RUNNING Steward onto the selected version (room/switchboard_ctl.py); a stopped one stays stopped
    run_room.vbs, restart_room.vbs, run_switchboard.vbs, restart_switchboard.vbs  the pre-exe launchers: published only for a target that
                      has no launcher_src (a rollback below the exe line); a newer install leaves the ones already here for live legacy tasks
    canon_stdio.py  the canon forwarder's stable launcher (room/canon_stdio_launch.py), published the same way; client entries name it
    guest_stdio.py  the guest connector's stable launcher (room/guest_launch.py, P23-270), published the same way; an installed room's
                      connector entry names it instead of a release folder

A version is extracted beside the target, checked against git's own file list, then renamed into place, so <sha>\\ either
exists complete or not at all. current.txt flips only after that. Only a commit on main installs. An older version is never
rewritten, and only a reclaim with execute (`--reclaim --execute`, or the one the CLI runs after an install) ever deletes one. Installing a version that already exists changes nothing but the
selection. Every install and every reclaim holds one byte lock beside the app folder, so they never overlap.

The Code Map's two built folders, the page bundle (web/codeboard/assets) and the semantic worker (codeboard-runtime/
semantic), are each committed with a stamp naming the codeboard/ tree they were built from and the git blob id of every
file built (tools/codeboard_build.py). A folder whose stamp does not name its commit's codeboard/ tree and exactly the
files that commit holds there is left out of the install, and named on stderr and in the result's stale_bundle; nothing
else waits for a rebuild. The stamp proves the committed files are the listed ones, not that the build was honest. An
installed version that already holds such a folder is refused, never edited.

A commit that ships the semantic worker also ships the runtime manifest and gets node and the language servers beside it,
staged from the verified cache (room.codeboard_runtime_cache) before the version is renamed into place; a missing or
different download installs and selects nothing. The default cache is filled by the install itself (prepare: it fetches only
what is absent or different, so a complete cache needs no network, and a download that cannot complete is a named refusal);
a cache handed in with --runtime-cache is used as given, offline. Selecting an installed version needs no cache: its built folders are
compared with the commit's files, byte for byte (a new version too, before its rename), and node and the language servers
with its own manifest, as far as check_staged() goes (accidental change, not a rewritten record).
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

from . import codeboard_language_catalog, codeboard_runtime_cache, coderef, fence, room_tasks, switchboard_ctl

PAYLOAD = ("room", "web", "pushbroker", "canon/project", "canon/steward", "canon/anchors", "canon/manual", "vendor/tzdata")
# pushbroker: room.push_client imports it at boot;
# canon/steward: room.host's boot assets (service.REQUIRED); canon/anchors: reviewed per-room anchor cards, including the installed Steward's;
# canon/manual: the instruction manual's entries (P57-2), read by room.manual from the installed copy for every room.
MARKER = "INSTALLED_REF"
POINTER = "current.txt"
PYTHON_FILE = "python.txt"
LAUNCHER = "run_room.vbs"
HELPER = "restart_room.vbs"
EXE = "tsar_launch.exe"
EXE_SOURCE = "launcher_src/TsarLaunch.cs"       # its presence in a version means that version's task scripts accept the exe action
CSC = ("Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
STDIO_SOURCE = "canon_stdio_launch.py"
STDIO_LAUNCHER = "canon_stdio.py"
GUEST_SOURCE = "guest_launch.py"
GUEST_LAUNCHER = "guest_stdio.py"
TIMEOUT_S = 120
SHA = coderef.SHA
BUNDLE = "web/codeboard/assets"
SEMANTIC = "codeboard-runtime/semantic"
BUILT = {BUNDLE: "Codeboard unavailable", SEMANTIC: "Code Map semantics unavailable"}       # {built folder: what is lost}
STAMP_NAME = "SOURCE_TREE"               # in each built folder: stamp_text()
STAMP = f"{BUNDLE}/{STAMP_NAME}"
RUNTIME_DIR = "codeboard-runtime"
RUNTIME_MANIFEST = "codeboard/runtime-manifest.json"
RUNTIME_PAYLOAD = (SEMANTIC, RUNTIME_MANIFEST, "codeboard/THIRD_PARTY_NOTICES.md")   # only from a commit that ships SEMANTIC
GONE = ".gone-"                          # reclaim's rename-away prefix: .gone-<sha>.<pid>
RECENT_DAYS = 7                          # reclaim keeps a release installed within this many days ...
RECENT_KEEP = 5                          # ... and the newest this many, whatever their age
RECLAIM_MAX = 25                         # releases one reclaim run may remove
PRE_LAUNCHER = ("installed before the guest launcher: a guest connector pasted from it names this folder, and the room cannot see an app's "
                "config (--pre-launcher lifts this for one run, after every room's re-paste is recorded)")
RESIDUAL = ("The canon forwarders show no release, so a process started from an older one is protected only by the "
            "recency floor: after its release is removed it may hit an import failure, and restarting its session recovers it "
            "(an accepted, restart-recoverable availability residual; not every live consumer is protected)")


class InstallError(RuntimeError):
    pass


def _tsar_dir():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise InstallError("LOCALAPPDATA is not set")
    return pathlib.Path(base) / "TSaR"


def default_root():
    return _tsar_dir() / "app"


def default_cache():
    return _tsar_dir() / "cache" / "codeboard-runtime"


def stamp_text(tree, files):
    """A built folder's stamp: the codeboard/ tree it was built from, then `<git blob id> <name>` of every file in it but
    the stamp itself."""
    return "".join([f"{tree}\n", *(f"{files[name]} {name}\n" for name in sorted(files))])


def _git(repo, *args):
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"git {args[0]}: {exc}") from exc


def _resolve(repo, ref):
    done = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    sha = done.stdout.decode().strip()
    if done.returncode or not SHA.fullmatch(sha):
        raise InstallError(f"{ref!r} is not a commit in {repo}")
    ancestor = _git(repo, "merge-base", "--is-ancestor", sha, "main").returncode
    if ancestor == 1:
        raise InstallError(f"{sha} is not on main; only an accepted main commit is installed")
    if ancestor:
        raise InstallError(f"could not check that {sha} is on main")
    return sha


def _tracked(repo, sha):
    """-> {path: git blob id} of the payload `sha` holds."""
    done = _git(repo, "ls-tree", "-r", "-z", sha, "--", *PAYLOAD, *RUNTIME_PAYLOAD)
    if done.returncode:
        raise InstallError(f"git ls-tree: {done.stderr.decode(errors='replace').strip()}")
    rows = (row.split("\t", 1) for row in done.stdout.decode("utf-8").split("\0") if row)
    tracked = {name: about.split()[2] for about, name in rows}
    if not _ships_runtime(tracked):                    # a commit from before the runtime shipped installs as it did
        tracked = {name: oid for name, oid in tracked.items() if name not in RUNTIME_PAYLOAD}
    if not tracked:
        raise InstallError(f"{sha} has no payload files")
    return tracked


def _under(name, folder):
    return name.startswith(folder + "/")


def _ships_runtime(tracked):
    return any(_under(name, SEMANTIC) for name in tracked)


def _files(top):
    return {pathlib.Path(dirpath, name).relative_to(top).as_posix()
            for dirpath, _, names in os.walk(top) for name in names}


def _unproved(repo, sha, tracked):
    """-> {built folder: why this commit's copy is not proven}. A commit that ships none of a folder has nothing to prove;
    a missing or malformed stamp proves nothing."""
    found = _git(repo, "rev-parse", "--verify", "--quiet", f"{sha}:codeboard")
    if found.returncode not in (0, 1):                 # with --quiet, 1 is a commit with no codeboard/
        raise InstallError(f"git rev-parse {sha[:12]}:codeboard: exit {found.returncode} "
                           f"{found.stderr.decode(errors='replace').strip()}")
    tree = found.stdout.decode().strip()
    unproved = {}
    for folder, lost in BUILT.items():
        held = {name[len(folder) + 1:]: oid for name, oid in tracked.items() if _under(name, folder)}
        if not held:
            continue
        said = "it has no source stamp"
        if held.pop(STAMP_NAME, None):
            stamp = _git(repo, "cat-file", "blob", f"{sha}:{folder}/{STAMP_NAME}")
            if stamp.returncode:
                raise InstallError(f"git cat-file {folder}/{STAMP_NAME}: {stamp.stderr.decode(errors='replace').strip()}")
            text = stamp.stdout.decode("utf-8", errors="replace")
            if tree and text == stamp_text(tree, held):
                continue
            built = text.split("\n", 1)[0].strip()
            said = ("its stamp does not list exactly the files the commit holds there" if tree and built == tree
                    else f"its stamp names codeboard tree {built[:12]!r}")
        unproved[folder] = f"{lost}: {folder} is not proven current ({said}; {sha[:12]} has {tree[:12] or 'none'})"
    return unproved


def _extract(repo, sha, dest, expected, omit):
    # Only the payload roots this commit has: git archive refuses a pathspec that matches nothing, and a sha from before a
    # root existed (canon/steward, dfb02c9) must still install, a rollback included.
    roots = [root for root in (*PAYLOAD, *RUNTIME_PAYLOAD)
             if any(name == root or _under(name, root) for name in expected)]       # a root is a folder or one file
    left_out = [f":(exclude){folder}" for folder in omit if any(_under(folder, root) for root in roots)]
    done = _git(repo, "archive", "--format=tar", sha, "--", *roots, *left_out)
    if done.returncode:
        raise InstallError(f"git archive: {done.stderr.decode(errors='replace').strip()}")
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
        tar.extractall(dest, filter="data")
    if _files(dest) != expected.keys():
        raise InstallError(f"extracted files differ from git's list for {sha}; nothing installed")
    _check_built(dest, expected)
    (dest / MARKER).write_text(sha + "\n", encoding="ascii")


def _check_built(version, expected):
    """Refuse unless each built folder of `version` holds exactly the files `expected` ({path: git blob id}) has there,
    byte for byte. A stamp proves the commit, not an installed copy, and nothing re-reads one at launch."""
    for folder, lost in BUILT.items():
        want = {name: oid for name, oid in expected.items() if _under(name, folder)}
        have = {f"{folder}/{name}" for name in _files(version / folder)}
        for name in sorted(have | want.keys()):
            data = (version / name).read_bytes() if name in have else None
            if data is None or hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() != want.get(name):
                raise InstallError(f"{version}: {name} is not the commit's file; not selected. {lost}")


def _check_whole(version, sha, expected):
    try:
        marked = (version / MARKER).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        marked = None
    if marked != sha or not expected.keys() <= _files(version):
        raise InstallError(f"{version} exists but is not a complete install of {sha}; not overwriting it")
    _check_built(version, expected)


def _runtime(version, cache=None, fetch=False):
    """With `cache`, stage node and the language servers into a version still being built; then, and for an installed
    version without it, check them against that version's own manifest. `fetch` first fills the cache: prepare() downloads
    only what is absent or different, so a complete cache needs no network."""
    try:
        manifest = codeboard_language_catalog.read_manifest(version / RUNTIME_MANIFEST)
        if cache is not None:
            if fetch:
                print("install: preparing the Code Map runtime cache (a missing download needs internet)", file=sys.stderr)
                codeboard_runtime_cache.prepare(manifest, cache)
            codeboard_runtime_cache.stage(manifest, cache, version / RUNTIME_DIR)
        codeboard_runtime_cache.check_staged(manifest, version / RUNTIME_DIR)
    except codeboard_runtime_cache.FetchError as exc:             # before CacheError, its parent
        raise InstallError(f"Code Map runtime from the cache {cache}: {exc}; nothing was judged against its pin; not installed or "
                           "selected. Connect to the internet and run the install again (it fetches only what is missing), "
                           "or pass --runtime-cache <dir> holding the downloads") from exc
    except (codeboard_runtime_cache.CacheError, codeboard_language_catalog.Unavailable) as exc:
        where = f"installed {version}" if cache is None else f"from the cache {cache}"
        raise InstallError(f"Code Map runtime {where}: {exc}; not selected") from exc


def _publish(source, root, name):
    temp = root / f".{name}.{os.getpid()}"
    shutil.copyfile(source, temp)
    os.replace(temp, root / name)


def _csc():
    base = os.environ.get("SystemRoot")
    path = pathlib.Path(base, *CSC) if base else None
    if path is None or not path.is_file():
        raise InstallError(f"the in-box C# compiler is not at {path}; the launcher cannot be built. Nothing stopped, published or selected")
    return path


def _build_exe(version, root):
    """Compile the target's launcher source to a temp name in `root` and run its --selftest (it prints its own sha256), BEFORE anything
    live is touched; -> the temp path, or None for a target with no launcher source (a rollback below the exe line). A missing csc, a
    failed build or a selftest that disagrees with the file's own hash refuses by name and leaves no temp behind."""
    source = version / "room" / EXE_SOURCE
    if not source.is_file():
        return None
    csc = _csc()
    root.mkdir(parents=True, exist_ok=True)
    temp = root / f".{EXE}.{os.getpid()}.exe"
    try:
        try:
            done = subprocess.run([str(csc), "/nologo", "/target:winexe", "/optimize+", f"/out:{temp}", str(source)],
                                  capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise InstallError(f"launcher build: {type(exc).__name__}; nothing stopped, published or selected") from exc
        if done.returncode or not temp.is_file():
            raise InstallError(f"launcher build failed ({done.returncode}): {(done.stdout + done.stderr).strip()[-300:]}; "
                               "nothing stopped, published or selected")
        try:
            ran = subprocess.run([str(temp), "--selftest"], capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise InstallError(f"launcher selftest: {type(exc).__name__}; nothing stopped, published or selected") from exc
        own = hashlib.sha256(temp.read_bytes()).hexdigest()
        if ran.returncode or ran.stdout.strip() != own:
            raise InstallError(f"launcher selftest failed (exit {ran.returncode}, printed {ran.stdout.strip()[:80]!r}, file {own}); "
                               "nothing stopped, published or selected")
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return temp


def _rollback_gate(version, steward):
    """Still before any stop: a target with no launcher source cannot run an exe task action (its scripts accept only wscript), so if
    ANY registered task action is the exe form, the Steward's task or restart helper, or any registered room's task or helper, running
    or stopped, the install is refused by name. There is no exe -> VBS reverse path. Read-only (Controller.forms); the scripts come from
    this checkout, never from a target."""
    if (version / "room" / EXE_SOURCE).is_file():
        return
    try:
        found = [label for label, form in steward.forms().items() if form == "exe"]
    except switchboard_ctl.SwitchboardError as exc:
        raise InstallError(f"cannot read the registered task actions ({exc}); nothing stopped, published or selected") from exc
    if found:
        raise InstallError("rolling back below the exe launcher is refused: its task scripts cannot run an exe action "
                           f"({', '.join(found)} already use it); nothing stopped")


def _publish_exe(temp, root):
    """Rename-aside, then replace: a RUNNING tsar_launch.exe (every live task holds one) can be renamed but not overwritten. The aside
    is deleted when nothing runs it, else left for the next install to clear."""
    live = root / EXE
    aside = None
    if live.exists():
        aside = root / f".{EXE}.old.{time.time_ns()}"
        os.replace(live, aside)
    try:
        os.replace(temp, live)
    except OSError as exc:
        # The stable path must never stay absent: tasks name it and the Steward is already handed over. Put the old exe back.
        restored = "no previous exe to restore"
        if aside is not None:
            try:
                os.replace(aside, live)
                restored = "the previous exe is restored"
            except OSError as back:
                restored = f"RESTORING THE PREVIOUS EXE FAILED ({type(back).__name__}); it is at {aside}"
        raise InstallError(f"publishing {EXE} failed ({type(exc).__name__}); {restored}") from exc
    left = []
    for old in root.glob(f".{EXE}.old.*"):
        try:
            old.unlink()
        except OSError:
            left.append(old.name)                          # still running: reported, cleared by a later install, never a failure
    return left


def _publish_launcher(version, root, exe_temp=None):
    """Put the selected version's launcher at the stable path every installed room's tasks name, before the pointer moves.

    A version with launcher source publishes the compiled exe (`exe_temp`, built and selftested already) and NOT the .vbs: the ones
    already in `root` are never deleted, so live legacy tasks keep working until each migrates. A version without it (a rollback
    below the exe line, which the gate allows only while no task is in exe form) publishes the .vbs launchers as before; one that
    predates the helper launcher leaves the one already published, and install() refused the case where there is neither.

    The launcher and the pointer are two writes, not one: between them a launch reads the new launcher with the old pointer,
    which is the same shape as the old one."""
    left = []
    if exe_temp is not None:
        left = _publish_exe(exe_temp, root)
    else:
        _publish(version / "room" / LAUNCHER, root, LAUNCHER)
        if (version / "room" / HELPER).is_file():
            _publish(version / "room" / HELPER, root, HELPER)
        if (version / "room" / switchboard_ctl.LAUNCHER).is_file():      # the Steward task's stable launcher (P21-63)
            _publish(version / "room" / switchboard_ctl.LAUNCHER, root, switchboard_ctl.LAUNCHER)
        if (version / "room" / switchboard_ctl.HELPER).is_file():        # the Steward restart helper's launcher (G54)
            _publish(version / "room" / switchboard_ctl.HELPER, root, switchboard_ctl.HELPER)
    if (version / "room" / STDIO_SOURCE).is_file():                  # the canon forwarder's stable launcher; an older target keeps the published one
        _publish(version / "room" / STDIO_SOURCE, root, STDIO_LAUNCHER)
    if (version / "room" / GUEST_SOURCE).is_file():                  # the guest connector's stable launcher (P23-270); an older target keeps the published one
        _publish(version / "room" / GUEST_SOURCE, root, GUEST_LAUNCHER)
    return left


def _check_timezone(version, python, sha):
    """P56-10: before anything is stopped, published or selected, the interpreter that will run the host (the one recorded in python.txt) must
    resolve America/New_York from this version's own tree, or room.config dies at import and the host never answers. Runs the version's
    room/tzcheck.py as a script under -I, as the account running the install (the launcher's account). A target from before the check
    (a rollback) has no tzcheck.py and is not held to it."""
    script = version / "room" / "tzcheck.py"
    if not script.is_file():
        return
    try:
        done = subprocess.run([str(python), "-I", str(script)], capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallError(f"{sha} is installed but not selected; the time-zone check could not run under {python}: {exc}") from exc
    if done.returncode:
        detail = (done.stderr.strip().splitlines() or [f"exit {done.returncode}, no message"])[-1]
        raise InstallError(f"{sha} is installed but not selected; {detail}")




def _point(root, sha):
    temp = root / f".{POINTER}.{os.getpid()}"
    temp.write_text(sha + "\n", encoding="ascii")
    os.replace(temp, root / POINTER)


def interpreter():
    """-> the path of the Python running this install, or InstallError. Every launcher reads it from python.txt, and a VBS script reads
    ANSI, so a path with a quote or a non-ASCII character is refused here, by name, before anything is installed."""
    exe = sys.executable
    if not exe or not os.path.isabs(exe) or not os.path.isfile(exe):
        raise InstallError(f"the interpreter running room.install ({exe!r}) is not an absolute path to a file; nothing installed or selected")
    if '"' in exe or not exe.isascii():
        raise InstallError(f"the interpreter path {exe} has a quote or a non-ASCII character, which the launchers cannot read from "
                           f"{PYTHON_FILE}; run room.install with a Python at a plain ASCII path. Nothing installed or selected")
    return exe


def _publish_python(root, exe):
    temp = root / f".{PYTHON_FILE}.{os.getpid()}"
    temp.write_text(exe + "\n", encoding="ascii")
    os.replace(temp, root / PYTHON_FILE)


def read_python(root=None):
    """-> the interpreter path python.txt names, checked as the launchers check it (one absolute drive path, no quote, a file);
    InstallError says which check failed. No fallback: a missing file means room.install has not run."""
    path = pathlib.Path(root or default_root()) / PYTHON_FILE
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except FileNotFoundError:
        raise InstallError(f"{path} is missing; run room.install first") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise InstallError(f"{path} is unreadable: {type(exc).__name__}") from exc
    exe = lines[0].strip() if lines else ""
    if not re.fullmatch(r'[A-Za-z]:\\[^"]+', exe) or not os.path.isfile(exe):
        raise InstallError(f"{path} does not name an absolute path to an existing file; run room.install again")
    return exe


def current(root=None):
    """-> {"ref", "error"}: the selected version, or why there is none. ref None with error None means nothing is installed."""
    try:
        root = pathlib.Path(root or default_root())
    except InstallError as exc:
        return {"ref": None, "error": str(exc)}
    try:
        text = (root / POINTER).read_text(encoding="ascii")
    except FileNotFoundError:
        return {"ref": None, "error": None}
    except (OSError, UnicodeDecodeError) as exc:
        return {"ref": None, "error": f"{POINTER} unreadable: {type(exc).__name__}"}
    ref = text.strip()
    if not SHA.fullmatch(ref):
        return {"ref": None, "error": f"{POINTER} is not one full sha"}
    if not (root / ref / MARKER).is_file():
        return {"ref": None, "error": f"{POINTER} names {ref} but that version is not installed"}
    return {"ref": ref, "error": None}


@contextlib.contextmanager
def _locked(root, what):
    """Hold the one install lock, a byte lock on a file beside the app folder (not in it: its layout is pinned), so an install and a reclaim
    never overlap. The OS drops it when the process dies, so a crash leaves no stale lock; a second holder is refused, never waited on."""
    import msvcrt
    lock = root.with_name(f".{root.name}.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "ab") as held:
        held.seek(0)
        try:
            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise InstallError(f"another install or reclaim holds {lock}; {what} refused, nothing changed") from None
        try:
            yield
        finally:
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)


def install(ref="main", repo=None, root=None, steward=None, start_host=False, runtime_cache=None, force_host=False, ports=None):
    """_install under the install lock: a reclaim can never remove a release while it is being selected."""
    with _locked(pathlib.Path(root or default_root()), "install"):
        return _install(ref, repo, root, steward, start_host, runtime_cache, force_host, ports)


def _install(ref="main", repo=None, root=None, steward=None, start_host=False, runtime_cache=None, force_host=False, ports=None):
    """Install `ref` if it is not already, select it, and report the selection read back from disk. `ports` is what _resolve_ports chose (the CLI
    passes it, and the `steward` Controller was built with the same switchboard port); the result carries it.

    `steward` (room.switchboard_ctl.Controller; main() passes the real one, a library call and the tests none) moves a RUNNING
    Steward onto the new version: its read-only preflight runs after the version exists and BEFORE anything is published or
    selected, so a predictable refusal leaves the selection alone; the stop/ensure/start runs after the pointer flips, and a
    failure there names the selected sha and the live state and never undoes the selection. A running room.host is stopped by
    its own version's script before publication (the hand-over), and a hand-over failure selects nothing. `start_host` (the
    CLI's --start-host) also ensures and starts a stopped or absent Steward task; without it a stopped Steward stays stopped. `force_host` (the
    CLI's --force-host) moves a running host even when it already runs this version, so a changed machine config is read at its next boot."""
    repo = pathlib.Path(repo or coderef.ROOT)
    root = pathlib.Path(root or default_root())
    exe = interpreter()
    sha = _resolve(repo, ref)
    tracked = _tracked(repo, sha)
    has_exe = f"room/{EXE_SOURCE}" in tracked
    if not has_exe and f"room/{LAUNCHER}" not in tracked:
        raise InstallError(f"{sha} has no room/{LAUNCHER} or room/{EXE_SOURCE}; nothing installed or selected")
    if not has_exe and f"room/{HELPER}" not in tracked and not (root / HELPER).is_file():
        raise InstallError(f"{sha} has no room/{HELPER} and none is published; nothing installed or selected")
    unproved = _unproved(repo, sha, tracked)
    expected = {name: oid for name, oid in tracked.items() if not any(_under(name, folder) for folder in unproved)}
    runtime = _ships_runtime(tracked)
    version = root / sha
    if version.exists():
        for folder, why in unproved.items():
            if (version / folder).exists():             # the room would use it, and an installed version is never edited
                raise InstallError(f"{version} holds the unproved {folder}; not selected. {why}")
        _check_whole(version, sha, expected)
        if runtime:
            _runtime(version)
        action = "selected existing version"
    else:
        root.mkdir(parents=True, exist_ok=True)
        temp = pathlib.Path(tempfile.mkdtemp(prefix=f".tmp-{sha[:12]}-", dir=root))
        try:
            _extract(repo, sha, temp, expected, unproved)
            if runtime:
                _runtime(temp, pathlib.Path(runtime_cache or default_cache()), fetch=not runtime_cache)
            os.rename(temp, version)
        except BaseException:
            shutil.rmtree(temp, ignore_errors=True)
            raise
        action = "installed"
    stale = "; ".join(unproved.values())
    if stale:
        print(f"install: {stale}", file=sys.stderr)
    _check_timezone(version, exe, sha)                     # P56-10: before the build, any stop, publish or select
    exe_temp = _build_exe(version, root)                   # NEW 1: build and selftest before anything live is touched
    try:
        if steward is not None:
            _rollback_gate(version, steward)               # NEW 2: still before any stop
        plan = None
        if steward is not None:
            try:
                plan = steward.preflight(version, sha, start_host, force_host)
            except switchboard_ctl.SwitchboardError as exc:
                raise InstallError(f"{sha} is installed but not selected; Steward preflight: {exc}") from exc
        if steward is not None:
            try:
                steward.handover(plan)                     # a running host stops with its own script, last before publication
            except switchboard_ctl.SwitchboardError as exc:
                raise InstallError(f"{sha} is installed but not selected; Steward {exc}") from exc
        _publish_python(root, exe)                         # before any launcher: none may exist without the interpreter it runs
        left = _publish_launcher(version, root, exe_temp)
    finally:
        if exe_temp is not None:
            exe_temp.unlink(missing_ok=True)               # gone already once published
    _point(root, sha)
    result = {"action": action, "sha": sha, "current": current(root), **({"stale_bundle": stale} if stale else {})}
    if left:
        result["launcher_asides_left"] = left              # renamed-aside exes a live task still runs; the next install clears them
    if ports is not None:
        result["ports"] = ports
    if steward is not None:
        try:
            result["switchboard"] = steward.move(plan, version, sha)
        except switchboard_ctl.SwitchboardError as exc:
            raise InstallError(f"selected {sha}; {exc}") from exc
    return result


def product_proofs():
    """The identity proofs room.ports asks: the switchboard's /api/health names tsar-switchboard, the Steward room's /api/identity names `steward`.
    A refusal, a wrong identity or any other error is not this product (room.ports reads it as a stranger); a TIMEOUT is ports.Unprovable, since
    a host binds before it serves and may be the product still starting. The type comes from switchboard_ctl.HealthTimeout and the identity
    call's own TimeoutError, never from message text."""
    from . import local_http, ports, service

    def switchboard(port):
        try:
            return bool(switchboard_ctl._health(port))
        except switchboard_ctl.HealthTimeout as exc:
            raise ports.Unprovable(f"switchboard port {port} did not answer in time, so it cannot be told from this product still starting") from exc

    def steward(port):
        try:
            answer = local_http.identity(port, switchboard_ctl.PROBE_S)
        except OSError as exc:
            if isinstance(getattr(exc, "reason", exc), TimeoutError):
                raise ports.Unprovable(f"Steward port {port} did not answer in time, so it cannot be told from this product still starting") from exc
            raise
        return (answer or {}).get("room_id") == service.ID
    return {"switchboard": switchboard, "steward": steward}


def _resolve_ports():
    """P56-2: keep the switchboard's and the Steward's ports when each is free or held by this product (identity-proven), else choose and save a
    free one (room/ports.py); -> its report. main() runs this FIRST and hands the pair on explicitly (the Controller's port, install's `ports`,
    the reclaim's live check): no module constant is rebound, and a stranger on 8780 never reaches a probe. A held port is reported, never stopped."""
    from . import ports
    try:
        return ports.resolve(product_proofs())
    except ports.PortsError as exc:
        raise InstallError(f"nothing installed or selected; the host's ports: {exc}") from exc


def status(root=None):
    from . import ports
    root = pathlib.Path(root or default_root())
    versions = sorted(p.name for p in root.iterdir() if SHA.fullmatch(p.name)) if root.is_dir() else []
    try:
        saved = ports.load()
    except ports.PortsError as exc:
        saved = {"error": str(exc)}
    return {"current": current(root), "installed": versions, "ports": saved}


def _linked(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _raise(error):
    raise error


def _survey(version):
    """-> (files, bytes, linked) of one release folder by lstat, never through a link; a link or junction anywhere inside sets `linked`.
    A folder that will not list raises OSError: a partial count never stands for the whole."""
    files, size, linked = set(), 0, False
    for here, dirs, names in os.walk(version, followlinks=False, onerror=_raise):
        for name in list(dirs):
            if _linked(os.lstat(os.path.join(here, name))):
                linked = True
                dirs.remove(name)
        for name in names:
            st = os.lstat(os.path.join(here, name))
            if _linked(st):
                linked = True
                continue
            files.add(pathlib.Path(here, name).relative_to(version).as_posix())
            size += st.st_size
    return files, size, linked


def _known_extra(name, runtime):
    """A file the installer or a run leaves in a release beyond git's payload: the marker, bytecode caches, and (for a commit that ships
    the semantic worker) the staged node and language servers."""
    parts = name.split("/")
    return name == MARKER or (parts[-1].endswith(".pyc") and "__pycache__" in parts[:-1]) or (runtime and parts[0] == RUNTIME_DIR)


def _verify_release(repo, root, sha):
    """-> (why not, files, bytes): why is None when `root`/`sha` is a whole install of that commit whose every file is git's payload or a
    known extra, with no link inside. Anything else, or anything that cannot be read, gives the reason and the release is kept."""
    version = root / sha
    try:
        tracked = _tracked(repo, sha)
        unproved = _unproved(repo, sha, tracked)
        mark = os.lstat(version / MARKER)
        if _linked(mark) or not stat.S_ISREG(mark.st_mode):                # never read through a link
            return "its INSTALLED_REF is not a plain file", 0, 0
        marked = (version / MARKER).read_text(encoding="ascii").strip()
        files, size, linked = _survey(version)
    except (InstallError, OSError, UnicodeDecodeError) as exc:
        return f"cannot be proven an installer-made release: {exc}", 0, 0
    expected = {name for name in tracked if not any(_under(name, folder) for folder in unproved)}
    if marked != sha:
        return "its INSTALLED_REF does not name it", 0, 0
    if linked:
        return "it holds a link or junction", 0, 0
    if expected - files:
        return f"incomplete: {len(expected - files)} payload files missing", 0, 0
    extras = sorted(name for name in files - expected if not _known_extra(name, _ships_runtime(tracked)))
    if extras:
        return f"unrecognized extras: {extras[0]}" + (f" and {len(extras) - 1} more" if len(extras) > 1 else ""), 0, 0
    return None, len(files), size


def live_refs(entries=None, health=None, identity=None, ports=None):
    """-> {sha: why} for every release a registered room (`entries`, default the registry), the Steward host (8780, its health `version`) or
    the Steward room (8781) reports running, each asked on its own port. An answer that is missing, hung, from another room or naming no
    full sha raises: the run is refused, never narrowed. A port that REFUSES the connection is down and runs nothing: its next launch reads
    current.txt, which the install lock holds still. Windows reports a closed loopback port as refused only after ~2 s, so each identity probe
    gets switchboard_ctl.PROBE_S, not local_http's 2 s default: a refusal then arrives as a refusal, and a real hang still times out and refuses.
    (No room.switchboard import: no chair path may depend on it, and this is the CLI.)"""
    from . import local_http, registry, service, switchboard_port
    identify, found, failed = identity or local_http.identity, {}, []

    def probe(port):
        return identify(port, switchboard_ctl.PROBE_S)

    def check(who, port, call, field, room_id=None):
        """Ask one port; a refused one (None) runs nothing. Any other outcome that is not a full sha is recorded against `who` and its port."""
        try:
            answer = call(port)
        except (OSError, ValueError, switchboard_ctl.SwitchboardError) as exc:
            reason = getattr(exc, "reason", exc)
            failed.append(f"{who} port {port}: " + ("timed out" if isinstance(reason, TimeoutError) else
                                                    f"bad answer ({type(reason).__name__}: {str(reason)[:160]})"))
            return
        if answer is None:
            return
        if room_id is not None and answer.get("room_id") != room_id:
            failed.append(f"{who} port {port}: answers as {answer.get('room_id')!r}")
        elif not (isinstance(ref := answer.get(field), str) and SHA.fullmatch(ref)):
            failed.append(f"{who} port {port}: is up but reports no full sha")
        else:
            found.setdefault(ref, f"{who} port {port} runs it")
    try:
        rooms = (entries or registry.load)()
    except (OSError, ValueError, registry.RegistryError) as exc:
        raise InstallError(f"the room registry would not read ({exc}); no room was asked, nothing reclaimed") from exc
    for entry in rooms.values():
        check(f"room {entry['id']}", entry["port"], probe, "code_ref", entry["id"])
    ports = ports or {"switchboard": switchboard_port.PORT, "steward": service.PORT}      # an install that has just resolved them passes its pair
    check("host", ports["switchboard"], health or switchboard_ctl._health, "version")
    check("steward", ports["steward"], probe, "code_ref")
    if failed:
        raise InstallError(f"a running room or the host gave no usable identity ({'; '.join(failed)}); nothing reclaimed")
    return found


def _sweep(gone):
    """Delete one renamed-away release folder -> None, or why it did not all go."""
    try:
        shutil.rmtree(gone, onexc=fence.clear_readonly)
    except OSError as exc:
        return f"{type(exc).__name__}: {exc.strerror or exc}"
    return None if not gone.exists() else "still present after the delete"


def reclaim(root=None, repo=None, keep=(), execute=False, limit=RECLAIM_MAX, live=None, now=None, pre_launcher=False, ports=None):
    """Remove old installed releases from the app folder, under the install lock, and report what went and what was kept and why.
    A dry run (the default) reports the same table and removes nothing. Kept, first reason wins: the selected version; every `keep` sha (the
    rollback is NAMED by the caller, as nothing on disk records it, so none is a refusal); every release a registered room, the Steward host
    or the Steward room reports running (`live_refs`; an unreadable answer refuses the run); the newest RECENT_KEEP and anything installed in
    the last RECENT_DAYS; a release with no room/guest_launch.py (installed before the guest launcher, P23-270), because a guest connector
    pasted from one names that release folder and the app config is outside the room, so nothing here can rule the pin out. `pre_launcher`
    (--pre-launcher) lifts that one reason for ONE run: the caller confirms first that every re-paste of every room on this app folder,
    the Steward included, is recorded and that no older release has issued a connector since. It is never implied by `execute`.
    A release is removed only when `_verify_release` proves it a whole, exactly recognised installer-made copy. Each is
    renamed to .gone-<sha>.<pid> first, so a launch can never read a half-deleted folder and Windows refuses a folder some process holds
    as its cwd (kept: in use); only then is it deleted, and a delete that fails midway is `cleanup_failed`, never `removed`. current.txt
    and the live refs are re-read before every rename; a change stops the run. At most `limit` are removed per run.
    -> {dry_run, selected, would_remove | removed, kept, not_examined, bytes, cleanup_failed, errors, left_alone, note}."""
    repo, root, keep = pathlib.Path(repo or coderef.ROOT), pathlib.Path(root or default_root()), list(keep)
    if not keep or not all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in keep):
        raise InstallError("--keep takes full shas and at least one: the rollback is named by the caller, nothing on disk records it")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise InstallError("--max is a whole number from 1 to 500")
    with _locked(root, "reclaim"):
        selected = current(root)["ref"]
        if selected is None:
            raise InstallError("no readable selected version; nothing reclaimed")
        if missing := [sha for sha in keep if not (root / sha / MARKER).is_file()]:
            raise InstallError(f"--keep names a release that is not installed: {missing[0]}")
        protected = {selected: "selected (current.txt)", **{sha: "named as the rollback (--keep)" for sha in keep if sha != selected}}
        for ref, why in (live_refs(ports=ports) if live is None else live).items():
            protected.setdefault(ref, why)
        out = {"dry_run": not execute, "selected": selected, "kept": [], "not_examined": 0, "cleanup_failed": [], "errors": [],
               "left_alone": [], "bytes": 0, "note": RESIDUAL}
        plan = _plan(repo, root, protected, limit, now, out, pre_launcher)
        if not execute:
            return {**out, "would_remove": plan, "bytes": sum(item["bytes"] for item in plan)}
        _execute(root, plan, selected, live, out, ports)
        return out


def _plan(repo, root, protected, limit, now, out, pre_launcher=False):
    """Scan the app folder and -> the releases to remove, oldest first, at most `limit`; everything else goes into `out` (kept, left_alone,
    not_examined) with its reason."""
    stamps = {}
    for entry in sorted(root.iterdir()):
        if entry.name.startswith((".tmp-", GONE)):
            out["left_alone"].append(entry.name)
        elif SHA.fullmatch(entry.name):
            try:
                if _linked(os.lstat(entry)) or not entry.is_dir():
                    out["kept"].append({"sha": entry.name, "reason": "not a plain folder"})
                else:
                    stamps[entry.name] = os.lstat(entry / MARKER).st_mtime
            except OSError:
                out["kept"].append({"sha": entry.name, "reason": "no INSTALLED_REF: not a release the installer made"})
    cutoff = (time.time() if now is None else now) - RECENT_DAYS * 86400
    newest = set(sorted(stamps, key=stamps.get, reverse=True)[:RECENT_KEEP])
    plan = []
    for sha in sorted(stamps, key=stamps.get):                             # oldest first
        why = protected.get(sha) or (f"one of the newest {RECENT_KEEP}" if sha in newest else
                                     f"installed within {RECENT_DAYS} days" if stamps[sha] >= cutoff else
                                     None if pre_launcher or (root / sha / "room" / GUEST_SOURCE).is_file() else PRE_LAUNCHER)
        if why:
            out["kept"].append({"sha": sha, "reason": why})
        elif len(plan) >= limit:
            out["not_examined"] += 1
        else:
            reason, files, size = _verify_release(repo, root, sha)
            if reason:
                out["kept"].append({"sha": sha, "reason": reason})
            else:
                plan.append({"sha": sha, "files": files, "bytes": size})
    return plan


def _execute(root, plan, selected, live, out, ports=None):
    """Rename each planned release away, then delete it, re-reading current.txt and the live refs before every rename; results go into `out`."""
    out["removed"] = []
    for item in plan:
        sha = item["sha"]
        try:
            if current(root)["ref"] != selected or sha in (live_refs(ports=ports) if live is None else live):
                raise InstallError("the selection or a running release changed")
        except InstallError as exc:
            out["errors"].append(f"stopped before {sha}: {exc}")
            break
        gone = root / f"{GONE}{sha}.{os.getpid()}"
        try:
            os.rename(root / sha, gone)
        except OSError as exc:
            out["kept"].append({"sha": sha, "reason": f"in use: the rename was refused ({exc.strerror or type(exc).__name__})"})
            continue
        if why := _sweep(gone):
            out["cleanup_failed"].append({"name": gone.name, "sha": sha, "error": why})
        else:
            out["removed"].append(item)
    out["bytes"] = sum(item["bytes"] for item in out["removed"])
    if current(root)["ref"] != selected:
        out["errors"].append("current.txt changed during the run")


def _reclaim_after(result, previous):
    """The CLI's cleanup after an install (P23-268): reclaim, executing, keeping the version just selected and `previous`, the one selected
    before it (None: nothing). Defaults only: the recency floor, the live refs and the pre-launcher guard all stand, and --pre-launcher is
    never passed here. -> a compact report that carries RESIDUAL, or {"error"} when the run was refused or failed: the install, or an
    activation already accepted, stands either way. An accepted --restart has not finished restarting, so a room may still answer with its
    old release (kept) or be down (runs nothing); a probe that cannot tell refuses the run."""
    keep = [result["sha"], *([previous] if previous and previous != result["sha"] else [])]
    try:
        out = reclaim(keep=keep, execute=True, ports=result.get("ports"))
    except (InstallError, OSError) as exc:
        print(f"install: reclaim after the install refused: {exc}", file=sys.stderr)
        return {"error": str(exc), "note": RESIDUAL}
    reasons = {}
    for row in out["kept"]:
        reasons[row["reason"]] = reasons.get(row["reason"], 0) + 1
    return {"removed": len(out["removed"]), "bytes": out["bytes"], "kept": len(out["kept"]), "kept_by_reason": reasons,
            "not_examined": out["not_examined"], "cleanup_failed": out["cleanup_failed"], "errors": out["errors"], "note": out["note"]}


def activate(room_id, ref="main", repo=None, root=None, steward=None, runtime_cache=None, ports=None):
    """From a source checkout, select one version and hand activation to the independent restart helper."""
    repo = pathlib.Path(repo or coderef.ROOT).resolve()
    source = _git(repo, "rev-parse", "--show-toplevel")
    if source.returncode or pathlib.Path(source.stdout.decode().strip()).resolve() != repo:
        raise InstallError(f"activation needs a source checkout at {repo}")
    try:
        room_tasks.activation_preflight(room_id)
    except (room_tasks.RoomTaskError, room_tasks.registry.RegistryError, OSError) as exc:
        raise InstallError(f"activation {room_id} preflight: {exc}") from exc
    result = install(ref, repo=repo, root=root, steward=steward, runtime_cache=runtime_cache, ports=ports)
    sha = result["sha"]
    try:
        launched = room_tasks.launch_restart(room_id, expected_sha=sha)
    except Exception as exc:
        phase = room_tasks._failure_phase(room_id, str(exc))
        raise InstallError(f"selected {sha}; activation {room_id} launch failed, observed {phase}: {exc}") from exc
    return {"sha": sha, "room_id": room_id, "op_id": launched["op_id"], "state": "accepted",
            **({"stale_bundle": result["stale_bundle"]} if "stale_bundle" in result else {}), **({"ports": ports} if ports is not None else {})}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("ref", nargs="?", default="main")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--restart", metavar="ROOM_ID", help="from the source checkout: install and accept a named-room activation")
    parser.add_argument("--start-host", action="store_true",
                        help="also ensure and start the Steward task when it is stopped or absent (an explicit operator act)")
    parser.add_argument("--force-host", action="store_true",
                        help="also move a running Steward that already runs this version (a changed machine config applies at its next boot)")
    parser.add_argument("--runtime-cache", metavar="DIR", help="the folder holding the Code Map runtime's downloads, used as given and never fetched into "
                        "(without it the install fills its default cache)")
    parser.add_argument("--reclaim", action="store_true", help="report which old installed releases could be removed (a dry run); with --execute, remove them")
    parser.add_argument("--execute", action="store_true", help="with --reclaim: really remove")
    parser.add_argument("--keep", metavar="SHA", action="append", default=[], help="with --reclaim: a release to keep, the rollback; required, repeatable")
    parser.add_argument("--max", metavar="N", type=int, default=RECLAIM_MAX, help=f"with --reclaim: releases removed per run (default {RECLAIM_MAX})")
    parser.add_argument("--pre-launcher", action="store_true", help="with --reclaim: also remove releases installed before the guest launcher, for this run "
                        "only; first confirm every room's guest re-paste is recorded (never implied by --execute)")
    args = parser.parse_args(argv)
    if args.reclaim:
        if args.ref != "main" or args.status or args.restart or args.start_host or args.force_host or args.runtime_cache:
            parser.error("--reclaim takes no ref and no other action flag")
        try:
            print(json.dumps(reclaim(keep=args.keep, execute=args.execute, limit=args.max, pre_launcher=args.pre_launcher), sort_keys=True))
        except (InstallError, OSError) as exc:
            print(f"install: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.execute or args.keep or args.max != RECLAIM_MAX or args.pre_launcher:
        parser.error("--execute, --keep, --max and --pre-launcher belong to --reclaim")
    if args.status and args.restart:
        parser.error("--status cannot be combined with --restart")
    if (args.start_host or args.force_host) and (args.status or args.restart):
        parser.error("--start-host and --force-host are for a plain install only")
    if args.runtime_cache and args.status:
        parser.error("--status takes no --runtime-cache")
    cache = {"runtime_cache": args.runtime_cache} if args.runtime_cache else {}
    previous = None if args.status else current()["ref"]                 # read before the install moves it: the rollback _reclaim_after keeps
    try:
        chosen = None if args.status else _resolve_ports()      # FIRST (P56-2): before any probe, so a stranger on 8780 never refuses the install
        steward = None if args.status else switchboard_ctl.Controller(default_root(), port=chosen["switchboard"])   # the CLI moves a running Steward; --status touches nothing
        result = status() if args.status else activate(args.restart, args.ref, steward=steward, ports=chosen, **cache) if args.restart \
            else install(args.ref, steward=steward, start_host=args.start_host, force_host=args.force_host, ports=chosen, **cache)
    except (InstallError, OSError) as exc:
        print(f"install: {exc}", file=sys.stderr)
        return 1
    if not args.status:
        result["reclaim"] = _reclaim_after(result, previous)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
