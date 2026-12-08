"""The roster: `claude agents --json` joined to the librarian's declarations.

`claude agents --json` is liveness and the transcript join (cwd + sessionId). The declaration
store (anchor_sessions.json, read-only) adds seat / instance / arc where a session declared;
the join key is the Claude Code session id (`harness_id` in the store), never the seat.
Unjoined sessions still appear, with chair = display name and declared = false.
"""
import json
import os
import subprocess
import time
from datetime import datetime, timezone

from . import cli_path, config, jsonstore
from .transcript import transcript_path

# `claude agents --json` answers in ~0.5 s, but under load it has timed out at 15 s (oc _546, 9-23 22:48). While it
# fails, the pass serves the last list it got, each row saying how old it is, for up to STALE_MAX_S; past that it
# raises, as it always did, so a roster that stays stale is never shown as current.
AGENTS_TIMEOUT_S = 15
STALE_MAX_S = 300
_last = {"agents": None, "at": None}


def run_agents_json(timeout=AGENTS_TIMEOUT_S):
    exe = cli_path.find("claude")
    if not exe:
        raise FileNotFoundError("`claude` not on PATH or in %USERPROFILE%\\.local\\bin")
    p = subprocess.run([exe, "agents", "--json"], capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError(f"claude agents --json rc={p.returncode}: {(p.stderr or p.stdout).strip()[:300]}")
    data = json.loads(p.stdout)
    if not isinstance(data, list):
        raise ValueError("claude agents --json did not return a list")
    return data


def load_declarations(path=None):
    """{harness_id: {"seat","instance","arc","session","sid","declared_utc","what_for"}}, newest declaration per id: the
    room's one parser of the declarations file (seats.declared folds it by instance). Read through jsonstore's cached
    loader in STRICT mode: parsed again only when the file changes, and a missing, unreadable or malformed file RAISES,
    so migrate.declared fails closed."""
    store = jsonstore.peek(str(path or config.DECLS_PATH), strict=True)      # read only: the rows below are built fresh
    out = {}
    for sid, rec in store.items():
        d = rec.get("decl") if isinstance(rec, dict) else None
        if not isinstance(d, dict) or not d.get("harness_id"):
            continue
        row = {"seat": d.get("seat"), "instance": d.get("instance"), "arc": d.get("arc"), "session": d.get("session"),
               "sid": sid, "declared_utc": d.get("declared_utc") or "", "what_for": d.get("what_for")}
        prev = out.get(d["harness_id"])
        if prev is None or row["declared_utc"] > prev["declared_utc"]:
            out[d["harness_id"]] = row
    return out


def relay_row(rows, instance, arc):
    """The roster row of `instance` as a declared relay seat on `arc`, or None: the one answer to "is X a relay seat on
    this arc" in the roster, for approval routing and the migration preflight alike."""
    return next((r for r in rows or () if r.get("instance") == instance and r.get("arc") == arc
                 and r.get("origin") != "room" and r.get("declared", True)), None)


def _iso_ms(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError):
        return None


def _unread(store, instance, arc):
    """Mail in <arc>\\inbox addressed to `instance` (directed, or a broadcast without its marker)."""
    if not instance or not arc:
        return None
    n = 0
    with store.lock:
        for ev in store.events.values():
            if ev.get("arc") != arc or ev.get("from") == instance:
                continue
            if (ev.get("source") or {}).get("folder") != "inbox":
                continue
            if ev.get("to") == [instance]:
                n += 1
            elif ev.get("to") == ["all"] and instance not in ev.get("read_by", []) and "*" not in ev.get("read_by", []):
                n += 1
    return n


def enrich_room_rows(rows, unread_of, phase_of, requested_of):
    """oc#262: a seated room chair's real `unread` and its `handoff`, on the shared roster so the cockpit, the card and the
    status tool agree. unread_of(chair) -> int (the inbox's own count); phase_of(chair) -> Occupancy.handoff_phase or None;
    requested_of(chair) -> an open handoff request's {"state", "created_at"} or None. A failing source costs that row's
    field (None), never the pass. Observed state and activity are left as they are: `handoff` is an extra label."""
    for row in rows:
        chair = row.get("chair")
        if row.get("origin") != "room" or not chair or not row.get("session_id"):
            continue
        for key, fn in (("unread", unread_of), ("handoff", lambda c: _handoff(c, phase_of, requested_of))):
            try:
                row[key] = fn(chair)
            except (KeyError, TypeError, ValueError, OSError):        # a row's bad record costs its field, not the roster
                row[key] = None
    return rows


def _handoff(chair, phase_of, requested_of):
    got = phase_of(chair)
    if got is not None:
        return got
    req = requested_of(chair)
    if req is None or req["state"] not in ("pending", "starting", "recovering"):
        return None
    # pending: filed, waiting for the turn end; starting/recovering: the spawn is in flight and no candidate is seated yet
    return {"phase": "requested" if req["state"] == "pending" else "booting", "candidate_generation": None,
            "since": req.get("created_at")}


def _agents(store, run, clock):
    """(agents, stale_s): this pass's `claude agents --json`, or the last good one while the call fails. A failure
    is recorded under errors["roster_agents"] until a call succeeds; past STALE_MAX_S it raises."""
    try:
        agents = run()
    except Exception as e:
        age = None if _last["at"] is None else int(clock() - _last["at"])
        if age is None or age > STALE_MAX_S:
            raise
        store.set_error("roster_agents", f"{type(e).__name__}: {e}; serving the list from {age}s ago")
        return _last["agents"], age
    _last.update(agents=agents, at=clock())
    store.set_error("roster_agents", None)
    return agents, None


def own_rows(agents, seating, occupancy):
    """A second room's roster rows: only the sessions this room seated. A handoff candidate is not in `seating` until it
    acks (occupancy._activate), so its live ref counts too, or it never reads idle. `occupancy` may be None at boot."""
    own = {(seating.last(chair) or {}).get("session_id") for chair in seating.chairs}
    if occupancy is not None:
        own |= {getattr(occupancy.ref(chair, "candidate"), "session_id", None) for chair in seating.chairs}
    own.discard(None)
    own.discard("")
    return [row for row in agents if row.get("session_id") in own]


def claude_needed(chairs, occupancy):
    """Whether a pass outside the dev room has a use for `claude agents --json`: a seat configured for Claude, or a Claude successor booting for
    a seat that is not yet one (the registry takes the new vendor only at promotion). With neither, the list names nothing of this room's, and a
    Codex-only PC has no claude CLI to ask: that raise cost the whole pass, so no seat row was ever published. Asked every pass: seats change."""
    if any(c.vendor == "claude" for c in chairs.values()):
        return True
    return occupancy is not None and any(getattr(getattr(occupancy.ref(chair, "candidate"), "adapter", None), "vendor", None) == "claude"
                                         for chair in chairs)


def build_roster(store, run=None, clock=time.time):
    """ROSTER ROW list. Raises on an unreadable source (after STALE_MAX_S of serving the last good one); declaration-
    store trouble is reported per row. `run` and `clock` are for tests."""
    agents, stale_s = _agents(store, run or run_agents_json, clock)
    decl_error = None
    try:
        decls = load_declarations()
    except (OSError, ValueError) as e:
        decls, decl_error = {}, f"{type(e).__name__}: {e}"
    now = datetime.now(timezone.utc).timestamp()
    rows = []
    for a in agents:
        sid = a.get("sessionId") or ""
        d = decls.get(sid) or {}
        tpath = transcript_path(a.get("cwd") or "", sid)
        try:
            age = int(now - os.stat(tpath).st_mtime)
            tstate = "ok"
        except OSError:
            age, tstate = None, f"transcript not found: {tpath}"
        rows.append({
            "chair": d.get("instance") or a.get("name") or sid[:8],
            "arc": d.get("arc"), "seat": d.get("seat"), "instance": d.get("instance"),
            "session_id": sid, "name": a.get("name"), "pid": a.get("pid"), "cwd": a.get("cwd"),
            "kind": a.get("kind"), "vendor": "claude", "status": a.get("status"),
            "started_at": _iso_ms(a.get("startedAt")), "last_event_age_s": age,
            "unread": _unread(store, d.get("instance"), d.get("arc")),
            "declared": bool(d), "declared_session": d.get("session"),
            "transcript": tstate, "declaration_error": decl_error,
            "vendor_stale_s": stale_s,          # None: this pass's list; else the age of the list served
        })
    rows.sort(key=lambda r: (r["arc"] or "~", r["chair"] or ""))
    return rows
