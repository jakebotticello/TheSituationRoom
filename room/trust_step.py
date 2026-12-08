"""P46-14 (G119): the Create Room flow's trust step. Claude Code stops a seat at its folder-trust dialog until the project's entry in
~/.claude.json says it was accepted, and a new room's folder is its own git root, so no parent folder's trust covers it. This step sets that
key (and the external-import one below), for every create's project root: built NEW, filled (an existing git repo), or left alone by scaffold false (owner D1 room:1035832 and
room:1036014 "Always trust the repo" reverse D5's "never a fill or adopt", so no create's room stalls at the dialog; the root must still be a proven git root). Runs after the
registry step and BEFORE the task step: the new room's own daemon starts its roster
seats when it starts (stew#3: orch and desk panes at 12:36:17Z, two minutes before boot read done, room:1011856), and Claude reads the trust
state at its own start, so a key written after a pane opens does not clear that dialog. The owner's D5 (room:1013719) is the permission;
revw's conditions (1012976) are the shape:

    path    ~/.claude.json (CLAUDE_CONFIG_DIR's when that is set).  keys  projects[<git root>].hasTrustDialogAccepted = true and
            projects[<git root>].hasClaudeMdExternalIncludesApproved = true (the external-@import prompt; orch 1017813, revw 1017763),
            and one TOP-LEVEL key, hasCompletedClaudeInChromeOnboarding = true (owner D2 room:1283400, revw 1282174): the user's own
            global setting, without which a --chrome pane on a fresh install waits at the Claude in Chrome intro (walk-006 1281740);
            and ONBOARD_KEY (hasCompletedOnboarding) = true, only when the file has none (orch 1392060)
    writer  this daemon only. The file is parsed whole in memory (it also holds account and MCP fields), and nothing from it is ever logged,
            echoed or put in an error: the echo is the outcome word and the key names.
    safe    every other value is kept as parsed and compared with the old file's on the temp copy BEFORE the replace (afterwards the step's
            readback reads only this step's keys, since another session may have written meanwhile); the file is replaced atomically from a temp
            file in its own folder; its hash and size are checked just before the replace and one retry follows a move, then a named refusal
            that writes nothing. No second copy of the file is made: the temp file is the replace's own and is gone once it runs. A failed
            cleanup is named in the refusal (a temp copy may remain), never hidden. A missing, unreadable or malformed file is a named
            refusal, never created.
    left    the gap between the last check and the replace call (the check is repeated before every retry of a held-open replace): Claude takes
            no lock, so a live session's write in that gap is lost.
    limit   green proves this step's keys in this daemon's file, not Claude's lookup: a folder reached through a junction, a subst drive or a
            different letter case, or a CLAUDE_CONFIG_DIR that differs in the panes, is not seen by the readback. The live Create walk is the proof.
            The replace returning ("set") means the file was replaced, not that the dialog is cleared.

hasClaudeMdExternalIncludesApproved is named by public Claude Code issue reports (not official docs), so it is unproved until a fresh Create's
orch and desk panes clear both prompts and show the OWNER-RULES/OWNER-STACK imports loaded; no ...WarningShown key is written. `KEYS` is the one
per-project constant that grows if the walk shows another prompt. The Chrome intro key is named from strings in the installed claude.exe
(engi36 1281926); whether setting it first suppresses the intro is unproved until a fresh walk. Codex is deferred.
"""
import copy
import hashlib
import json
import os
import pathlib
import subprocess
import tempfile
import time

from . import roomconfig, roster_seed
from .create_flow import Step, StepError, done, failed, skipped, waiting
from .scaffold_step import boot_stamp

FILE_NAME = ".claude.json"
KEYS = ("hasTrustDialogAccepted", "hasClaudeMdExternalIncludesApproved")      # the second: public Claude Code issue reports, not docs; the live walk is the proof
CHROME_KEY = "hasCompletedClaudeInChromeOnboarding"      # top level, never under a project
ONBOARD_KEY = "hasCompletedOnboarding"      # top level, added only when absent, never changed (orch 1392060): `claude auth login` may not set it, and a hidden pane would wait at the first-run screen. From public reports; the live walk is the proof
SET_KEYS = (*KEYS, CHROME_KEY, ONBOARD_KEY)               # every key name the echo carries
PROJECTS = "projects"
READ_TRIES = 2                 # the read, then one retry when the file moved before the replace
REPLACE_TRIES, REPLACE_WAIT_S = 5, 0.05      # a session may hold the file open for a moment (Windows)
NAME = "~/.claude.json"        # the only name any message carries: never the user's path, never a value from the file
LATER = ("task", "boot", "seats")             # steps that start panes: trust written after any of them has advanced clears nothing
RESIDUE = "; a temp copy may remain beside it"      # fixed text: a temp file that could not be removed is named, never its path


class TrustRefused(RuntimeError):
    """A named refusal that wrote nothing. The text is fixed: it carries no part of the file."""


def config_path(env=None, home=None):
    env = os.environ if env is None else env
    base = env.get("CLAUDE_CONFIG_DIR")
    return pathlib.Path(base) / FILE_NAME if base else pathlib.Path(home or pathlib.Path.home()) / FILE_NAME


def _read(path):
    """-> (raw bytes, parsed object). Refuses, by name, a file that is missing, unreadable, not UTF-8 JSON, not an object, or whose projects
    value is not an object."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise TrustRefused(f"{NAME} is missing; the room does not create it, so trust was not written") from None
    except OSError as exc:
        raise TrustRefused(f"{NAME} will not read ({type(exc).__name__}); trust was not written") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TrustRefused(f"{NAME} is not valid JSON; trust was not written") from None
    if not isinstance(data, dict) or not isinstance(data.get(PROJECTS, {}), dict):
        raise TrustRefused(f"{NAME} does not hold a projects object; trust was not written")
    return raw, data


def _stamp(raw):
    return len(raw), hashlib.sha256(raw).digest()


def _entry(data, root):
    entry = (data.get(PROJECTS) or {}).get(root)
    if entry is not None and not isinstance(entry, dict):
        raise TrustRefused(f"{NAME}'s entry for this folder is not an object; trust was not written")
    return entry


def _trusted(data, root):
    """True only when there is nothing left to write: KEYS under `root` and the top-level CHROME_KEY are true, and ONBOARD_KEY is there
    (whatever it says)."""
    entry = _entry(data, root)                  # first, so a malformed entry is refused whatever the top-level key says
    return isinstance(entry, dict) and all(entry.get(key) is True for key in KEYS) and data.get(CHROME_KEY) is True and ONBOARD_KEY in data


def _others(data, root, added=()):
    """`data` with this step's keys removed, the top-level CHROME_KEY, the top-level keys `added` by this write and KEYS under `root` (the
    entry itself when that leaves it empty, and `projects` when that leaves it empty): what must be unchanged. An absent `projects` and an
    empty one read the same, so adding the first project compares equal."""
    clone = copy.deepcopy(data)
    for key in (CHROME_KEY, *added):
        clone.pop(key, None)
    projects = clone.get(PROJECTS)
    entry = projects.get(root) if isinstance(projects, dict) else None
    if isinstance(entry, dict):
        for key in KEYS:
            entry.pop(key, None)
        if not entry:
            del projects[root]
    if projects == {}:
        del clone[PROJECTS]
    return clone


def _drop(temp):
    """Remove the temp copy. -> "" when it is gone, else RESIDUE for the refusal to carry (the primary failure stays first)."""
    try:
        temp.unlink(missing_ok=True)
    except OSError:
        return RESIDUE
    return ""


def _temp_copy(path, data):
    """The new content in a temp file beside `path`, flushed to disk. -> the temp path."""
    try:
        fd, name = tempfile.mkstemp(prefix=".claude-trust-", suffix=".tmp", dir=path.parent)
    except OSError as exc:
        raise TrustRefused(f"a temp file beside {NAME} could not be made ({type(exc).__name__}); trust was not written") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
    except (OSError, ValueError) as exc:                 # a text error can quote a value from the file, so only the type is named
        raise TrustRefused(f"the new {NAME} could not be written ({type(exc).__name__}); trust was not written{_drop(pathlib.Path(name))}") from None
    except BaseException:
        _drop(pathlib.Path(name))
        raise
    return pathlib.Path(name)


def _load(temp):
    """The temp copy parsed back, for the compare-before-replace. A read failure is a fixed-text refusal: an OSError text carries the path."""
    try:
        return json.loads(temp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TrustRefused(f"the new {NAME} could not be read back ({type(exc).__name__}); trust was not written") from None


class _Moved(Exception):
    """The file changed since it was read: never raised past `trust`, which re-reads once and then refuses by name."""


def _replace(temp, path, replace, unmoved):
    """Replace `path` with `temp`, checking `unmoved()` before EVERY attempt, so a session's edit during a held-open wait is never overwritten
    (revw 1014727): the window left is one check to one replace call, not the whole retry wait."""
    for attempt in range(REPLACE_TRIES):
        if not unmoved():
            raise _Moved
        try:
            return replace(temp, path)
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise TrustRefused(f"{NAME} is held open by another process; trust was not written") from None
            time.sleep(REPLACE_WAIT_S)
        except OSError as exc:
            raise TrustRefused(f"{NAME} could not be replaced ({type(exc).__name__}); trust was not written") from None


def trust(root, path=None, replace=os.replace):
    """Set this step's keys true: KEYS for the project `root` (the git root string, as git prints it), the top-level CHROME_KEY and, only
    when the file has none, ONBOARD_KEY.
    -> {"trust": "set"|"already", "keys": [...]}; raises TrustRefused, having written nothing, for every other outcome. "set" means the
    replace completed; whether the keys are there is the readback's to prove (another session may write in between). `replace` is the
    injected atomic replace (tests)."""
    path = pathlib.Path(path) if path else config_path()
    for attempt in range(READ_TRIES):
        raw, old = _read(path)
        if _trusted(old, root):
            return {"trust": "already", "keys": list(SET_KEYS)}
        new = copy.deepcopy(old)
        new.setdefault(PROJECTS, {}).setdefault(root, {}).update({key: True for key in KEYS})
        new[CHROME_KEY] = True
        added = () if ONBOARD_KEY in old else (ONBOARD_KEY,)
        new.setdefault(ONBOARD_KEY, True)
        temp = _temp_copy(path, new)

        def unmoved(raw=raw):
            try:
                return _stamp(path.read_bytes()) == _stamp(raw)
            except OSError:
                return False
        try:
            written = _load(temp)
            if _others(written, root, added) != _others(old, root, added) or not _trusted(written, root):
                raise TrustRefused(f"the new {NAME} did not read back as the old one plus this step's keys; nothing was written")
            _replace(temp, path, replace, unmoved)
        except _Moved:                                               # moved since the read: redo once, then refuse
            residue = _drop(temp)
            if attempt + 1 < READ_TRIES and not residue:
                continue
            raise TrustRefused(f"{NAME} changed while it was being read; trust was not written{residue}") from None
        except TrustRefused as exc:                                  # the primary refusal stands; a cleanup failure is added to it, never replaces it
            raise TrustRefused(f"{exc}{_drop(temp)}") from None
        except BaseException:
            _drop(temp)
            raise
        return {"trust": "set", "keys": list(SET_KEYS)}    # the replace consumed the temp; the step's readback proves the keys afterwards


def read_trusted(root, path=None):
    """True/False for this step's keys (this root's entry and the top-level one), None when the file will not read. Never raises, never
    returns a value from the file."""
    try:
        return _trusted(_read(pathlib.Path(path) if path else config_path())[1], root)
    except TrustRefused:
        return None


def git_root(project_dir, run=subprocess.run):
    """The folder's git top level as git prints it, proved to be the folder itself; StepError 409 otherwise."""
    try:
        top = run(["git", "-C", str(project_dir), "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8",
                  errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StepError(409, f"git could not read the folder's root ({type(exc).__name__}); trust was not written") from None
    found = (top.stdout or "").strip()
    if top.returncode != 0 or not found or os.path.normcase(os.path.realpath(found)) != os.path.normcase(os.path.realpath(project_dir)):
        raise StepError(409, "the folder is not its own git root, so no trust entry was written")
    return found


def built_new(ctx):
    """True only when this create's scaffold built the folder NEW (D5, revw 1016669): the scaffold step's record is done or kept, its actual
    outcome (`applied.mode`, which scaffold.scaffold reads from the folder at apply, so a stale intent cannot pass) is "new", and its intent
    is "new" or a "resume" of this create's own scaffold (canon/BOOT.md stamped with this create_id). A fill or adopt of an existing repo, an
    unstamped or foreign resume, a resume adopted after a crash (its applied mode is the intent's, so it proves nothing), and a `kept` record
    that has no intent are all False. Only Discard's folder rule reads this now (create_discard): the trust step trusts every create, but a
    filled repo is never moved, so this stays new-only."""
    row = ctx.prior("scaffold") or {}
    intent, applied = row.get("intent") or {}, row.get("applied") or {}
    if row.get("state") not in ("done", "kept") or applied.get("mode") != "new":
        return False
    return intent.get("mode") == "new" or (intent.get("mode") == "resume" and boot_stamp(ctx.form["project_dir"]) == ctx.create_id)


def no_claude_seat(ctx):
    """True only when the roster the registry step wrote for this room reads back and holds no Claude chair. No record, no seed or one that
    will not read is False, so trust runs as it did, with its own refusals."""
    entry = ((ctx.prior("registry") or {}).get("applied") or {}).get("entry")
    if not entry:
        return False
    try:
        chairs = roster_seed.load(entry["room_home"], entry["project_dir"], roomconfig.current())
    except roomconfig.RoomConfigError:
        return False
    return bool(chairs) and all(chair.vendor != "claude" for chair in chairs.values())


class TrustStep(Step):
    """prepare: every create's project root (owner 1036014 "Always trust the repo", after D1 1035832: built new, filled, or scaffold false),
    only before the task, boot and seats steps have advanced, and only its proven git root; a room whose seeded roster has no Claude chair is
    skipped before ~/.claude.json is touched (a Codex-only PC has none, and its room never started). apply: trust(). The readback reads the keys again,
    and the verdict is green only on them. Echo: the outcome word and the key names, never a path or a value."""
    name = "trust"

    def __init__(self, path=None, run=subprocess.run, replace=os.replace):
        self.path, self.run, self.replace = path, run, replace

    def prepare(self, ctx):
        if ctx.form.get("start_now", True) is not True:        # P49-27, the task step's own test: a paused create touches nothing of the person's (their Claude config included) until Resume
            return waiting("paused: start-now is off; Resume to write the folder's trust and start the room")
        if any((ctx.prior(name) or {}).get("state", "pending") != "pending" for name in LATER):
            return skipped("the task, boot or seats step has already advanced, so trust is not written this late")
        if no_claude_seat(ctx):
            return skipped(f"no seat of this room runs on Claude, so {NAME} is not touched")
        return {"root": git_root(ctx.form["project_dir"], self.run)}

    def apply(self, ctx, intent):
        try:
            return trust(intent["root"], self.path, self.replace)
        except TrustRefused as exc:
            raise StepError(409, str(exc)) from None

    def readback(self, ctx, intent):
        return {"trusted": read_trusted(intent["root"], self.path)}

    def verdict(self, ctx, intent, applied, observed):
        if observed.get("trusted") is True:
            return done({"trust": applied.get("trust"), "keys": applied.get("keys", list(SET_KEYS))})
        return failed(f"a key this step writes is not in {NAME} after the write" if observed.get("trusted") is False
                      else f"{NAME} could not be read back; trust is not proved", {"status": 409})
