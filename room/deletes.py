"""P45-1, the delete broker: permanent deletion of trash/ entries on the owner's one answer.

    d = Deletes(store, log, arc, send, room_id)
    d.file(chair, names)     the Desk names trash/ entries (a list, or "all") -> a request: the Decision Desk item for the owner is one card: count and size on its face, the
                             full list (meta.delete_list) behind a control, and the phone gets Approve/Deny buttons for the same request
    d.tap(data)              the phone button (callback_data "d:<room>:<id>:a|d"), spooled by the Telegram poller
    d.sweep()                the owner's answer on the Desk item, read from the log
The Desk item and the phone button are two views of ONE request: the first answer wins and the request leaves "pending", so the other is
refused. A request lives in the room's state file, so a daemon restart keeps it. On approval each listed entry is re-measured: one that
changed since the ask (files, bytes or newest mtime) is kept and named. Entries added to trash/ later are never touched. The receipt
names what went and what did not. Fences, always: a link or junction, anything named or holding .git, and any git-tracked path. The one
exception is a create-made folder the trash broker recorded (trash.created_proof): its own top-level .git is measured, listed and deleted with it.
P46-20 B: a RETIRED ROOM HOME is the other kind of entry. file_home_once files it from a proved receipt (never a caller's path), and the owner's answer
deletes it IN PLACE, never moved: its state\\ and chairs\\ stay fenced by the registry's retired_homes until the delete. It is measured and deleted by
names and sizes alone (nothing in it is opened), and _home_proof runs again before the delete.
"""
import os
import pathlib
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time

from . import config, db, desk, jsonstore, registry, resolve, service, trash as trash_broker

TTL_S = 86400
SHOWN = 12                                   # names on the phone; the Desk item carries more
LIST_CHARS = 100_000                         # the most list text one Desk card carries
CALLBACK = re.compile(r"d:([A-Za-z0-9_]{1,40}):([0-9a-f]{12}):([ad])\Z")
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


class DeleteError(ValueError):
    pass


def _size(n):
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{n / 1024:.0f} KB" if n >= 1024 else f"{n} B"


def _plain(st):
    return not getattr(st, "st_file_attributes", 0) & _REPARSE and not stat.S_ISLNK(st.st_mode)


def measure(path, created=False):
    """-> {kind, files, bytes, mtime_ns} of one trash/ entry, or a DeleteError: a link or junction anywhere, or a .git, is never measured.
    `created`: the entry is a create-made folder the broker proved (trash.created_proof); only its own top-level .git directory is measured
    (its files count), and any other .git still refuses."""
    st = os.lstat(path)
    if not _plain(st):
        raise DeleteError("a link or junction")
    if os.path.basename(path).casefold() == ".git":
        raise DeleteError("a .git")
    if not stat.S_ISDIR(st.st_mode):
        return {"kind": "f", "files": 1, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns}
    def unreadable(error):                 # os.walk would skip a subtree it cannot list, and the entry would measure smaller than it is
        raise DeleteError(f"cannot inspect {error.filename}: {error.strerror}")
    files = size = newest = 0
    for here, dirs, names in os.walk(path, followlinks=False, onerror=unreadable):
        for name in (*dirs, *names):
            child = os.lstat(os.path.join(here, name))
            if name.casefold() == ".git" and not (created and here == str(path) and stat.S_ISDIR(child.st_mode)):
                raise DeleteError("holds a .git")
            if not _plain(child):
                raise DeleteError("holds a link or junction")
            newest = max(newest, child.st_mtime_ns)
            if not stat.S_ISDIR(child.st_mode):
                files, size = files + 1, size + child.st_size
    return {"kind": "d", "files": files, "bytes": size, "mtime_ns": max(newest, st.st_mtime_ns)}


def _clear_readonly(func, path, error):
    """rmtree's onexc for a create-made folder: make the one path writable and retry it; any other failure is the original one."""
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _same_home(first, second):
    try:
        return registry.same_path(first, second)
    except registry.RegistryError:                    # a relative or odd path is no match
        return False


def _home_proof(home, create_id):
    """Raise DeleteError unless `home` is, right now, the retired room home THIS create made: exactly the default home of one room name under
    %LOCALAPPDATA%\\TSaR\\rooms (not the Steward's), a plain folder reached through no link, listed in the registry's retired_homes with no live
    row on it, and stamped with `create_id` at its root (create.json, not under state\\). Reads names and the stamp only."""
    from .create_flow import CREATE_ID                  # lazily: neither module is the broker's to load at import
    from .create_steps import read_stamp
    if not isinstance(create_id, str) or not CREATE_ID.fullmatch(create_id):
        raise DeleteError("create_id must be a 32-hex create id")
    name = os.path.basename(os.path.normpath(home)) if isinstance(home, str) and os.path.isabs(home) else ""
    try:
        if not registry.ID.fullmatch(name) or name == service.ID or not registry.same_path(home, registry.default_home(name)):
            raise DeleteError("not the default home of a room under the product's rooms folder")
        retired = registry.retired_homes()
        live = [row["room_home"] for row in registry.load().values()]
    except registry.RegistryError as exc:
        raise DeleteError(f"the registry will not read ({exc})") from None
    if not (os.path.isdir(home) and _plain(os.lstat(home))) or resolve.same_forms(home) is None:
        raise DeleteError("the home is missing, or is not a plain folder reached through no link")
    if not any(_same_home(path, home) for path in retired) or any(_same_home(path, home) for path in live):
        raise DeleteError("the home is not a retired one (it is registered, or the registry does not list it as retired)")
    if read_stamp(home) != create_id:
        raise DeleteError("the home's create stamp is not this create's")


class Deletes:
    def __init__(self, store, log, arc, send, room_id=None, path=None, project=None, now=time.time, tracked=None):
        """`send(text, ref, buttons=None)`: the phone. `tracked()`: the set of git-tracked paths under trash/ (a test seam)."""
        self.store, self.log, self.arc, self.send = store, log, arc, send
        self.room = room_id or config.PROJECT
        self.path = pathlib.Path(path or config.STATE / "delete_requests.json")
        self.project, self.now, self.lock = pathlib.Path(project or config.PROJECT_DIR), now, threading.RLock()
        self.tracked = tracked or self._tracked

    def _trash(self):
        root = pathlib.Path(resolve.real(str(self.project))) / "trash"
        if not root.is_dir() or not _plain(os.lstat(root)):
            raise DeleteError("this room has no trash/ directory")
        return root

    def _own_workspace(self):
        """True only for the builtin Steward's own workspace (service.lookup's project_dir, which is not a repo) with no .git in it or above it:
        the one root whose trash/ can hold nothing git-tracked. Any other root, or one a git folder contains, asks git as before."""
        try:
            home = resolve.real(str(self.project))
            if self.room != service.ID or home != resolve.real(service.lookup(service.ID)["project_dir"]):
                return False
        except (OSError, KeyError, registry.RegistryError):
            return False
        return not any(os.path.lexists(os.path.join(folder, ".git")) for folder in (home, *pathlib.Path(home).parents))

    def _tracked(self):
        if self._own_workspace():
            return set()
        try:
            out = subprocess.run(["git", "-C", str(self.project), "ls-files", "-z", "--", "trash"], capture_output=True, timeout=30,
                                 check=True).stdout
        except (OSError, subprocess.SubprocessError):
            raise DeleteError("git could not say which trash/ paths are tracked; nothing is listed") from None
        return {p.split("/")[1] for p in out.decode("utf-8", "replace").split("\0") if p.count("/")}

    def _rows(self):
        return jsonstore.load(self.path)

    def _update(self, request_id, **fields):
        def edit(rows):
            rows[request_id].update(fields)
        jsonstore.update(self.path, edit)
        return self._rows()[request_id]

    # ---- filing ---------------------------------------------------------------------------------------------------------------
    def file(self, chair, names):
        root = self._trash()
        every = sorted(e.name for e in os.scandir(root) if e.name not in (".gitignore", trash_broker.CREATED))
        if names == "all":
            wanted = every
        elif isinstance(names, list) and names and all(isinstance(n, str) for n in names):
            wanted = sorted(dict.fromkeys(names))
            bad = [n for n in wanted if n not in every]
            if bad:
                raise DeleteError(f"not an entry of trash/: {bad[:5]}")
        else:
            raise DeleteError('names is "all" or a non-empty list of trash/ entry names')
        tracked, entries, refused = self.tracked(), [], []
        for name in wanted:
            if name in tracked:
                refused.append(f"{name}: git-tracked (a tracked delete goes through a Desk commit)")
                continue
            try:
                created = trash_broker.created_proof(root, name) is not None
                entries.append({"name": name, **measure(root / name, created), "created": created})
            except (DeleteError, OSError) as e:
                refused.append(f"{name}: {e}")
        if not entries:
            raise DeleteError("nothing to delete: " + ("; ".join(refused[:5]) or "trash/ is empty"))
        return self._request(chair, entries, refused)

    def _request(self, chair, entries, refused):
        """The one request for `entries` (each measured): the Desk card for the owner and the phone's buttons. -> {id, ask, entries, bytes, refused, phone}."""
        request_id = secrets.token_hex(6)
        total = sum(e["bytes"] for e in entries)
        listed = len("; ".join(f"{e['name']} ({_size(e['bytes'])})" for e in entries))
        if listed > LIST_CHARS:                               # The owner approves only what they can read in full: refused, never cut
            raise DeleteError(f"{len(entries)} entries do not fit one Desk card ({listed} characters of list, limit {LIST_CHARS}); "
                              "file them in smaller batches with names=[...]")
        where = "retired room homes" if all(e.get("home") for e in entries) else f"{self.room} trash/"
        head = f"Delete {len(entries)} entries ({_size(total)}) from {where} for good"
        ev = db.record(self.log, self.store, frm=chair, to=["jake"], kind="ask", arc=self.arc,
                       body=f"- A1: {head}. The full list is under this item: open it before approving. Choose approve here, or tap Approve on the phone, to delete exactly these (entries added later wait); any other answer declines.",
                       meta={"ask_type": desk.DECISION, "delete_request": request_id,
                             "delete_list": [[e["name"], e["bytes"]] for e in entries]})
        row = {"id": request_id, "room": self.room, "chair": chair, "created": self.now(), "state": "pending",
               "entries": entries, "refused": refused, "ask": ev["id"]}
        jsonstore.update(self.path, lambda rows: rows.__setitem__(request_id, row))
        shown = "\n".join(f"· {e['name']} ({_size(e['bytes'])})" for e in entries[:SHOWN])
        text = f"{head}\n{shown}" + (f"\n+{len(entries) - SHOWN} more (full list on the Desk)" if len(entries) > SHOWN else "")
        buttons = [["Approve", f"d:{self.room}:{request_id}:a"], ["Deny", f"d:{self.room}:{request_id}:d"]]
        try:
            self.send(text, ev["id"], buttons)
            phone = "sent"
        except Exception as e:                                  # the Desk item stands on its own
            phone = f"not sent ({type(e).__name__}); the Decision Desk item still works"
        return {"id": request_id, "ask": ev["id"], "entries": len(entries), "bytes": total, "refused": refused, "phone": phone}

    def file_once(self, chair, name):
        """One delete request per trash/ entry, ever (P46-18): the request already recorded for `name` in this room, pending or decided, comes back
        as it is ({id, ask, state}); only an entry no request names is filed. A Discard that lost its receipt after filing, and the owner's denial or
        expiry, therefore never cause a second ask for the same folder. The `state` is the row's state at this call and says nothing about the
        entry: an `approved` row whose run was cut short, or a `done` one that kept it, leaves the entry in trash/, and nothing here asks again.
        When several rows name the entry, a pending or approved one is returned before a decided one."""
        with self.lock:
            rows = [r for r in self._rows().values() if r.get("room") == self.room and any(e["name"] == name for e in r["entries"])]
            found = next((r for r in rows if r["state"] in ("pending", "approved")), rows[0] if rows else None)
            if found is not None:
                return {"id": found["id"], "ask": found["ask"], "state": found["state"]}
            return self.file(chair, [name])

    def file_home_once(self, chair, home, create_id):
        """P46-20 B: one delete request for a RETIRED room home this create made, ever (per home AND create_id: a later create may reuse the path, and
        its home is its own request). The path comes from a proved receipt, never a caller; _home_proof must pass (retired, no live row, this create's
        stamp at the home root), and the entry is measured by names and sizes alone, so nothing under state\\ or chairs\\ is ever opened. An existing
        request for this home and create comes back as it is ({id, ask, state}), a pending or approved one before a decided one."""
        with self.lock:
            rows = [r for r in self._rows().values() if r.get("room") == self.room
                    and any(e.get("home") and e.get("create_id") == create_id and _same_home(e["home"], home) for e in r["entries"])]
            found = next((r for r in rows if r["state"] in ("pending", "approved")), rows[0] if rows else None)
            if found is not None:
                return {"id": found["id"], "ask": found["ask"], "state": found["state"]}
            _home_proof(home, create_id)
            entry = {"name": f"{os.path.basename(os.path.normpath(home))} (retired room home)", "home": home, "create_id": create_id,
                     **measure(home), "created": False}
            return self._request(chair, [entry], [])

    # ---- the answer -------------------------------------------------------------------------------------------------------
    def tap(self, data):
        match = CALLBACK.fullmatch(data) if isinstance(data, str) else None
        if match is None or match.group(1) != self.room:
            return
        reason = self.decide(match.group(2), match.group(3) == "a", "phone")
        if reason:
            try:
                self.send(f"Request {match.group(2)}: {reason}", self.arc)
            except Exception:                                       # a send outage never holds the spool; the log has the request
                pass

    def sweep(self):
        """The owner's answer on a pending request's Desk item. Only the owner's `approve` approves; any other closing answer ends the request."""
        for request_id, row in self._rows().items():
            if row.get("state") != "pending" or row.get("room") != self.room:
                continue
            ask = self.store.events.get(row["ask"])
            first = desk.answered(self.log.answers_of(row["ask"]), ask) if ask else None
            if first is not None and not (first.get("meta") or {}).get("delete_request"):
                approve = first.get("from") == "jake" and (first.get("meta") or {}).get("disposition") == "approve"
                self.decide(request_id, approve, "desk")
            elif self.now() > row["created"] + TTL_S:
                self.decide(request_id, False, "expiry")

    def decide(self, request_id, approve, source):
        """-> None when the answer took, else the reason it did not (shown to the owner on the phone)."""
        with self.lock:
            row = self._rows().get(request_id)
            if row is None or row["room"] != self.room:
                return "unknown request"
            if row["state"] != "pending":
                return f"already {row['state']}; the first answer won"
            if self.now() > row["created"] + TTL_S and source != "expiry":
                approve, source = False, "expiry"
            if not approve:
                row = self._update(request_id, state="denied" if source != "expiry" else "expired", by=source)
                self._close(row, source, f"Delete request {request_id} {row['state']}; nothing was deleted.")
                return None
            self._update(request_id, state="approved", by=source)      # durable before the first unlink: a crash is not a second chance
            try:
                result = self._execute(row)
            except Exception as e:                                  # noqa: BLE001 — approved is durable: it must still end, and say so
                result = {"deleted": [], "kept": [f"execution failed ({type(e).__name__}: {e}); some entries may be gone, check trash/"]}
            row = self._update(request_id, state="done", result=result, by=source)
            self._close(row, source, self._receipt(row))
        return None

    def _execute(self, row):
        deleted, kept = [], []
        root = self._trash() if any(not e.get("home") for e in row["entries"]) else None      # a home entry needs no trash/
        for entry in row["entries"]:
            path = root / entry["name"] if root else None
            try:
                if entry.get("home"):
                    self._delete_home(entry)
                    deleted.append(entry["name"])
                    continue
                if entry["name"] in self.tracked():
                    raise DeleteError("git-tracked now")
                created = entry.get("created", False)
                if created and trash_broker.created_proof(root, entry["name"]) is None:
                    raise DeleteError("no longer provably a folder a Create made")
                now = measure(path, created)
                if {k: now[k] for k in ("kind", "files", "bytes", "mtime_ns")} != {k: entry[k] for k in ("kind", "files", "bytes", "mtime_ns")}:
                    raise DeleteError("changed since the ask")
                if not resolve.inside(resolve.real(str(path)), resolve.real(str(root))):
                    raise DeleteError("left trash/")
                try:
                    if entry["kind"] != "d":
                        os.unlink(path)
                    elif created:
                        shutil.rmtree(path, onexc=_clear_readonly)      # git's object files are read-only on Windows
                        (root / trash_broker.CREATED / f"{entry['name']}.json").unlink(missing_ok=True)
                    else:
                        shutil.rmtree(path)
                except OSError as e:
                    if os.path.lexists(path) and entry["kind"] == "d":      # some files may already be gone: say so, not "untouched"
                        kept.append(f"{entry['name']}: PARTLY deleted, some files may be gone ({type(e).__name__})")
                        continue
                    raise
                deleted.append(entry["name"])
            except FileNotFoundError:
                kept.append(f"{entry['name']}: already gone")
            except (DeleteError, OSError) as e:
                kept.append(f"{entry['name']}: {e}")
        return {"deleted": deleted, "kept": kept}

    @staticmethod
    def _delete_home(entry):
        """Delete one retired room home on the owner's answer, after proving again, from nothing the entry says, that it is still this create's retired
        home, and that it measures as it did at the ask. Raises DeleteError (kept, named) or OSError."""
        _home_proof(entry["home"], entry["create_id"])
        now = measure(entry["home"])
        if {k: now[k] for k in ("kind", "files", "bytes", "mtime_ns")} != {k: entry[k] for k in ("kind", "files", "bytes", "mtime_ns")}:
            raise DeleteError("changed since the ask")
        try:
            shutil.rmtree(entry["home"], onexc=_clear_readonly)
        except OSError as e:
            if os.path.lexists(entry["home"]):
                raise DeleteError(f"PARTLY deleted, some files may be gone ({type(e).__name__})") from None
            raise

    @staticmethod
    def _receipt(row):
        result = row["result"]
        text = f"Delete request {row['id']}: deleted {len(result['deleted'])} of {len(row['entries'])} entries"
        if result["kept"]:
            text += f"; NOT fully deleted ({len(result['kept'])}): " + "; ".join(result["kept"][:8])
        return text + ". " + ", ".join(result["deleted"][:SHOWN])

    def _close(self, row, source, text):
        """The outcome to the requester and the phone; a phone answer also closes the Desk item (a Desk answer already did)."""
        db.record(self.log, self.store, frm="room", to=[row["chair"]], kind="say", arc=self.arc, body=text[:4000],
                  meta={"event": "delete_request", "request": row["id"], "state": row["state"]})
        if source != "desk":
            db.record(self.log, self.store, frm="room", to=[row["chair"]], kind="answer", arc=self.arc, refs=[row["ask"]],
                      body=f"decided on the {source}: {'approve' if row['state'] in ('approved', 'done') else 'decline'}",     # the choice, not the request's end state (P45-7)
                      meta={"disposition": "answered", "administrative": True, "delete_request": row["id"]})
        try:
            self.send(text[:3500], row["ask"])
        except Exception:
            pass                                                  # the requester's say and the log already carry it
