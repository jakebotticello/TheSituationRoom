"""Usage: every vendor's rate-limit windows, from measured sources only, as ONE canonical collection (oc#54; owner
room:13795; oc room:14252/14559, cxc2 room:14212; the contract to the web is cc5 room:14747).

    store.set_usage(build_usage(handles))       handles: chair -> its occupant's runtime handle (context.handles_of)

    {"reporters": [{"id", "label", "source", "read_at", "plan",
                    "windows": [{"id", "label", "minutes", "used_pct", "resets_at"}]}], in SOURCES order
     "absent": {"<id>": "<why it has no reading>"}}                                    diagnostics; never rendered

A reporter is present iff its source read something, and its values are shown as they are (0 is a reading). A source
with no reading is absent: no row, and its reason in `absent`. None reporting → [], and the page hides the card. The
page renders the collection generically: every label comes from here (the registry's for a vendor, `window_label` for a
window), so a third vendor needs only a `Source` entry, never a web change.

WHERE:
    Claude   a room Claude chair's statusline payload (status.json): Claude Code's own `rate_limits`, which its docs
             say appear after the session's first response. The newest payload that carries them wins.
    Codex    a room Codex chair's rollout: the newest `token_count` event's `rate_limits` (primary, secondary).
Transcripts carry no rate limits (grepped 2026-09-20), so they are not a source.
"""
import collections

from . import context

Source = collections.namedtuple("Source", "id label read")        # read(handles) -> a report dict, or None/"<why>"


def window_label(minutes):
    """A window's display label, the room's, so the page has no window branches."""
    return {300: "Session", 10080: "Weekly"}.get(minutes) or (f"{minutes // 60}h" if minutes else "window")


def window(wid, minutes, used_pct, resets_at):
    """`used_pct` is the USED share, 0-100 (cxc2 room:14781): both vendors report used, never remaining."""
    return {"id": wid, "label": window_label(minutes), "minutes": minutes, "used_pct": float(used_pct),
            "resets_at": resets_at}


def _claude_window(wid, minutes, w):
    if not isinstance(w, dict) or not isinstance(w.get("used_percentage"), (int, float)):
        return None
    return window(wid, minutes, w["used_percentage"], context.iso(w.get("resets_at")))


def claude(handles):
    best, checked = None, []
    for chair, h in sorted(handles.items()):
        if not (isinstance(h, dict) and h.get("dir")):
            continue
        status, mtime = context.read_status(h["dir"])
        checked.append(chair)
        rl = (status or {}).get("rate_limits")
        if not isinstance(rl, dict):
            continue
        windows = [w for w in (_claude_window("five_hour", 300, rl.get("five_hour")),
                               _claude_window("seven_day", 10080, rl.get("seven_day"))) if w]
        if not windows:
            continue
        at = (status or {}).get("_room_read_at") or mtime
        if best is None or at > best[0]:
            best = (at, chair, windows)
    if best is None:
        why = f"checked {', '.join(checked)}" if checked else "no room Claude chair is seated"
        return f"no room Claude chair's statusline carries rate_limits ({why})"
    at, chair, windows = best
    return {"source": f"{chair}'s statusline", "read_at": context.iso(at), "plan": None, "windows": windows}


def _codex_window(w):
    if not isinstance(w, dict) or not isinstance(w.get("used_percent"), (int, float)):
        return None
    minutes = w.get("window_minutes")
    return window(f"w{minutes}", minutes, w["used_percent"], context.iso(w.get("resets_at")))


def codex(handles):
    best, checked = None, []
    for chair, h in sorted(handles.items()):
        path = getattr(h, "rollout", None) if h is not None and not isinstance(h, dict) else None
        if not path:
            continue
        checked.append(chair)
        d = context._tail_find(path, context.codex_limits)
        if d is None:
            continue
        ts = d.get("timestamp") or ""
        if best is None or ts > best[0]:
            best = (ts, chair, d["payload"]["rate_limits"])
    if best is None:
        why = f"checked {', '.join(checked)}" if checked else "no room Codex chair has a rollout"
        return f"no rollout carries rate_limits ({why})"
    ts, chair, rl = best
    windows = [w for w in (_codex_window(rl.get("primary")), _codex_window(rl.get("secondary"))) if w]
    if not windows:
        return f"{chair}'s rollout carries rate_limits with no window"
    # `refresh: on_turn`: the reading only moves when a Codex turn happens, so a quiet fleet's age is not staleness (P23-82).
    # It is the last turn's reading, not a promise the percent is current: another Codex client outside the room can move
    # the account limit without a room turn. Reading the limit directly stays deferred until that is seen to matter.
    return {"source": f"{chair}'s rollout", "read_at": ts, "plan": rl.get("plan_type"), "windows": windows,
            "refresh": "on_turn"}


# The registry, in display order. A vendor that reports usage adds one Source; nothing else changes.
SOURCES = (Source("claude", "Claude", claude), Source("codex", "Codex", codex))


ABSENT_MAX = 160       # /api/state exposes `absent`: a reason is short, and never a path, a token or exception text


def _reason(text):
    text = " ".join(str(text or "no reading").split())
    return text if len(text) <= ABSENT_MAX else text[:ABSENT_MAX - 1] + "…"


def build_usage(handles=None, sources=SOURCES):
    """A reporter id is unique: the FIRST source registered under an id is used, and a later one is never read, recorded
    in `absent` as `<id>#duplicate` (deterministic, oc room:14795)."""
    handles = handles or {}
    reporters, absent, seen = [], {}, set()
    for s in sources:
        if s.id in seen:
            absent[f"{s.id}#duplicate"] = _reason(f"a second source registered id {s.id!r}; the first is used")
            continue
        seen.add(s.id)
        try:
            got = s.read(handles)
        except Exception as e:            # noqa: BLE001 — one vendor's bad source never costs the others
            got = f"its source failed ({type(e).__name__})"        # the class only: the message may carry a path
        if isinstance(got, dict):
            reporters.append({"id": s.id, "label": s.label, **got})
        else:
            absent[s.id] = _reason(got)
    return {"reporters": reporters, "absent": absent}
