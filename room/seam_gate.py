"""The focused-test-run gate (oc g184 room:171705, REV room:170328 and 171690): an ENG chair's exact
`SEAM_WT=<repo>/_scratch/wt/<name> SEAM_RUN_ID=<32 hex> python <repo>/tools/seam_run.py room.tests.<m>...` is allowed
without asking @VAL when the worktree is bound to that chair, the room has recorded the run, and the chair's last run there
was reported. Everything else stays an @VAL ask.

    candidate(...)     the exact-grammar parse and the ownership check: ({wt, modules, nonce}, None) or (None, why)
    Ledger.issue(...)  the one atomic write of a run, refusing a reused nonce and (for an auto-issue) an unreported last run
    Ledger.take(...)   the open row for a tool_use_id, once, when its PostToolUse fires
    check(...)         the receipt tools/seam_run.py wrote for that nonce, against the ledger row

The nonce is a correlation key chosen by the chair, not a credential. The receipt is written by the process that runs
chair-controlled tests, so it cannot testify against a hostile test (hypothetical class: our own chairs, our own tests).
"""
import datetime
import json
import os
import re
import threading

from . import config, jsonstore, resolve, roles, worktrees
from .rules import NOT_SIMPLE, TEST_MODULE, _is, _plain_path

PATH = config.STATE / "seam_runs.json"
NONCE = re.compile(r"^[0-9a-f]{32}$")
MAX_MODULES = 10
KEEP = 200                      # reported rows kept, newest by sequence number
GRACE_S = 1200                  # P54-9: how long a run's receipt may be missing at PostToolUse before the row closes no_receipt
MISSING = "no readable receipt at "     # check()'s reason for an absent or unreadable file; the only one a later poll can still cure


def receipts_dir():
    return config.SOURCE_ROOT / "_scratch" / "desk" / "seam_receipts"


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


RECOVERY_FIELDS = {"chair": str, "tool_use_id": str, "via": str, "issued_at": str, "modules": list}     # what closing a row reads


def row_problem(row):
    """The first field `_seam_close` reads that this open or no_receipt row lacks or holds as the wrong type, named; else None.
    open_rows checks only nonce, wt and state, which is all the park gate needs."""
    for field, kind in RECOVERY_FIELDS.items():
        if not isinstance(row.get(field), kind):
            return f"row {row.get('nonce')} has no usable {field}"
    return None


def age_s(row):
    """Seconds since the row was issued. An unreadable stamp is a row open forever, so it never sits in its grace."""
    try:
        return (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(row["issued_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return float("inf")


def candidate(tool, tool_input, cwd, chair, held):
    """-> ({wt, modules, nonce}, None) for the exact grammar, from an ENG chair, naming a worktree the Desk bound to it;
    else (None, why). `wt` is the worktree's directory name in lower case (the resolver's canonical case)."""
    if tool != "Bash" or not roles.has_behavior(held, "builds") or not chair:
        return None, "not an ENG chair's Bash call"
    command = (tool_input or {}).get("command")
    if not isinstance(command, str) or NOT_SIMPLE.search(command):
        return None, "not one plain command"
    try:
        raws = [w for w, _ in resolve.shell_words(command)]
    except ValueError:
        return None, "the command does not tokenise"
    if len(raws) < 5 or not raws[0].startswith("SEAM_WT=") or not raws[1].startswith("SEAM_RUN_ID="):
        return None, "not the SEAM_WT then SEAM_RUN_ID prefix"
    nonce = raws[1][len("SEAM_RUN_ID="):]
    repo = config.SOURCE_ROOT
    if not NONCE.match(nonce):
        return None, "SEAM_RUN_ID is not 32 lower-case hex characters"
    if resolve.verb_of(raws[2]) != "python" or re.search(r"[\\/\"]", raws[2]) or \
            not _is(raws[3], cwd, repo / "tools" / "seam_run.py"):
        return None, "not python on PATH running this repo's tools/seam_run.py"
    modules = raws[4:]
    if not (1 <= len(modules) <= MAX_MODULES) or len(set(modules)) != len(modules) or \
            not all(TEST_MODULE.match(m) for m in modules):
        return None, f"not 1 to {MAX_MODULES} distinct room.tests.<module> names"
    p = _plain_path(raws[0][len("SEAM_WT="):], cwd)
    wts = resolve.real(str(repo / "_scratch" / "wt"))
    if not (p and resolve.inside(p[1], wts) and p[1] != wts and "/" not in p[1][len(wts) + 1:] and os.path.isdir(p[1])):
        return None, "SEAM_WT is not a worktree directly under _scratch/wt"
    name = p[1][len(wts) + 1:]
    try:
        owners = worktrees.bound(str(repo))
    except worktrees.WorktreeError as e:
        return None, f"the Desk's worktree record is unreadable: {e}"
    if {rel.lower(): c for rel, c in owners.items()}.get("_scratch/wt/" + name) != chair:
        return None, "that worktree is not bound to this chair"
    return {"wt": name, "modules": modules, "nonce": nonce}, None


class Ledger:
    """state/seam_runs.json: {"seq": n, "rows": {nonce: row}}. A row is {nonce, seq, chair, wt, modules, tool_use_id, via,
    issued_at, state}; state is open (issued, PostToolUse not seen), reported (a valid receipt was posted) or no_receipt
    (the call ran and no valid receipt came). The last row for a chair+wt, by seq, decides the next auto-issue."""

    def __init__(self, path=None):
        self.path = path or PATH
        self._lock = threading.Lock()
        self._pending = {}                          # tool_use_id -> nonce, for this process's open rows

    def issue(self, cand, chair, tool_use_id, via):
        """(True, None) once the row is on disk, else (False, why). via is "auto" (the gate allows) or "val" (VAL already
        approved this run; recorded so its receipt can clear a hold). Raises OSError when the write itself fails: the
        caller fails closed (auto) or denies (val)."""
        if not (isinstance(tool_use_id, str) and tool_use_id):
            return False, "no tool_use_id, so the run's result could never be matched"
        if os.path.exists(self.path):
            jsonstore.load(self.path, strict=True)   # an unreadable ledger raises here, never reads as empty and gets overwritten
        out = {}

        def add(data):
            rows = data.setdefault("rows", {})
            if cand["nonce"] in rows:
                out["why"] = "that SEAM_RUN_ID was already issued"
                return False
            if via == "auto":
                mine = [r for r in rows.values() if r["chair"] == chair and r["wt"] == cand["wt"]]
                last = max(mine, key=lambda r: r["seq"], default=None)
                if last and last["state"] != "reported":
                    out["why"] = f"this worktree's last run is {last['state']}, not reported"
                    return False
            seq = data["seq"] = data.get("seq", 0) + 1
            rows[cand["nonce"]] = {"nonce": cand["nonce"], "seq": seq, "chair": chair, "wt": cand["wt"],
                                   "modules": cand["modules"], "tool_use_id": tool_use_id, "via": via,
                                   "issued_at": _now(), "state": "open"}
            for nonce in [n for n in sorted(rows, key=lambda n: rows[n]["seq"]) if rows[n]["state"] == "reported"][:-KEEP]:
                del rows[nonce]                   # only reported rows go: an open or no_receipt row is a hold, never pruned away

        jsonstore.update(self.path, add)
        if "why" in out:
            return False, out["why"]
        if isinstance(tool_use_id, str) and tool_use_id:
            with self._lock:
                self._pending[tool_use_id] = cand["nonce"]
        return True, None

    def last_open(self, chair, wt):
        """This chair's newest row on this worktree when it is still open (its PostToolUse never reached take), else None."""
        mine = [r for r in jsonstore.load(self.path).get("rows", {}).values() if r["chair"] == chair and r["wt"] == wt]
        last = max(mine, key=lambda r: r["seq"], default=None)
        return last if last and last["state"] == "open" else None

    def open_rows(self):
        """Every row still holding a run open: state `open` (PostToolUse not seen) or `no_receipt` (ran, no valid receipt), whole ledger, strict.
        A missing file is no run ever issued; an unreadable ledger or a row that is not a well-formed run raises, never reads as clear
        (the park gate asks, and an unknown refuses)."""
        try:
            data = jsonstore.load(self.path, strict=True)
        except FileNotFoundError:
            return []
        rows = data.get("rows", {})
        if not isinstance(rows, dict):
            raise ValueError("the seam ledger's rows are not an object")
        out = []
        for key, row in rows.items():
            if (not isinstance(row, dict) or not isinstance(row.get("nonce"), str) or not isinstance(row.get("wt"), str)
                    or row.get("state") not in ("open", "reported", "no_receipt")):
                raise ValueError(f"seam ledger row {key!r} is not a well-formed run")
            if row["state"] != "reported":
                out.append(dict(row))
        return out

    def take(self, tool_use_id):
        """The row this tool_use_id was issued for, once; None for any other call (the common case: a dict miss)."""
        with self._lock:
            nonce = self._pending.pop(tool_use_id, None)
        return jsonstore.load(self.path).get("rows", {}).get(nonce) if nonce else None

    def close(self, nonce, state):
        def mark(data):
            row = data.get("rows", {}).get(nonce)
            if not row:
                return False
            row["state"] = state
        jsonstore.update(self.path, mark)


def bytes_line(receipt):
    """The frozen bytes a run covered, for the result row: HEAD plus each changed or untracked path's sha256 (8 hex here, the
    whole hash in the receipt kept on the row's meta). A receipt with no `head` says so: it cannot be tied to bytes."""
    head, files = receipt.get("head"), receipt.get("files")
    if not isinstance(head, str) or not isinstance(files, dict):
        return "no HEAD or file hashes recorded"
    listed = ", ".join(f"{p}={str(h)[:8]}" for p, h in sorted(files.items()))
    return f"HEAD {head[:12]}, {len(files)} paths: {listed or 'none'}"[:700]


def check(row):
    """(receipt, None) when the receipt for this row's nonce is present and matches it, else (receipt or None, why)."""
    path = receipts_dir() / f"{row['nonce']}.json"
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, f"{MISSING}{path.name}"
    if not isinstance(receipt, dict):
        return None, "the receipt is not an object"
    if receipt.get("nonce") != row["nonce"] or receipt.get("wt") != row["wt"]:
        return receipt, "the receipt names another nonce or worktree"
    if receipt.get("modules") != row["modules"]:
        return receipt, "the receipt's module list is not the one issued"
    try:
        late = datetime.datetime.fromisoformat(receipt["ran_at"]) < datetime.datetime.fromisoformat(row["issued_at"])
    except (KeyError, TypeError, ValueError):
        return receipt, "the receipt has no readable ran_at"
    if late:
        return receipt, "the receipt predates the issue"
    return receipt, None
