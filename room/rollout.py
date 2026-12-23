"""Shoulder-surf for a Codex chair: tail its rollout, the vendor's own JSONL of the thread.

    ~/.codex/sessions/<yyyy>/<mm>/<dd>/rollout-<stamp>-<thread id>.jsonl

WHERE IT IS comes from the app-server itself: `thread/start` and `thread/resume` return `thread.path`, and the
room records it as `meta.rollout` on the chair's spawn event. Nothing here guesses a path. A chair with no
recorded rollout falls back to its room events, and the 404 names which case it hit.

WHAT A LINE BECOMES: the same small dict `transcript.compact` returns for a Claude line ({n, type, role, ts,
uuid, tools, text}, with "[tool_use <name>] <json>" and "[tool_result] <text>" for tool traffic), so the
chair panel draws a Codex chair with the code that draws a Claude one. Completed items (`item_completed`)
carry the messages, reasoning summaries and the calls a code-mode script makes; the raw `response_item`
calls carry the script itself and direct tool calls. Instructions, settings and token counts render nothing.
"""
import json
import os

from .transcript import line, tool_result_text, tool_use_text


class NotRecorded(LookupError):
    """The rollout cannot be read; the message names the case, and the panel shows it."""


def locate(log, row):
    """The chair's rollout path, from its newest spawn, resume or handoff-candidate event for the roster row's session that
    recorded one. A handoff successor starts through `occupant_candidate`, never a `spawn` (occupancy.handoff)."""
    chair, sid = row.get("chair") or row.get("instance"), row.get("session_id")
    seated = [e for e in log.spawn_events(chair, also=("occupant_candidate",)) if e["meta"].get("session_id") == sid]
    if not seated:
        raise NotRecorded(f"rollout not recorded for {chair}: no spawn event for session {str(sid)[:8]}")
    paths = [e["meta"]["rollout"] for e in seated if e["meta"].get("rollout")]
    if not paths:
        raise NotRecorded(f"rollout not recorded for {chair}: its spawn event has no rollout path")
    path = paths[-1]
    if not os.path.isfile(path):
        raise NotRecorded(f"rollout missing: {path}")
    return path


def _text(content):
    """A content list (input_text, text, Text blocks) or a string -> plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("text"))
    return "" if content is None else json.dumps(content, ensure_ascii=False)


def _line(n, d, text, role="assistant", tools=(), uuid=None):
    return line(n, role, role, d.get("timestamp"), text, tools, uuid)


def _use(n, d, name, args, uuid):
    return _line(n, d, tool_use_text(name, args), tools=[name], uuid=uuid)


def _result(n, d, text, uuid, status=None):
    head = f"({status}) " if status and status != "completed" else ""
    return _line(n, d, tool_result_text(head + (text or "")), uuid=uuid)


def raw_call_id(raw):
    """A raw tool call's identity; result and bookkeeping lines contribute nothing."""
    marker = b'"call_id"' if isinstance(raw, bytes) else '"call_id"'
    if marker not in raw:
        return None
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    p = d.get("payload") if isinstance(d, dict) and d.get("type") == "response_item" else None
    if (isinstance(p, dict) and p.get("type") in ("function_call", "custom_tool_call")
            and isinstance(p.get("call_id"), str)):
        return p["call_id"]
    return None


def _raw_calls(f, upto):
    """Tailer-owned raw-call IDs when primed; otherwise incrementally scan this context's prefix.
    A call is written before the item that repeats it (170 of 170 on this box, 9-23), so the lines before n
    are enough; no look-ahead, and a page that starts mid-file still knows every earlier call."""
    if f.get("_scan", 0) > len(f["lines"]):         # the tailer reset a truncated file
        f["_scan"], f["_calls"] = 0, set()
    calls = f.setdefault("_calls", set())
    for raw in f["lines"][f.get("_scan", 0):upto]:
        if (call_id := raw_call_id(raw)) is not None:
            calls.add(call_id)
    f["_scan"] = max(f.get("_scan", 0), upto)
    return calls


def _item(n, d, it):
    t, iid = it.get("type"), it.get("id")
    if t == "UserMessage":
        return _line(n, d, _text(it.get("content")), role="user", uuid=iid)
    if t == "AgentMessage":
        return _line(n, d, _text(it.get("content")), uuid=iid)
    if t == "Reasoning":
        # Only the summary the chair's own screen shows (p0); the encrypted content never leaves the file.
        s = "\n".join(x if isinstance(x, str) else _text([x]) for x in it.get("summary_text") or [])
        return _line(n, d, "[reasoning] " + s, uuid=iid) if s.strip() else None
    if t == "McpToolCall":
        name = f"{it.get('server')}.{it.get('tool')}"
        res = it.get("result") or {}
        out = _text(res.get("content")) if isinstance(res, dict) else _text(res)
        return [_use(n, d, name, it.get("arguments") or {}, iid),
                _result(n, d, out or _text(it.get("error")), iid, it.get("status"))]
    if t == "CommandExecution":
        parsed = [c.get("cmd") for c in it.get("parsed_cmd") or [] if isinstance(c, dict) and c.get("cmd")]
        cmd = " && ".join(parsed) or " ".join(map(str, it.get("command") or []))
        out = it.get("aggregated_output") or it.get("stdout") or ""
        code = it.get("exit_code")
        return [_use(n, d, "shell", {"command": cmd}, iid),
                _result(n, d, (f"exit {code}\n" if code is not None else "") + out, iid, it.get("status"))]
    if t == "FileChange":
        files = {p: (c or {}).get("type") for p, c in (it.get("changes") or {}).items()}
        return [_use(n, d, "patch", files, iid), _result(n, d, f"{len(files)} file(s)", iid, it.get("status"))]
    if t in ("WebSearch", "Extension"):
        return _use(n, d, "search", {"query": it.get("query")}, iid)
    if t == "ImageView":
        return _use(n, d, "view_image", {"path": it.get("path")}, iid)
    if t == "ContextCompaction":
        return _line(n, d, "context compacted", role="system", uuid=iid)
    return _line(n, d, f"[{t}]", uuid=iid)          # a new item type shows up named, never silently dropped


def compact_line(d, n, f):
    """One rollout line -> a line, a list of lines, or None. `f` is the request's file context."""
    t, p = d.get("type"), d.get("payload") or {}
    pt = p.get("type")
    if t == "event_msg":
        if pt == "item_completed":
            it = p.get("item") or {}
            # A direct tool call is written twice: the raw call (below) and then its item. Draw the raw one.
            if it.get("id") in _raw_calls(f, n):
                return None
            return _item(n, d, it)
        if pt == "task_started":
            return _line(n, d, "turn started", role="system")
        if pt in ("task_complete", "turn_aborted"):
            ms = p.get("duration_ms")
            took = f" in {ms / 1000:.1f} s" if isinstance(ms, (int, float)) else ""
            word = "completed" if pt == "task_complete" else f"aborted ({p.get('reason') or '?'})"
            return _line(n, d, f"turn {word}{took}", role="system")
        return None
    if t == "response_item":
        if pt == "custom_tool_call":
            return _use(n, d, p.get("name") or "?", {"input": p.get("input")}, p.get("call_id"))
        if pt == "function_call":
            args = p.get("arguments")
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                pass
            ns = (p.get("namespace") or "").removeprefix("mcp__")      # named as its item names it: server.tool
            return _use(n, d, f"{ns}.{p.get('name') or '?'}" if ns else p.get("name") or "?", args, p.get("call_id"))
        if pt in ("custom_tool_call_output", "function_call_output"):
            return _result(n, d, _text(p.get("output")), p.get("call_id"))
    return None
