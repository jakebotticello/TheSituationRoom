"""What a stream chair shows the room (Wake C 0b and 0c, oc#245): the two files a pane's shim and statusline already write,
so the cockpit, the context and usage readers, and the lifecycle seams read a stream chair with no new transport.

    status.json   the statusline's payload, built from the stream: context_window (the last API call's tokens and the
                  model's window) after each result, rate_limits after each rate_limit_event. room/context.py and
                  room/usage.py read it unchanged.
    feed.json + feed.<n>.vt   the Screen: the stream's assistant text, tool calls and tool results, written as plain
                  lines of a VT feed, so room/feed.py serves it to the Screen view unchanged. Read-only: there is no pty
                  behind it, and feed.keys refuses a stream chair by name.

A tool call's input and result are cut to SHOW characters, one line each: the Screen shows what the work is, and the
transcript (the tile) holds the whole of it.
"""
import json
import os
import pathlib
import re
import threading
import time

from . import shim

COLS, ROWS = 120, 40
FEED_MAX = 2 * 1024 * 1024               # a segment past this rolls: viewers reset onto the next, the old one is deleted
SHOW = 300
USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
CYAN, YELLOW, RED, DIM, OFF = "\x1b[36m", "\x1b[33m", "\x1b[31m", "\x1b[2m", "\x1b[0m"


def brief(value, limit=SHOW):
    """One line, whitespace collapsed, cut to `limit`."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def render(e):
    """The Screen text for one stream event, or None when it shows nothing."""
    kind, out = e.get("type"), []
    blocks = (e.get("message") or {}).get("content") if kind in ("assistant", "user") else None
    for b in blocks if isinstance(blocks, list) else ():
        if not isinstance(b, dict):
            continue
        if kind == "assistant" and b.get("type") == "text" and (b.get("text") or "").strip():
            out.append(b["text"].strip())
        elif kind == "assistant" and b.get("type") == "tool_use":
            out.append(f"{YELLOW}● {b.get('name')}{OFF} {brief(b.get('input'))}")
        elif kind == "user" and b.get("type") == "tool_result":
            body = b.get("content")
            if isinstance(body, list):
                body = " ".join(str(x.get("text", "")) for x in body if isinstance(x, dict))
            out.append(f"{DIM}  ⎿ {brief(body)}{OFF}")
    if kind == "result":
        out.append(f"{RED if e.get('is_error') else DIM}── turn {'failed' if e.get('is_error') else 'done'}"
                   f" ({e.get('subtype')}) ──{OFF}")
    return "\n".join(out) + "\n" if out else None


def status_of(prev, e, session_id, now):
    """The statusline payload after event `e`, or None when `e` changes nothing it carries."""
    s = dict(prev)
    if e.get("type") == "result":
        usage = e.get("usage") or {}
        last = (usage.get("iterations") or [usage])[-1]            # the last API call: what the context holds now
        window = next((m.get("contextWindow") for m in (e.get("modelUsage") or {}).values() if m.get("contextWindow")), None)
        if not window:
            return None
        s["context_window"] = {"context_window_size": window,
                               "current_usage": {k: int(last.get(k) or 0) for k in USAGE_KEYS}}
    elif e.get("type") == "rate_limit_event":
        wins = (e.get("rate_limit_info") or {}).get("unifiedWindows") or {}
        got = {k: {"used_percentage": round(w["utilization"] * 100, 1), "resets_at": w.get("resetsAt")}
               for k, w in wins.items() if k in ("five_hour", "seven_day") and isinstance(w, dict)
               and isinstance(w.get("utilization"), (int, float))}
        if not got:
            return None
        s["rate_limits"] = {**s.get("rate_limits", {}), **got}
    else:
        return None
    return dict(s, session_id=session_id, _room_read_at=now)


def _write_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    os.replace(tmp, path)


class View:
    """One generation's status.json and feed, written from its stream's events."""

    def __init__(self, cdir, session_id):
        self.dir, self.session_id, self.status = pathlib.Path(cdir), session_id, {}
        self.lock = threading.Lock()
        have = [int(p.name[len("feed."):-len(".vt")]) for p in self.dir.glob("feed.*.vt")]
        self.segment, self.size = max(have, default=-1) + 1, 0          # a resume starts a new segment: viewers reset onto it
        self._index()

    def _index(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        shim.feed_path(self.dir, self.segment).touch()                   # the index never names a segment that is not there
        _write_json(self.dir / shim.FEED_INDEX, {"segment": self.segment, "cols": COLS, "rows": ROWS})

    def show(self, text):
        """Append to the feed. The room's thread (a send) and the reader thread (an event) both call it, so a roll and an
        append never interleave."""
        data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8", "replace")
        with self.lock:
            if self.size and self.size + len(data) > FEED_MAX:
                old, self.segment, self.size = self.segment, self.segment + 1, 0
                self._index()
                shim.feed_path(self.dir, old).unlink(missing_ok=True)
            with open(shim.feed_path(self.dir, self.segment), "ab") as fh:
                fh.write(data)
            self.size += len(data)

    def sent(self, text):
        self.show(f"{CYAN}▶ {brief(text)}{OFF}\n")

    def event(self, e):
        text = render(e)
        if text:
            self.show(text)
        s = status_of(self.status, e, self.session_id, time.time())
        if s:
            self.status = s
            _write_json(self.dir / "status.json", s)
