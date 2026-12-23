"""P54-3e S2a: the Claude hours audit's scan cache. DERIVED data, rebuildable: deleting it, or finding it missing, corrupt or of another
version, costs only a re-read, never an error. It makes a long scan finishable: the audit stops at its deadline, saves what it read, and
the next call carries on from the cache, so repeated calls reach the end of a corpus no single budget could read.

What it keeps, and nothing else. Per transcript file (control metadata): path, `size` (bytes the read consumed), `mtime_ns` taken before
the read, the bad-line count. Per turn_duration line: uuid, sessionId, timestamp, durationMs, isSidechain. No message content is ever
read into it. A file is cached only after a COMPLETE read: its size and mtime unchanged across the read, so a file that grew or was
rewritten while being read is used for that audit and read again on the next, never trusted from a partial or torn state.
`pending` holds, per arc, the cut an unfinished scan began under, so a resumed audit keeps one cut and a finished one is cold-equal."""
import json

from . import config, jsonstore

PATH = config.STATE / "hours_scan.json"
VERSION = 1
TURN_KEYS = ("uuid", "sessionId", "timestamp", "durationMs", "isSidechain")


class Cache:
    def __init__(self, path=None):
        self.path = str(path or PATH)
        self.files, self.pending, self.dirty = {}, {}, False
        self.state = "cold"          # cold: no file yet · warm: loaded · rebuilt: unusable, dropped (named)
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            self.state = f"rebuilt: {type(e).__name__}"
            return
        if not self._valid(data):
            self.state = "rebuilt: unrecognized content or version"
            return
        self.files, self.pending, self.state = data["files"], data["pending"], "warm"

    @staticmethod
    def _valid(data):
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return False
        files, pending = data.get("files"), data.get("pending")
        if not isinstance(files, dict) or not isinstance(pending, dict) or not all(isinstance(v, str) for v in pending.values()):
            return False
        return all(isinstance(e, dict) and type(e.get("size")) is int and type(e.get("mtime_ns")) is int and type(e.get("bad")) is int
                   and isinstance(e.get("lines"), list) and all(isinstance(x, list) and len(x) == len(TURN_KEYS) for x in e["lines"])
                   for e in files.values())

    def get(self, path, size, mtime_ns):
        """-> (bad, [turn dicts]) when the cached read of `path` is of this exact size and mtime, else None."""
        e = self.files.get(path)
        if e is None or e["size"] != size or e["mtime_ns"] != mtime_ns:
            return None
        return e["bad"], [dict(zip(TURN_KEYS, x)) for x in e["lines"]]

    def put(self, path, size, mtime_ns, bad, turns):
        self.files[path] = {"size": size, "mtime_ns": mtime_ns, "bad": bad, "lines": [[t[k] for k in TURN_KEYS] for t in turns]}
        self.dirty = True

    def hold_cut(self, arc, cut_iso):
        """Remember (cut_iso) or forget (None) the cut an unfinished scan of `arc` runs under."""
        if self.pending.get(arc) != cut_iso:
            self.dirty = True
            if cut_iso is None:
                self.pending.pop(arc, None)
            else:
                self.pending[arc] = cut_iso

    def save(self):
        """Write the cache atomically if it changed. A failed write is returned, not raised: the audit result is whole without it."""
        if not self.dirty:
            return None
        try:
            jsonstore.write_atomic(self.path, {"version": VERSION, "files": self.files, "pending": self.pending})
        except OSError as e:
            return f"{type(e).__name__}: {e.strerror or e}"
        self.dirty = False
        return None
