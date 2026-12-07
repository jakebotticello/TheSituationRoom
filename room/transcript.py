"""Shoulder-surf: tail a Claude Code transcript.

    ~/.claude/projects/<slug>/<session_id>.jsonl

🔴 The slug is the cwd with EVERY non-alphanumeric CHARACTER replaced by `-` (not runs):
`c:\\work\\tsar` -> `c--work-tsar`. Verified against 8 live agents'
directories on this box, 2026-09-20.

`since` is a raw line index into the file; `cursor` is the next raw line index. Only the lines
worth showing (user, assistant, system, summary) come back, compacted, so a 100 KB tool result
does not ride the wire.
"""
import json
import os
import re
import threading
import time

from . import config

SHOWN_TYPES = {"user", "assistant", "system", "summary"}
# The tailers' cache: raw-line bytes kept across all files, and how long a file may go unread before its entry drops.
CACHE_BYTES = 64 * 2**20
IDLE_S = 900.0


def slug(cwd):
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def transcript_path(cwd, session_id):
    return os.path.join(str(config.PROJECTS_DIR), slug(cwd), f"{session_id}.jsonl")


def clip(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


# The daemon's line, whatever the vendor: the chair panel draws this shape and knows no vendor's format.
TEXT_CAP = 4000


def line(n, kind, role, ts, text, tools=(), uuid=None):
    return {"n": n, "type": kind, "role": role, "ts": ts, "uuid": uuid, "tools": list(tools), "text": text[:TEXT_CAP]}


def tool_use_text(name, args):
    """`[tool_use <name>] <json>`: the panel collapses it to one line, the JSON behind a click."""
    return f"[tool_use {name}] " + clip(json.dumps(args, ensure_ascii=False), 400)


def tool_result_text(text):
    return "[tool_result] " + clip(text or "", 600)


def compact(d, n):
    """One transcript line -> a small dict, or None if the line is not worth showing."""
    t = d.get("type")
    if t not in SHOWN_TYPES:
        return None
    msg = d.get("message") if isinstance(d.get("message"), dict) else {}
    role = msg.get("role") or t
    content = msg.get("content", d.get("summary") or d.get("content") or "")
    parts, tools = [], []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for blk in content:
            if not isinstance(blk, dict):
                continue
            bt = blk.get("type")
            if bt == "text":
                parts.append(str(blk.get("text") or ""))
            elif bt == "thinking":
                parts.append("[thinking] " + clip(blk.get("thinking", ""), 300))
            elif bt == "tool_use":
                tools.append(blk.get("name", "?"))
                parts.append(tool_use_text(blk.get("name", "?"), blk.get("input", {})))
            elif bt == "tool_result":
                c = blk.get("content")
                if isinstance(c, list):
                    c = " ".join(str(x.get("text") or "") for x in c if isinstance(x, dict))
                parts.append(tool_result_text(c))
    return line(n, t, role, d.get("timestamp"), "\n".join(p for p in parts if p), tools, d.get("uuid"))


class TranscriptTailer:
    """Incremental reader: remembers the byte offset and raw line count per file.

    A line's index is its raw position in the whole file, so a cursor survives dropping a file's entry: the next read
    rebuilds it from offset 0 to the same indexes. That bounds the cache without trimming the front of a list. Each
    path is read under its own lock, so two requests for one transcript see what one request would."""

    def __init__(self, compact_line=None, max_bytes=None, idle_s=None, clock=time.monotonic):
        # path -> {"offset", "lines": [raw line str], "partial": bytes, "bytes", "ino", "mtime", "seen"}
        self._files = {}
        self._locks = {}                   # path -> Lock, held for a whole read
        self._guard = threading.Lock()     # the two dicts above; never held across file I/O
        self._max_bytes = CACHE_BYTES if max_bytes is None else max_bytes
        self._idle_s = IDLE_S if idle_s is None else idle_s
        self._clock = clock
        self.evictions = 0
        # Another vendor's file passes its own (d, n, f) -> line | [lines] | None, where `f` is this file's
        # cache, for a reader that needs the lines before n (rollout.py).
        self._compact = compact_line or (lambda d, n, f: compact(d, n))

    def stats(self):
        """`over_budget` is true when the cache exceeds its budget: a file larger than the budget is kept only
        while it is the one being read, so the budget bounds the idle files, not a hard ceiling."""
        with self._guard:
            total = sum(f["bytes"] for f in self._files.values())
            return {"files": len(self._files), "cache_bytes": total, "evictions": self.evictions,
                    "over_budget": total > self._max_bytes}

    def _evict(self, keep):
        """Drop entries idle past the limit, then the least recently read until under budget. Never `keep`, and never
        a path mid-read (its lock is taken without waiting)."""
        now = self._clock()
        with self._guard:
            total = sum(f["bytes"] for f in self._files.values())
            for path, f in sorted(self._files.items(), key=lambda kv: kv[1]["seen"]):
                if path == keep or not (now - f["seen"] > self._idle_s or total > self._max_bytes):
                    continue
                if not self._locks[path].acquire(blocking=False):
                    continue
                self._files.pop(path)
                self._locks.pop(path).release()
                total -= f["bytes"]
                self.evictions += 1

    def read(self, path, since=0, limit=200):
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        while True:
            with self._guard:
                lock = self._locks.setdefault(path, threading.Lock())
            with lock:
                # An eviction may have retired this lock between the lookup and the acquire; a reader holding a
                # retired lock would share no exclusion with the next one, so look again.
                with self._guard:
                    if self._locks.get(path) is not lock:
                        continue
                out = self._read_locked(path, since, limit)
            break
        self._evict(keep=path)
        return out

    def _read_locked(self, path, since, limit):
        st = os.stat(path)
        with self._guard:
            f = self._files.setdefault(path, {"offset": 0, "lines": [], "partial": b"", "bytes": 0,
                                              "ino": st.st_ino, "mtime": st.st_mtime_ns, "seen": 0})
        # Truncated, replaced by another file, or rewritten at the same size since the last read.
        if (st.st_size < f["offset"] or st.st_ino != f["ino"]
                or (st.st_size == f["offset"] and st.st_mtime_ns != f["mtime"])):
            f.update(offset=0, lines=[], partial=b"", bytes=0, ino=st.st_ino)
            f.pop("_scan", None)           # rollout.py's raw-call index is derived from the lines
            f.pop("_calls", None)
        f["mtime"], f["seen"] = st.st_mtime_ns, self._clock()
        if st.st_size > f["offset"]:
            with open(path, "rb") as fh:
                fh.seek(f["offset"])
                data = fh.read()
            f["offset"] += len(data)       # what was read, not what stat saw: the file may have grown in between
            pieces = (f["partial"] + data).split(b"\n")
            f["partial"] = pieces.pop()                    # trailing partial line, if any
            kept = [p for p in pieces if p.strip()]
            f["lines"].extend(p.decode("utf-8", "replace") for p in kept)
            f["bytes"] += sum(map(len, kept))
        total = len(f["lines"])
        since = max(0, min(int(since), total))
        limit = max(1, int(limit))
        # `limit` counts RENDERABLE lines, not raw ones, and the scan runs on to the end of the
        # file to find them. A window of raw lines can be entirely bookkeeping (bridge-session,
        # queue-operation, ai-title), and returning an empty page for a transcript that has
        # content reads as a broken pane to anything that stops when a page comes back empty.
        out, n = [], since
        while n < total and len(out) < limit:
            try:
                d = json.loads(f["lines"][n])
            except ValueError:
                d = None
            if not isinstance(d, dict):            # torn, or valid JSON that is not a line object (null, 123, [])
                out.append({"n": n, "type": "unparseable", "role": None, "ts": None, "uuid": None, "tools": [],
                            "text": f["lines"][n][:200]})
                n += 1
                continue
            c = self._compact(d, n, f)
            if c:
                out.extend(c if isinstance(c, list) else [c])
            n += 1
        return {"cursor": n, "total": total, "path": path, "mtime": st.st_mtime, "lines": out}
