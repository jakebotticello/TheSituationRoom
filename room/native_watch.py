"""The native-mail watch (P18-13 piece B, S2; plan r9 §2-§3): when a native chair's mail path stops moving, the room
PAUSES it loudly and does nothing cleverer.

    watch_pass(room, now)   -> the notes it fired. Run from an existing pass; it starts no thread.
    delivery_rows(room)     -> {chair: {needs_resolve, delivery_unknown, fenced}}: what the cockpit shows per chair.

A chair whose newest transport epoch is native and enabled is FENCED (batches.fence: held by nobody, so no transport
delivers) when
  · an unread `order` to it has waited ORDER_AGE_S behind a busy chair (a native chair takes mail only when idle, so an order
    behind a long turn is the one thing the pilot accepted delay for, and not forever). The wait counts from the later of
    the order and the first pass that saw the chair busy, and an order inside a BOUND, running turn is the chair working on
    it, not waiting. Or
  · its mod has been silent for SILENT_S (no native/status call; `room.native_seen[chair]`, epoch seconds), counted from
    the later of its last call and this generation's first look.
One loud note goes to the OC holders (else the DESK holders, never the owner), once per order id, and the fence is the whole
remedy: this never enables a transport, never releases or re-offers an attempt, never respawns. A noted order is not
watched again, even after a person re-enables native: it can then wait with no second signal. A standing attempt changes
the note's words, not the action. The way out is OC or the owner: respawn the chair (a new generation's native hello lifts the
fence, native.py), or a recorded release.
"""
import time

from . import batches, bridge, db, roomconfig

TRANSPORT = "native"
ORDER_AGE_S = 120
SILENT_S = 90               # above the mod's own worst case (register.ts: 60 s backoff cap + a 10 s call + a 2 s tick)


def _m(e):
    return (e or {}).get("meta") or {}


def _native_enabled(store, chair):
    transport, _, enabled = batches._active(store, chair)
    return transport == TRANSPORT and enabled


def _running(store, chair):
    """Ids of mail inside a BOUND native attempt nothing has closed: the chair is working a turn that carries them."""
    return {i for a in batches.unresolved(store, chair) if a["bound"] for i in a["ids"]}


def _busy_since(room, chair, now):
    """When the first pass that saw this chair busy did (None while it is not): an order's wait counts from here."""
    seen = room.__dict__.setdefault("native_watch_busy", {})
    if room.occupancy.state(chair) != "busy":
        seen.pop(chair, None)
        return None
    return seen.setdefault(chair, now)


def _stale_order(room, chair, cur, now, fired):
    """(the oldest unread order to a BUSY chair that has waited more than ORDER_AGE_S behind it and has no note yet, seconds
    waited), or None. An order the transport carries is the only kind that waits: one to `room` is never put in a batch."""
    busy = _busy_since(room, chair, now)
    if busy is None:
        return None
    store = room.store
    held, running = bridge.unconfirmed(store, chair), _running(store, chair)   # delivery unknown or in a running turn
    names = roomconfig.address_names(chair)
    for e in bridge.unread(store, chair, room.since_of(chair), cur.generation):
        ts = bridge.epoch_of(e)
        waited = None if ts is None else now - max(ts, busy)
        if (e.get("kind") == "order" and e["id"] not in fired and e["id"] not in held and e["id"] not in running
                and waited is not None and waited > ORDER_AGE_S and bridge._addressed_to(e, chair, names)):
            return e, int(waited)
    return None


def _silent(room, chair, generation, now):
    """True when the mod has not asked for status in SILENT_S. The clock runs from the later of its last call and this
    generation's first look, so a restart never fences every native chair at once and a successor is never fenced for its
    predecessor's silence."""
    first = room.__dict__.setdefault("native_watch_since", {}).setdefault((chair, generation), now)
    return now - max(getattr(room, "native_seen", {}).get(chair) or 0, first) > SILENT_S


def _fired(store):
    """Order ids a fence note was already raised for, from the log: a restart does not raise one twice."""
    return {_m(e).get("order_id") for e in store.bucket(("event", "native_fence")) if _m(e).get("order_id")}


def _fire(room, chair, why, order):
    store, log, arc = room.store, room.log, room._arc(chair)
    standing = batches.unresolved(store, chair)
    epoch = batches.fence(store, log, chair, arc, TRANSPORT)        # first: a crash after it leaves the chair paused
    text = (f"{chair}'s native mail is FENCED at epoch {epoch}: {why}. Nothing delivers to it until you act: respawn it "
            f"(a new generation's native hello lifts the fence), or decide the standing attempt(s). "
            + (f"{len(standing)} attempt(s) stand ({', '.join(a['claim_id'] for a in standing)}); none is released or "
               "re-sent." if standing else "No attempt stands."))
    meta = {"event": "native_fence", "chair": chair, "epoch": epoch, "why": why,
            "standing": [a["claim_id"] for a in standing], **({"order_id": order["id"]} if order else {})}
    refs = [order["id"]] if order else []
    return db.record(log, store, frm="room", to=roomconfig.current().incident_to(arc, chair), kind="say", arc=arc,
                     refs=refs, body=text, meta=meta)


def watch_pass(room, now=None):
    """One look at every chair. `now` is epoch seconds. -> the note events fired (each also fenced its chair)."""
    now = time.time() if now is None else now
    fired, notes = _fired(room.store), []
    for chair in list(room.occupancy.adapters):
        cur = room.occupancy.ref(chair)
        if cur is None or not _native_enabled(room.store, chair):
            continue
        stale = _stale_order(room, chair, cur, now, fired)
        order = stale[0] if stale else None
        if order is not None:
            why = f"order {order['id']} has waited {stale[1]}s behind a busy chair (limit {ORDER_AGE_S}s)"
        elif _silent(room, chair, cur.generation, now):
            why = f"its mod has been silent for over {SILENT_S}s"
        else:
            continue
        notes.append(_fire(room, chair, why, order))
    return notes


def _ages(stamps, now):
    ages = [now - ts for ts in map(lambda s: bridge.epoch_of({"ts": s}), stamps) if ts is not None]
    return int(max(ages)) if ages else None


def _timed(laps, name, fn, *args, **kw):
    """fn(*args, **kw), its seconds added to laps[name] when `laps` is a dict."""
    if laps is None:
        return fn(*args, **kw)
    started = time.perf_counter()
    try:
        return fn(*args, **kw)
    finally:
        laps[name] = laps.get(name, 0.0) + time.perf_counter() - started


def delivery_rows(room, now=None, laps=None, probe=None):
    """-> {chair: {"needs_resolve": {count, oldest_age_s}, "delivery_unknown": {count, oldest_age_s}, "fenced": bool}}, only
    for chairs with something to show. needs_resolve is an ambiguous native attempt (batches.unresolved), delivery_unknown
    is mail submitted whose read nothing confirmed (bridge.unconfirmed). Ages are None when a time cannot be read.
    `laps`, a dict, gets the seconds those two calls took, summed over the chairs, as "unresolved" and "unconfirmed". `probe`
    (room/scanprobe.py) is handed to both, to split those seconds; with none they are called exactly as before."""
    now = time.time() if now is None else now
    out, kw = {}, {} if probe is None else {"probe": probe}
    for chair in list(room.occupancy.adapters):
        stuck = [a for a in _timed(laps, "unresolved", batches.unresolved, room.store, chair, **kw) if a.get("stage") == "needs_resolve"]
        unknown = _timed(laps, "unconfirmed", bridge.unconfirmed, room.store, chair, **kw)
        newest = batches._newest(room.store, chair)
        fenced = bool(newest and newest["transport"] == TRANSPORT and newest["state"] == "fenced")
        if stuck or unknown or fenced:
            ages = [a["age_s"] for a in stuck if a.get("age_s") is not None]
            out[chair] = {"needs_resolve": {"count": len(stuck), "oldest_age_s": max(ages) if ages else None},
                          "delivery_unknown": {"count": len(unknown), "oldest_age_s": _ages(unknown.values(), now)},
                          "fenced": fenced}
    return out
