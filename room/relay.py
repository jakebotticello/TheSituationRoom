r"""Relay folders -> events. Read-only.

    <RELAY_ROOT>\<arc>\{inbox,read,to-cc,to-cw}\from_<author>_to_<recipient>_<seq>.md
    <name>.<instance>.read   a seat's read marker beside a broadcast (a bare <name>.read counts too)

The filename gives from/to; the `---` header gives relay-kind/origin/session/written-at; the
body is the rest. Event id is `relay:<arc>/<filename>`, folder-independent, so a directed file
moving inbox -> read keeps its id and is re-published with read_by filled in.
"""
import os
import re
from datetime import datetime, timezone

from . import arcid, config

FILE_RE = re.compile(r"^from_([A-Za-z0-9][A-Za-z0-9_-]*)_to_([A-Za-z0-9][A-Za-z0-9_-]*)_([0-9]+)\.md$", re.I)
MARKER_RE = re.compile(r"^(.+\.md)(?:\.([A-Za-z0-9][A-Za-z0-9_-]*))?\.read$", re.I)
WRITTEN_AT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
FOLDER_RANK = {"read": 0, "inbox": 1, "to-cc": 2, "to-cw": 3}


def parse_header(text):
    """(fields, body) from a leading `---` fence. No complete fence: no fields, whole text is body."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            fields = {}
            for ln in lines[1:i]:
                k, sep, v = ln.partition(":")
                if sep:
                    fields[k.strip().lower()] = v.strip()
            return fields, "\n".join(lines[i + 1:]).lstrip("\n")
    return {}, text


def written_at_utc(value):
    """'2026-09-20 20:18:42 ET   [WH clock]' -> '2026-09-21T00:18:42Z', or None."""
    m = WRITTEN_AT_RE.match(value or "")
    if not m:
        return None
    try:
        local = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=config.ET)
    except ValueError:
        return None
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def mtime_utc(mtime):
    return datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def subject_of(body):
    for ln in body.split("\n"):
        s = ln.strip().lstrip("#").strip()
        if s and not s.startswith("---"):
            return s[:200]
    return ""


class RelayRow(dict):
    """A relay file's event as the Store and the scanner hold it (P55-3 rank 4): `body` is stored as UTF-8 bytes, since one
    arrow or emoji widens a whole str to 2 or 4 bytes a character. The supported reads (indexing, `get`, copies, `items`,
    `values`, equality, JSON) give the str; `repr`/`str`, a base read such as `dict.get(row, ...)` and the mutators
    `pop`/`setdefault` expose the raw bytes, so a row is READ ONLY, as every Store event is. A row built from a row shares
    its bytes."""
    __slots__ = ()

    def __init__(self, ev, **more):
        super().__init__(dict.items(ev), **more)
        body = dict.get(self, "body")
        if type(body) is str:
            dict.__setitem__(self, "body", body.encode("utf-8"))

    def __getitem__(self, key):
        value = dict.__getitem__(self, key)
        return value.decode("utf-8") if key == "body" and type(value) is bytes else value

    def get(self, key, default=None):
        return self[key] if key in self else default

    def __iter__(self):
        return dict.__iter__(self)      # overridden so dict(), {**row}, | and update() read through __getitem__

    def copy(self):
        return dict(self)

    def items(self):
        return dict(self).items()

    def values(self):
        return dict(self).values()

    def __eq__(self, other):
        return dict(self) == other if isinstance(other, dict) else NotImplemented

    def __ne__(self, other):
        return dict(self) != other if isinstance(other, dict) else NotImplemented


FULL_RESCAN_EVERY = 30   # passes


def _mtime_ns(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def list_arcs(root):
    """Arc folders: any directory under root holding an inbox\\ or read\\ directory."""
    out = []
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        if os.path.isdir(d) and (os.path.isdir(os.path.join(d, "inbox")) or os.path.isdir(os.path.join(d, "read"))):
            out.append(name)
    return out


def config_arcs():
    """The arc list when the bridge is off and nothing scans the relay: the room's own arc, from config, in the shape
    the scan gives (without it the cockpit's arc picker goes empty). `writable`: its writes go to the room log."""
    return merge_arcs([])


def merge_arcs(relay_arcs):
    """Show relay folders, stored projects and the room's own arc once each."""
    arcs = {row["arc"]: dict(row) for row in relay_arcs}
    projects = arcid.load()
    for arc in (config.ROOM_ARC, *projects):
        if arc not in arcs:
            arcs[arc] = {"arc": arc, "files": 0, "events": 0, "latest_ts": None,
                         "writable": True, "source": "config" if arc == config.ROOM_ARC else "project"}
        else:
            arcs[arc]["writable"] = True
    return [arcs[arc] for arc in sorted(arcs)]


class RelayScanner:
    """Scans each arc whose folders changed (every arc on a full pass); upserts changed events into the store."""

    def __init__(self, store, root=None):
        self.store = store
        root = root or config.RELAY_ROOT
        if root is None:
            raise ValueError("no relay tree is set (ROOM_RELAY_ROOT): there is nothing to scan")
        self.root = str(root)
        self._parsed = {}    # path -> (mtime, size, fields, subject, body as UTF-8 bytes: the object its row holds)
        self._fingerprint = {}  # event id -> (folder, mtime, size, read_by tuple)
        self._first = True
        self._passes = 0
        self._seen = {}      # arc -> (folder mtimes, the arcs row it produced), only for a clean scan
        self.dirty_arcs = set()  # arcs whose Desk files still need import

    def _read(self, path, st):
        hit = self._parsed.get(path)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2:]
        with open(path, "rb") as fh:
            # utf-8-SIG: a BOM before the `---` fence stops the header parsing, so relay-kind is
            # lost and a BOM'd ask file disappears from the Desk with nothing said. Windows tools
            # write BOMs. Decoding as utf-8-sig strips one if present and is identical otherwise.
            raw = fh.read(config.READ_MAX_BYTES).decode("utf-8-sig", "replace").replace("\r\n", "\n")
        fields, body = parse_header(raw)
        parsed = fields, subject_of(body), body.encode("utf-8")
        self._parsed[path] = (st.st_mtime, st.st_size, *parsed)
        return parsed

    def scan(self):
        if not os.path.isdir(self.root):
            raise FileNotFoundError(f"relay root not found: {self.root}")
        pending, arcs, errors = [], [], []
        # An arc whose folders' mtimes haven't moved holds the same files (a new, moved or marked file changes its
        # folder's mtime), so its last row stands, unless its Desk import is still owed (a dirty arc). Every FULL_RESCAN_EVERY-th pass rescans all, for a file edited in place.
        full = self._passes % FULL_RESCAN_EVERY == 0
        self._passes += 1
        for arc in list_arcs(self.root):
            if self._first:
                self.dirty_arcs.add(arc)
            arc_dir = os.path.join(self.root, arc)
            mtimes = tuple(_mtime_ns(os.path.join(arc_dir, folder)) for folder in config.RELAY_FOLDERS)
            seen = self._seen.get(arc)
            if not full and arc not in self.dirty_arcs and seen and seen[0] == mtimes:
                arcs.append(seen[1])
                continue
            n_errors = len(errors)
            files, markers, latest, listed = 0, {}, None, set()
            winners = {}   # event id -> (folder rank, fingerprint, event); one copy per id wins
            for folder in config.RELAY_FOLDERS:
                fdir = os.path.join(arc_dir, folder)
                if not os.path.isdir(fdir):
                    continue
                try:
                    names = os.listdir(fdir)
                except OSError as e:
                    errors.append(f"{arc}/{folder}: {type(e).__name__}: {e}")
                    continue
                for name in names:
                    mm = MARKER_RE.match(name)
                    if mm:
                        markers.setdefault(mm.group(1), set()).add(mm.group(2) or "*")
                for name in names:
                    fm = FILE_RE.match(name)
                    if not fm:
                        continue
                    path = os.path.join(fdir, name)
                    listed.add(path)
                    try:
                        st = os.stat(path)
                        fields, subject, body = self._read(path, st)
                    except OSError as e:
                        errors.append(f"{arc}/{folder}/{name}: {type(e).__name__}: {e}")
                        continue
                    files += 1
                    author, recipient = fm.group(1), fm.group(2)
                    to_all = recipient.lower() == "all"
                    read_by = sorted(markers.get(name, set()))
                    if folder == "read" and not to_all and recipient not in read_by:
                        read_by.append(recipient)
                    relay_kind = fields.get("relay-kind", "") or ""
                    ts = written_at_utc(fields.get("relay-written-at")) or mtime_utc(st.st_mtime)
                    if latest is None or ts > latest:
                        latest = ts
                    eid = f"relay:{arc}/{name}"
                    # The same filename can sit in two folders (a copy instead of a move). One
                    # copy represents the event: `read` outranks `inbox` outranks the legacy pair.
                    rank = FOLDER_RANK[folder]
                    if eid in winners and winners[eid][0] <= rank:
                        continue
                    fp = (folder, st.st_mtime, st.st_size, tuple(read_by))
                    winners[eid] = (rank, fp, RelayRow({
                        "id": eid, "ts": ts, "arc": arc,
                        "from": author, "to": ["all"] if to_all else [recipient],
                        "kind": "broadcast" if to_all else relay_kind,
                        "relay_kind": relay_kind,
                        "seq_in_file": int(fm.group(3)),
                        "subject": subject, "body": body,
                        "attachments": [], "read_by": read_by,
                        "header": fields,
                        "source": {"type": "relay_file", "path": path, "folder": folder,
                                   "mtime": mtime_utc(st.st_mtime)},
                    }))
            for eid, (_, fp, ev) in winners.items():
                if self._fingerprint.get(eid) != fp:
                    self._fingerprint[eid] = fp
                    self.dirty_arcs.add(arc)
                    pending.append(ev)
            # `writable` is whether a write can land here at all: the two writes address
            # <arc>\inbox\, and only 6 of the 25 arcs on this box have one. Without this the
            # page offers an arc whose Send can only ever 404 with "arc has no inbox".
            row = {"arc": arc, "files": files, "events": len(winners), "latest_ts": latest,
                   "writable": os.path.isdir(os.path.join(arc_dir, "inbox"))}
            arcs.append(row)
            if len(errors) == n_errors:
                self._seen[arc] = (mtimes, row)
                # A clean walk listed every file the arc holds, so a cached path under it that wasn't listed is gone.
                under = os.path.join(arc_dir, "")
                for path in [p for p in self._parsed if p not in listed and p.startswith(under)]:
                    del self._parsed[path]
            else:
                self._seen.pop(arc, None)
        # First pass: seqs follow time so the initial cursor order reads like a log.
        if self._first:
            pending.sort(key=lambda e: (e["ts"], e["arc"], e["seq_in_file"]))
            self._first = False
        for ev in pending:
            self.store.upsert_event(ev)
        self.store.set_arcs(arcs)
        self.store.set_error("relay", "; ".join(errors) if errors else None)
        return len(pending)
