"""Shoulder-surf a transcript without retaining its content.

    ~/.claude/projects/<slug>/<session_id>.jsonl

🔴 The slug is the cwd with EVERY non-alphanumeric CHARACTER replaced by `-` (not runs):
`c:\\work\\tsar` -> `c--work-tsar`. Verified against 8 live agents'
directories on this box, 2026-09-20.

`since` is a raw line index into the file; `cursor` is the next raw line index. Only the lines
worth showing (user, assistant, system, summary) come back, compacted, so a 100 KB tool result
does not ride the wire.
"""
import contextlib
import json
import os
import re
import sys
import threading
import time

from . import config

SHOWN_TYPES = {"user", "assistant", "system", "summary"}
# Retained checkpoint metadata per vendor; idle entries are reaped without another transcript read.
CACHE_BYTES = 64 * 2**20
IDLE_S = 900.0
CHECKPOINT_LINES = 256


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


class _Lines:
    """Request-owned prefix/page slices. Each iterator owns its reader and file position."""

    def __init__(self, path, state):
        self.path, self.state = path, state

    def __len__(self):
        return self.state["total"]

    def __getitem__(self, span):
        start, stop, step = span.indices(len(self))
        if step != 1:
            raise ValueError("transcript slices require step 1")
        return self._read(start, stop)

    def _read(self, start, stop):
        if start >= stop:
            return
        n, offset = self.state["checkpoints"][start // CHECKPOINT_LINES]
        with open(self.path, "rb") as reader:
            if os.fstat(reader.fileno()).st_ino != self.state["ino"]:
                raise OSError("transcript was replaced during the read")
            reader.seek(offset)
            while n < stop and reader.tell() < self.state["offset"]:
                raw = reader.readline(self.state["offset"] - reader.tell())
                if not raw:
                    break
                if not raw.strip():
                    continue
                if n >= start:
                    yield raw[:-1].decode("utf-8", "replace")
                n += 1
            if n < stop:
                raise OSError("transcript was truncated during the read")


def _metadata_bytes(path, state, lock):
    """Conservative per-entry metadata weight; shared scalars may be counted more than once."""
    return (sys.getsizeof(path) + sys.getsizeof(state) + sys.getsizeof(lock)
            + sum(sys.getsizeof(key) + sys.getsizeof(value) for key, value in state.items())
            + sum(sys.getsizeof(point) + sum(map(sys.getsizeof, point)) for point in state["checkpoints"])
            + state.get("_call_bytes", 0))


class TranscriptTailer:
    """Incremental count and sparse byte offsets; transcript content is request-local.

    A line's index is its raw position in the whole file, so a cursor survives dropping a file's entry: the next read
    rebuilds it from offset 0 to the same indexes. Each
    path is read under its own lock, so two requests for one transcript see what one request would."""

    def __init__(self, compact_line=None, max_bytes=None, idle_s=None, clock=time.monotonic, raw_call_id=None):
        # path -> file identity, complete-line boundary, count and sparse checkpoints; never raw content
        self._files = {}
        self._locks = {}                   # path -> Lock, held for a whole read
        self._guard = threading.Lock()     # the two dicts above; never held across file I/O
        self._max_bytes = CACHE_BYTES if max_bytes is None else max_bytes
        self._idle_s = IDLE_S if idle_s is None else idle_s
        self._clock = clock
        self.evictions = 0
        # Page readers are request-local; an optional collector retains only tool-call identities.
        self._compact = compact_line or (lambda d, n, f: compact(d, n))
        self._raw_call_id = raw_call_id

    def stats(self):
        """Metadata weight, with temporary over-budget entries possible only while a reader pins them."""
        with self._guard:
            total = sum(f["bytes"] for f in self._files.values())
            return {"files": len(self._files), "cache_bytes": total, "evictions": self.evictions,
                    "over_budget": total > self._max_bytes}

    def sweep(self):
        """Drop idle entries, then the least recently read until under budget. Never wait for a reader."""
        now = self._clock()
        with self._guard:
            total = sum(f["bytes"] for f in self._files.values())
            for path, f in sorted(self._files.items(), key=lambda kv: kv[1]["seen"]):
                if not (now - f["seen"] > self._idle_s or total > self._max_bytes):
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
        self.sweep()
        return out

    def _read_locked(self, path, since, limit):
        with open(path, "rb") as reader:
            st = os.fstat(reader.fileno())
            with self._guard:
                previous = self._files.get(path)
            # A same-size rewrite or replacement invalidates every checkpoint, including a trailing partial line.
            if (previous is None or st.st_ino != previous["ino"] or st.st_size < previous["size"]
                    or (st.st_size == previous["size"] and st.st_mtime_ns != previous["mtime"])):
                offset, total, points = 0, 0, []
                calls, call_bytes = set(), 0
            else:
                offset, total, points = previous["offset"], previous["total"], previous["checkpoints"]
                calls, call_bytes = previous.get("_calls", set()), previous.get("_call_bytes", 0)
                if st.st_size > offset:
                    points = list(points)
            added_calls = set()
            reader.seek(offset)
            while reader.tell() < st.st_size:
                start = reader.tell()
                raw = reader.readline(st.st_size - start)
                if not raw.endswith(b"\n"):
                    break                       # reread the unfinished line next time, without retaining it
                offset = reader.tell()
                if raw.strip():
                    if total % CHECKPOINT_LINES == 0:
                        points.append((total, start))
                    if self._raw_call_id is not None:
                        call_id = self._raw_call_id(raw)
                        if call_id is not None and call_id not in calls:
                            added_calls.add(call_id)
                    total += 1
            state = {"offset": offset, "total": total, "checkpoints": points, "size": st.st_size,
                     "ino": st.st_ino, "mtime": st.st_mtime_ns, "seen": self._clock(), "bytes": 0}
            with self._guard:
                if self._raw_call_id is not None:
                    calls.update(added_calls)
                    state.update(_calls=calls, _call_bytes=call_bytes + sum(map(sys.getsizeof, added_calls)))
                state["bytes"] = _metadata_bytes(path, state, self._locks[path])
                self._files[path] = state
            return self._page(path, state, since, limit, st.st_mtime)

    def _page(self, path, state, since, limit, mtime):
        lines = _Lines(path, state)
        context = {"lines": lines}               # never published in the retained file metadata
        if "_calls" in state:
            context.update(_calls=state["_calls"], _scan=state["total"])
        total = len(lines)
        since = max(0, min(int(since), total))
        limit = max(1, int(limit))
        # `limit` counts RENDERABLE lines, not raw ones, and the scan runs on to the end of the
        # file to find them. A window of raw lines can be entirely bookkeeping (bridge-session,
        # queue-operation, ai-title), and returning an empty page for a transcript that has
        # content reads as a broken pane to anything that stops when a page comes back empty.
        out, n = [], since
        with contextlib.closing(lines[since:total]) as rows:
            for raw in rows:
                try:
                    d = json.loads(raw)
                except ValueError:
                    d = None
                if not isinstance(d, dict):        # torn, or valid JSON that is not a line object (null, 123, [])
                    out.append({"n": n, "type": "unparseable", "role": None, "ts": None, "uuid": None, "tools": [],
                                "text": raw[:200]})
                else:
                    c = self._compact(d, n, context)
                    if c:
                        out.extend(c if isinstance(c, list) else [c])
                n += 1
                if len(out) >= limit:
                    break
        return {"cursor": n, "total": total, "path": path, "mtime": mtime, "lines": out}
