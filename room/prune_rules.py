"""P45-2, standing cleanup rules: the owner approves one rule once, the room runs it on its cadence with no further tap.

    r = Rules(store, log, arc, send, room_id)
    r.file(chair, folder, days, glob, every_h, cap_files, cap_bytes)   the Desk files a rule: a Decision Desk item for the owner with the rule in
                                                                       plain words and a dry run of what it would delete today, plus
                                                                       phone buttons "r:<room>:<id>:a|d"
    r.answer(id, approve, source)    the owner's tap or Desk answer: approve activates it, deny declines it; on an ACTIVE rule a deny tap revokes it
    r.revoke(id, source)             anyone ticked, or the owner's phone: revoking only reduces power
    r.tick()                         the room's pass: every active rule due now runs once
A rule is one record in the room's state file: room, one exact folder under the project, files older than N days matching a name glob, a
cadence in hours, and a cap (files and bytes per run). Its hash (sha256 of those fields) rides every receipt, so a run is bound to the rule
the owner approved; changing a field is a new rule and a new tap. A run that would exceed its cap deletes NOTHING and says so. Only regular
files are ever unlinked, each re-checked just before; links, junctions, anything under or named .git, and git-tracked files are never
touched, rule or no rule. The repo root is never a folder. A restart keeps the rules (state file); `last_run` is kept there too.
"""
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import secrets
import stat
import subprocess
import threading
import time

from . import config, db, desk, jsonstore, resolve

TTL_S = 86400
LISTED = 15                                  # deleted paths a receipt names; the run row in the log carries the count and the hash
CALLBACK = re.compile(r"r:([A-Za-z0-9_]{1,40}):([0-9a-f]{12}):([ad])\Z")
FIELDS = ("room", "folder", "days", "glob", "every_h", "cap_files", "cap_bytes")
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


class RuleError(ValueError):
    pass


def _size(n):
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{n / 1024:.0f} KB" if n >= 1024 else f"{n} B"


def folder_parts(folder):
    """-> the folder's parts, split on / and \\ alike (Windows reads both). Refuses a non-string, a drive or stream colon, a rooted
    path, any .. part and any .git part (a trailing dot or space still names .git on NTFS), before anything touches the disk."""
    if not isinstance(folder, str) or ":" in folder or folder[:1] in ("/", "\\"):
        raise RuleError("folder is one exact path relative to the project, without .. or a drive")
    parts = [p for p in re.split(r"[\\/]", folder) if p not in ("", ".")]
    if not parts or ".." in parts:
        raise RuleError("folder is one exact path relative to the project, without ..")
    if any(p.casefold().rstrip(" .") == ".git" for p in parts):
        raise RuleError("a .git is never a folder")
    return parts


def rule_hash(rule):
    return hashlib.sha256(json.dumps({k: rule[k] for k in FIELDS}, sort_keys=True).encode()).hexdigest()


class Rules:
    def __init__(self, store, log, arc, send, room_id=None, path=None, project=None, now=time.time, tracked=None):
        """`tracked(folder)`: the set of git-tracked paths (project-relative, '/') under folder; a test seam."""
        self.store, self.log, self.arc, self.send = store, log, arc, send
        self.room = room_id or config.PROJECT
        self.path = pathlib.Path(path or config.STATE / "prune_rules.json")
        self.project, self.now, self.lock = pathlib.Path(project or config.PROJECT_DIR), now, threading.RLock()
        self.tracked = tracked or self._tracked

    def _tracked(self, folder):
        rel = "/".join(folder_parts(folder))
        try:
            out = subprocess.run(["git", "-C", str(self.project), "ls-files", "-z", "--", f":(icase,literal){rel}"], capture_output=True, timeout=30,
                                 check=True).stdout
        except (OSError, subprocess.SubprocessError):
            raise RuleError("git could not say which paths are tracked; the rule is not filed and its runs stop") from None
        return {p for p in out.decode("utf-8", "replace").split("\0") if p}

    def _rows(self):
        return jsonstore.load(self.path)

    def _update(self, rule_id, **fields):
        jsonstore.update(self.path, lambda rows: rows[rule_id].update(fields))
        return self._rows()[rule_id]

    def _root(self, folder):
        """The resolved folder of a rule: inside the project, no .git in its path, never the repo root, no link or junction."""
        parts = folder_parts(folder)
        project = resolve.real(str(self.project))
        path = self.project.joinpath(*parts)
        if not path.is_dir() or resolve.same_forms(str(path)) is None:
            raise RuleError("folder is missing, not a directory, or a link or junction")
        real = resolve.real(str(path))
        if real == project or not resolve.inside(real, project):
            raise RuleError("the repo root is never a folder, and a folder stays inside the project")
        if ".git" in real[len(project):].split("/"):
            raise RuleError("a .git is never a folder")
        return pathlib.Path(real)

    def scan(self, rule):
        """-> (files [(path, bytes)], skipped [text]): what the rule would delete now, under every fence."""
        root, cutoff = self._root(rule["folder"]), self.now() - rule["days"] * 86400
        tracked = {t.casefold() for t in self.tracked(rule["folder"])}      # the walked root is lower-cased; git spells paths as tracked
        project, found, skipped = pathlib.Path(resolve.real(str(self.project))), [], []
        for here, dirs, names in os.walk(root, followlinks=False):
            for d in list(dirs):
                try:
                    st = os.lstat(os.path.join(here, d))
                except FileNotFoundError:                                 # a folder that rotated away mid-walk
                    dirs.remove(d)
                    continue
                if d.casefold() == ".git" or getattr(st, "st_file_attributes", 0) & _REPARSE or stat.S_ISLNK(st.st_mode):
                    dirs.remove(d)
                    skipped.append(f"{os.path.join(here, d)}: .git, link or junction")
            for name in names:
                path = os.path.join(here, name)
                try:
                    st = os.lstat(path)
                except FileNotFoundError:                                 # a log that rotated away mid-walk
                    continue
                rel = pathlib.Path(path).relative_to(project).as_posix()
                if name.casefold() == ".git":                             # a worktree pointer file is named .git too
                    skipped.append(f"{rel}: .git")
                elif not stat.S_ISREG(st.st_mode) or getattr(st, "st_file_attributes", 0) & _REPARSE:
                    skipped.append(f"{rel}: not a regular file")
                elif rel.casefold() in tracked:
                    skipped.append(f"{rel}: git-tracked")
                elif st.st_mtime < cutoff and fnmatch.fnmatch(name, rule["glob"]):
                    found.append((path, st.st_size))
        return found, skipped

    # ---- filing and answering ---------------------------------------------------------------------------------------------
    def file(self, chair, folder, days, glob, every_h, cap_files, cap_bytes):
        for label, value, top in (("days", days, 3650), ("every_h", every_h, 8760), ("cap_files", cap_files, 100000),
                                  ("cap_bytes", cap_bytes, 1 << 40)):
            if type(value) is not int or not 0 < value <= top:
                raise RuleError(f"{label} is a whole number from 1 to {top}")
        if not isinstance(glob, str) or not glob or len(glob) > 60 or "/" in glob or "\\" in glob:
            raise RuleError("glob is a file-name pattern such as *.log, no path separator")
        rule = {"room": self.room, "folder": "/".join(folder_parts(folder)),
                "days": days, "glob": glob, "every_h": every_h, "cap_files": cap_files, "cap_bytes": cap_bytes}
        found, skipped = self.scan(rule)                           # also validates the folder
        rule_id = secrets.token_hex(6)
        words = (f"Standing rule: in {self.room} folder {rule['folder']}/, delete files named {glob} that are over {days} days old, "
                 f"checked every {every_h} h, at most {cap_files} files / {_size(cap_bytes)} per run (over that, a run deletes nothing). "
                 f"Dry run today: {len(found)} files, {_size(sum(s for _, s in found))}.")
        ev = db.record(self.log, self.store, frm=chair, to=["jake"], kind="ask", arc=self.arc,
                       body=f"- A1: {words} Choose approve here, or tap Approve on the phone, once and it runs with no further tap; any other answer declines it; revoke any time.",
                       meta={"ask_type": desk.DECISION, "prune_rule": rule_id})
        row = dict(rule, id=rule_id, chair=chair, created=self.now(), state="pending", ask=ev["id"], last_run=0.0, hash=rule_hash(rule))
        jsonstore.update(self.path, lambda rows: rows.__setitem__(rule_id, row))
        buttons = [["Approve rule", f"r:{self.room}:{rule_id}:a"], ["Deny", f"r:{self.room}:{rule_id}:d"]]
        try:
            self.send(words, ev["id"], buttons)
            phone = "sent"
        except Exception as e:
            phone = f"not sent ({type(e).__name__}); the Decision Desk item still works"
        return {"id": rule_id, "ask": ev["id"], "hash": row["hash"][:12], "dry_run": {"files": len(found), "bytes": sum(s for _, s in found)},
                "phone": phone}

    def tap(self, data):
        match = CALLBACK.fullmatch(data) if isinstance(data, str) else None
        if match is None or match.group(1) != self.room:
            return
        reason = self.answer(match.group(2), match.group(3) == "a", "phone")
        if reason:
            try:
                self.send(f"Rule {match.group(2)}: {reason}", self.arc)
            except Exception:                                       # a send outage never holds the spool
                pass

    def answer(self, rule_id, approve, source):
        """-> None when it took, else the reason (shown on the phone). A deny on an active rule revokes it."""
        with self.lock:
            row = self._rows().get(rule_id)
            if row is None or row["room"] != self.room:
                return "unknown rule"
            if row["state"] == "active" and not approve:
                return self.revoke(rule_id, source)
            if row["state"] != "pending":
                return f"already {row['state']}; the first answer won"
            if self.now() > row["created"] + TTL_S:
                self._update(rule_id, state="expired")
                return "expired; the Desk files it again"
            self._update(rule_id, state="active" if approve else "denied", by=source, approved=self.now())
            self._say(row, f"Rule {rule_id} {'APPROVED: it runs on its cadence from now on' if approve else 'denied; it will not run'} "
                      f"(hash {row['hash'][:12]}).", [["Revoke rule", f"r:{self.room}:{rule_id}:d"]] if approve else None, source, close=True)
        return None

    def sweep(self):
        """The owner's Desk answer on a pending rule, as deletes.sweep reads one: only their `approve` approves."""
        for rule_id, row in self._rows().items():
            if row.get("state") != "pending" or row.get("room") != self.room:
                continue
            ask = self.store.events.get(row["ask"])
            first = desk.answered(self.log.answers_of(row["ask"]), ask) if ask else None
            if first is not None and not (first.get("meta") or {}).get("prune_rule"):
                self.answer(rule_id, first.get("from") == "jake" and (first.get("meta") or {}).get("disposition") == "approve", "desk")
            elif self.now() > row["created"] + TTL_S:
                self._update(rule_id, state="expired")

    def revoke(self, rule_id, source):
        with self.lock:
            row = self._rows().get(rule_id)
            if row is None or row["room"] != self.room:
                return "unknown rule"
            if row["state"] != "active":
                return f"already {row['state']}"
            self._update(rule_id, state="revoked", by=source)
            self._say(row, f"Rule {rule_id} REVOKED ({source}); it will not run again.", None, source)
        return None

    # ---- runs -------------------------------------------------------------------------------------------------------------
    def tick(self):
        for rule_id, row in self._rows().items():
            if row.get("state") == "active" and row.get("room") == self.room and self.now() >= row["last_run"] + row["every_h"] * 3600:
                self.run(rule_id)

    def run(self, rule_id):
        with self.lock:
            current = self._rows().get(rule_id)
            if current is None or current.get("state") != "active" or current.get("room") != self.room:
                return                                                   # revoked between tick's pick and this lock: nothing runs
            row = self._update(rule_id, last_run=self.now())             # first: a failing run waits a full cadence, never spins
            run_id = secrets.token_hex(4)
            try:
                found, skipped = self.scan(row)
                total = sum(s for _, s in found)
                if len(found) > row["cap_files"] or total > row["cap_bytes"]:
                    text = (f"Rule {rule_id} run {run_id} SKIPPED, nothing deleted: it matched {len(found)} files / {_size(total)}, over its cap "
                            f"({row['cap_files']} files / {_size(row['cap_bytes'])}). A one-off request or a new rule is the owner's call.")
                    deleted, failed = [], []
                else:
                    deleted, failed = [], []
                    cutoff = self.now() - row["days"] * 86400
                    for path, size in found:
                        try:
                            st = os.lstat(path)
                            if not (stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff):
                                failed.append(f"{path}: changed since the scan")
                                continue
                            os.unlink(path)
                            deleted.append(path)
                        except OSError as e:
                            failed.append(f"{path}: {type(e).__name__}")
                    names = ", ".join(pathlib.Path(p).name for p in deleted[:LISTED])
                    text = (f"Rule {rule_id} run {run_id}: deleted {len(deleted)} of {len(found)} files" + (f": {names}" if names else "") +
                            (f"; NOT deleted ({len(failed)}): " + "; ".join(failed[:5]) if failed else ""))
            except (RuleError, OSError) as e:
                text, deleted, failed = f"Rule {rule_id} run {run_id} FAILED, nothing deleted: {e}", [], []
            text += f" [rule hash {row['hash'][:12]}]"
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc, body=text[:4000],
                      meta={"event": "prune_rule_run", "rule": rule_id, "run": run_id, "hash": row["hash"],
                            "deleted": len(deleted), "failed": len(failed)})
            self._say(row, text, [["Revoke rule", f"r:{self.room}:{rule_id}:d"]], "run", record=False)

    def _say(self, row, text, buttons, source, record=True, close=False):
        if record:
            db.record(self.log, self.store, frm="room", to=[row["chair"]], kind="say", arc=self.arc, body=text[:4000],
                      meta={"event": "prune_rule", "rule": row["id"]})
        if close and source != "desk":
            db.record(self.log, self.store, frm="room", to=[row["chair"]], kind="answer", arc=self.arc, refs=[row["ask"]],
                      body=f"decided on the {source}", meta={"disposition": "answered", "administrative": True, "prune_rule": row["id"]})
        try:
            self.send(text[:3500], row["ask"], buttons)
        except Exception:
            pass                                                   # the log row carries it
