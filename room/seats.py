"""Who each seat is and what it is doing, in words the owner can read (oc#5, room:1327, room:1357).

    annotate(rows, store, cfg=None, decls=None, now=None) -> rows

The roster rows, the log in the store, room.toml and the declarations in; the same rows out with these fields added,
plus one row per relay seat the roster does not already show.

    role            the chair's first room.toml role ("ENG" for eng_cc1), or None: its primary role
    seat_label      the display label, "ENG_cc1" (roomconfig.id_label: the id, uppercased role), or None for an id not in
                    that form; seat_roles: every role it holds
    label           human words for the roles: "Engineer + Desk", "Coordinator", "Test chair", "Codex seat", ...
    task            {text, source: "board" | "say", key, at} or None: the lede of the newest board item the chair
                    CLAIMED or OWNS that is still tobuild; else the subject of its newest message, if under
                    SAY_TASK_MAX_S old; else None
    last_active_at  ISO UTC of the chair's newest event in this arc's log, of any kind; None if it has none
    hidden          True for a test chair (room.toml `walk = false`); for a vacant room row whose seat is working on
                    the relay under the same name (its relay row is the one to show); for another arc's session; and
                    for a seat not declared on this arc that has been quiet QUIET_S
    hidden_why      why, when hidden
    removed         True for a relay participant an OC removed (hidden_seats, oc#222): hidden, and not listed by the roster table
    team            the seat's team id (Chair.team), or None; team_label: its label in state\teams.json (the id if the record will
                    not read, so the roster still draws); lead: the team's LEAD chair, or None (a team with no LEAD is legal)
    presence       "room" (a seated room chair) | "relay" (working over the relay) | "vacant"
    activity        the one word for the tile: a seated chair's state (busy, idle, starting, ...); for a seat on the
                    relay, "active" (an event under ACTIVE_S old) or "idle"; "vacant" for an empty chair

A RELAY SEAT is a sender of relay mail in the last RELAY_WINDOW_S that declared itself (the librarian's declarations
name its instance) and has no roster row: a Codex seat is not in `claude agents`, so the roster never lists it. Its row
is {origin: "relay", state: "active" | "idle", ...}: active when its newest event is under ACTIVE_S old. A sender that
never declared (jake, an alias such as oc_out) is not a seat and gets no row.
"""
import os
from datetime import datetime, timezone

from . import clock, config, hidden_seats, names, roles as role_table, roomconfig, roster, teams, titles

RELAY_WINDOW_S = 24 * 3600
ACTIVE_S = 10 * 60
# oc room:1582: a message subject older than this is not a task (the owner's frame read a superseded STOP as live), and a seat
# not declared on this arc that has been quiet this long is not drawn (relay-file authors such as oc_out, cxwr).
SAY_TASK_MAX_S = 30 * 60
QUIET_S = 30 * 60
TASK_CHARS = 140
NOT_SEATS = frozenset(("jake", "room", "all"))


_ts = clock.epoch                # the one ISO-to-epoch helper (occ S2)


def declared(path=None, arc=None):
    """{instance: {"seat", "what_for", "declared_utc", "on_arc"}} per instance, folded from roster.load_declarations:
    its newest declaration on `arc` (the room's by default), else its newest with no arc at all (`on_arc` False). {}
    when the file cannot be read: a relay seat is then simply not shown, never guessed. A seat declared only on another
    arc is not this room's seat."""
    arc = arc or config.ROOM_ARC
    try:
        decls = roster.load_declarations(path)
    except (OSError, ValueError):
        return {}
    out = {}
    for d in decls.values():
        if not d["instance"] or d["arc"] not in (arc, None):
            continue
        row = {"seat": d["seat"], "what_for": d["what_for"], "declared_utc": d["declared_utc"], "on_arc": d["arc"] == arc}
        prev = out.get(d["instance"])
        if prev is None or (row["on_arc"], row["declared_utc"]) > (prev["on_arc"], prev["declared_utc"]):
            out[d["instance"]] = row
    return out


def _fold(events, arc):
    """One pass over the log: each author's newest event, newest message, and its board tasks. Only this
    arc's events count (an event with no arc is the room's own). A relay file that mirrors a room chair's message
    (`meta.relay_files`, the bridge's copy for a relay reader) is that chair's room mail, not relay traffic: counting
    it made a seated room chair read as a relay seat (room:1576, cxv2)."""
    return _fold_state(events, arc)[0]


def _order(e):
    return e.get("ts") or "", e.get("seq") or 0


def _fold_event(e, arc, mirrors, state):
    newest, said, relay_from, items, tasks = state
    frm, ts = e.get("from"), e.get("ts")
    if not frm or not ts or e.get("arc") not in (None, arc):
        return
    src = e.get("source") or {}
    if src.get("type") == "relay_file" and os.path.basename(src.get("path") or "") in mirrors:
        return
    newest[frm] = ts
    meta = e.get("meta") or {}
    if src.get("type") == "relay_file":
        relay_from[frm] = ts
    if meta.get("event") == "board" and meta.get("key"):
        key, op = meta["key"], meta.get("op")
        it = dict(items.get(key, {"section": "tobuild", "lede": None}))
        items[key] = it
        if (meta.get("item") or {}).get("lede"):
            it["lede"] = meta["item"]["lede"]
        if op in ("add", "done", "defer", "skip"):
            it["section"] = {"add": "tobuild", "done": "built", "defer": "deferred", "skip": "skipped"}[op]
        # A TASK, not a claim (occ S1, oc room:9976): the newest claim owns the tile.
        if op == "claim":
            it["claimer"] = frm
            tasks.setdefault(frm, []).append((ts, key))
        elif op == "add" and meta.get("owner"):
            tasks.setdefault(meta["owner"], []).append((ts, key))
        return
    if e.get("kind") != "system" and (e.get("subject") or "").strip():
        said[frm] = (ts, e["subject"].strip())


def _fold_state(events, arc):
    mirrors = {os.path.basename(f) for e in events for f in ((e.get("meta") or {}).get("relay_files") or ())}
    state = ({}, {}, {}, {}, {})
    for e in sorted(events, key=_order):
        _fold_event(e, arc, mirrors, state)
    return state, mirrors


def _fold_cached(store, arc):
    """Fold appended, chronological events once; unusual edits rebuild the exact full projection."""
    with store.lock:
        version = getattr(store, "version", None)
        cached = getattr(store, "_seats_fold_cache", None)
        if version is not None and cached and cached[0:2] == (arc, version):
            return cached[5]
        events = store.all_events() if version is not None else tuple(store.events.values())
    if version is None:  # lightweight read-only stores used by callers and tests
        return _fold(events, arc)

    appended = ()
    if cached and cached[0] == arc and version - cached[1] == len(events) - cached[2] > 0:
        appended = sorted(events[cached[2]:], key=_order)
        if _order(appended[0]) < cached[3] or any("relay_files" in (e.get("meta") or {}) for e in appended):
            appended = ()
    if appended:
        old = cached[5]
        state = (dict(old[0]), dict(old[1]), dict(old[2]), dict(old[3]),
                 {chair: list(tasks) for chair, tasks in old[4].items()})
        for e in appended:
            _fold_event(e, arc, cached[4], state)
        mirrors = cached[4]
        last_order = _order(appended[-1])
    else:
        state, mirrors = _fold_state(events, arc)
        last_order = max(map(_order, events), default=("", 0))
    with store.lock:
        if store.version == version:  # an upsert during the fold makes the next reader rebuild
            store._seats_fold_cache = (arc, version, len(events), last_order, mirrors, state)
    return state


def _task(chair, said, items, tasks, now):
    """The newest open board item the chair claimed or owns; else its newest message subject, if under SAY_TASK_MAX_S
    old; else None (the tile then reads its idle time from last_active_at)."""
    for ts, key in reversed(tasks.get(chair, [])):
        it = items.get(key)
        if it and it["section"] == "tobuild" and it["lede"] and it.get("claimer", chair) == chair:
            return {"text": _short(it["lede"]), "source": "board", "key": key, "at": ts}
    if chair in said:
        ts, subject = said[chair]
        if now - (_ts(ts) or 0) < SAY_TASK_MAX_S:
            return {"text": _short(subject), "source": "say", "key": None, "at": ts}
    return None


def _short(text):
    text = " ".join(text.split())
    return text if len(text) <= TASK_CHARS else text[:TASK_CHARS - 1].rstrip() + "…"


def label_of(roles, walk=True, vendor=None):
    if roles:
        return " + ".join(role_table.ROLE_TABLE[r]["role"] for r in roles)
    if not walk:
        return "Test chair"
    return {"codex": "Codex seat", "claude": "Claude seat"}.get(vendor, "Seat")


def _vendor_of_seat(seat):
    s = (seat or "").upper()
    return "codex" if s.startswith("CX") else "claude" if s else None


def _team_view(cfg):
    """({team id: label}, {team id: its LEAD chair}) for the teams `cfg` has members on. The record is read only when some seat
    is on a team. Display only: a record that will not read leaves the labels as the ids (the writers, not the roster, refuse)."""
    members = [(name, c) for name, c in cfg.chairs.items() if c.team]
    if not members:
        return {}, {}
    try:
        labels = {t: r["label"] for t, r in teams.load(teams.path()).items()}
    except teams.TeamError:
        labels = {}
    leads = {}
    for name, c in members:
        if "LEAD" in c.roles:
            leads.setdefault(c.team, name)
    return labels, leads


def annotate(rows, store, cfg=None, decls=None, now=None):
    cfg = cfg or roomconfig.current()
    decls = declared() if decls is None else decls
    team_labels, team_leads = _team_view(cfg)
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    newest, said, relay_from, items, tasks = _fold_cached(store, config.ROOM_ARC)
    fresh = {c for c, ts in relay_from.items() if (_ts(ts) or 0) >= now - RELAY_WINDOW_S}

    removed = hidden_seats.load()

    def fields(chair, vendor, origin, state):
        c = cfg.chairs.get(chair)
        roles = list(c.roles) if c else []
        walk = c.walk if c else True
        if origin == "room":
            presence = "vacant" if state in ("vacant", "detached") else "room"
            if presence == "vacant" and chair in fresh:
                presence = "relay"
        else:
            presence = "relay"
        # `walk = false` names two kinds of chair (oc _780): a TEST chair has no roles (c1, x1) and is never drawn; a
        # RETIRED seat keeps its roles (oc, occ, cc2, cxc) and is hidden only while its room chair has nobody in it.
        # Liveness decides, never the name: a live occupant shows, and another row under the same name (a relay seat,
        # a `claude agents` session) is never hidden for the room chair's config.
        hidden, why = False, None
        if chair in removed:                    # oc#222: an OC removed this relay participant; `seat op=restore` lifts it
            hidden, why = True, "removed from the roster by OC"
        elif c is not None and not walk and not roles:
            hidden, why = True, "a test chair"
        elif c is not None and not walk and origin == "room" and presence == "vacant":
            hidden, why = True, "ended: a retired seat with no one in its room chair"
        team = c.team if c else None
        return {"team": team, "team_label": team_labels.get(team, team), "lead": team_leads.get(team),
                "role": roles[0] if roles else None, "label": label_of(roles, walk, vendor or (c.vendor if c else None)),
                "seat_label": roomconfig.id_label(chair), "seat_roles": roles,
                "task": _task(chair, said, items, tasks, now), "last_active_at": newest.get(chair),
                "hidden": hidden, "hidden_why": why, "removed": chair in removed, "presence": presence}

    def quiet(row):
        """No sign of life for QUIET_S: nothing in this arc's log, and (for a `claude agents` row) no transcript write."""
        ages = [now - t for t in [_ts(row.get("last_active_at"))] if t is not None]
        if isinstance(row.get("last_event_age_s"), (int, float)):
            ages.append(row["last_event_age_s"])
        return not ages or min(ages) >= QUIET_S

    out = []
    for r in rows:
        chair = r.get("chair")
        row = {**r, **fields(chair, r.get("vendor"), r.get("origin"), r.get("state"))}
        if r.get("origin") != "room" and r.get("arc") and r["arc"] != config.ROOM_ARC:
            # Another arc's seat that `claude agents` lists (cc3 on another arc beside cc3 here, room:1576). The roster
            # keeps it; the tiles do not draw it.
            row.update(hidden=True, hidden_why=f"another arc ({r['arc']})")
        elif r.get("origin") != "room" and not r.get("arc") and not row["hidden"] and quiet(row):
            row.update(hidden=True, hidden_why="not declared on this arc, and quiet 30 min")
        out.append(row)
    # A room row with nobody in it whose seat works on the relay (cxw: a room.toml entry it never took) does not count
    # as having a row: its seat gets its relay row below, and the room row hides behind it.
    have = {r.get("chair") for r in out if not (r.get("origin") == "room" and r["presence"] == "relay")}
    for chair in sorted(fresh - have - NOT_SEATS):
        d = decls.get(chair)
        if d is None:
            continue
        vendor = _vendor_of_seat(d.get("seat"))
        age = now - (_ts(newest.get(chair)) or 0)
        row = {"origin": "relay", "chair": chair, "instance": chair, "arc": config.ROOM_ARC, "seat": d.get("seat"),
               "vendor": vendor, "session_id": None, "state": "active" if age < ACTIVE_S else "idle", "can": [],
               "declared": True, "declared_on_arc": d.get("on_arc", True), "what_for": d.get("what_for"), "roles": []}
        row.update(fields(chair, vendor, "relay", row["state"]))
        if not row["declared_on_arc"] and not row["hidden"] and quiet(row):
            row.update(hidden=True, hidden_why="not declared on this arc, and quiet 30 min")
        out.append(row)
    shown = {r.get("chair") for r in out if r.get("origin") != "room" and not r["hidden"]}
    for r in out:
        # A room row with nobody in it whose seat has its own shown row (its relay row, or a Claude seat in `claude
        # agents`): show that one.
        if r.get("origin") == "room" and r["presence"] != "room" and r.get("chair") in shown and not r["hidden"]:
            r.update(hidden=True, hidden_why="working on the relay: its relay row is shown")
    for r in out:
        # One word for the tile. A seated chair: its pane's state. A seat on the relay has no pane, so it reads from its
        # traffic, active or idle; a room chair that is vacant as a chair but works on the relay (cxc, cxw) reads that
        # way too, not "vacant". A Claude relay seat in `claude agents` keeps the vendor's own word.
        if r["presence"] == "relay" and (r.get("origin") == "room" or r.get("session_id") is None):
            r["activity"] = "active" if now - (_ts(r["last_active_at"]) or 0) < ACTIVE_S else "idle"
        else:
            r["activity"] = r.get("state") or r.get("status") or "unknown"
        # The owner's label for the seat (oc _870), display only: the page shows display_name || instance. A room chair's is per chair,
        # so it outlives a handoff's new session (P28-7); any other row's is per session.
        r["display_name"] = names.for_row(r["chair"], r.get("session_id")) if r.get("origin") == "room" and r.get("chair") \
            else names.of(r.get("session_id"))
        # The chair's title (oc room:5029): per chair, so it outlives a handoff. None: the page shows its own fallback.
        r["title"] = titles.of(r.get("chair"))
    return out
