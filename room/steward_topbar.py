"""P38 (orch G264, revw2 1112499): the data behind the Steward cockpit's top bar. One flow, no poller and no probe:

    producer   a linked room's verified brief or state answer (the room exports `ledger` and `usage`, steward_export), ingested after
               the receipt echo by the Steward OC's own read; and Watch.samples, the scheduled passes' last readings (steward_watch)
    cache      one small `steward_sample` system event per ingested answer, whitelisted and capped, in this room's own log. It is not a
               capped kind, so a dormant room's last sample and its own time survive a restart
    read       view(): the newest sample per room and kind, plus Watch.sampled(). Nothing runs, nothing is sent, no room is called.

P36-26 adds one more producer on the same flow: a verified room_read(push) answer, kept per room (ingest_push) and merged by pushlog_view.

A room that does not send a field, a reply that is unknown or malformed and a failed append all leave NO sample: a missing key is
"unavailable", never zero. sampled_at is this daemon's clock when the verified answer was taken; a reporter's own read_at, refresh and
window reset are carried through unchanged."""
import time

from . import db, registry, steward_export

EVENT = "steward_sample"
KINDS = {"brief": "ledger", "state": "usage"}        # the answer's endpoint -> the one field this module keeps from it
WEEK = 10080                                          # minutes: the only window the top bar shows
REPORTERS_MAX, WINDOWS_MAX = 8, 6
PUSH_KIND = "push_log"           # P36-26: a room_read kind=push answer's sample. Not in KINDS, whose keys are link endpoints, and a room_push answer's is "push"
PUSH_ROWS_MAX, PUSHLOG_MAX = 20, 100                  # rows kept per room, and rows the merged log serves


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _ledger(raw):
    """-> {total, done, deferred} or None. done + deferred over total is a number no ledger holds, so it is refused."""
    got = steward_export.project(raw, steward_export.LEDGER_COUNTS, "ledger", []) if isinstance(raw, dict) else None
    if not got or set(got) != set(steward_export.LEDGER_COUNTS) or any(_count(v) is None for v in got.values()):
        return None
    return got if got["done"] + got["deferred"] <= got["total"] else None


def _usage(raw):
    """-> {"reporters": [...]} or None. A reporter keeps only the whitelisted fields; one without an id, or a window without an id, whole
    minutes and a used share, is dropped. A room that measured no reporter says so with an empty list; a missing or unknown field is None."""
    if not isinstance(raw, dict) or not isinstance(raw.get("reporters"), list):
        return None
    out = []
    for r in raw["reporters"][:REPORTERS_MAX]:
        row = steward_export.project(r, steward_export.USAGE_REPORTER, "usage", []) if isinstance(r, dict) else None
        if not row or "id" not in row:
            continue
        windows = [steward_export.project(w, steward_export.USAGE_WINDOW, "usage.windows", [])
                   for w in (r.get("windows") if isinstance(r.get("windows"), list) else [])[:WINDOWS_MAX] if isinstance(w, dict)]
        row["windows"] = [w for w in windows if w and {"id", "minutes", "used_pct"} <= set(w)]
        if row["windows"]:
            out.append(row)
    return {"reporters": out}


def ingest(log, store, arc, room, endpoint, receipt, answer, wall=time.time):
    """Keep one verified answer's top-bar field. Call it ONLY after the receipt echo held (mcp._echoes). -> None when nothing was due
    (another endpoint, a room that sends no such field, a malformed one) or the sample was recorded; a string naming the failure when the
    append did not hold, so the caller says so and still returns the read it verified."""
    field = KINDS.get(endpoint)
    data = answer.get("data") if isinstance(answer, dict) else None
    if field is None or not isinstance(data, dict) or not (isinstance(room, str) and registry.ID.fullmatch(room)):
        return None
    kept = (_ledger if field == "ledger" else _usage)(data.get(field))
    if kept is None:
        return None
    try:
        db.record(log, store, frm="room", to=["room"], kind="system", arc=arc, body=f"topbar {field} of {room} {receipt[:8]}",
                  meta={"event": EVENT, "room": room, "kind": endpoint, "receipt_id": receipt, "sampled_at": int(wall()), "fields": {field: kept}})
    except Exception as e:                    # noqa: BLE001: named to the caller, whose verified read stands
        return f"the {field} sample of {room} was not recorded ({type(e).__name__})"
    return None


def _push(raw):
    """-> {rows, more} or None. `raw` is a verified room_read(push) answer's data: the rows are re-projected through the export's own PUSH_ROW
    whitelist and need an id and a time (a row without either cannot be ordered), at most PUSH_ROWS_MAX are kept, and every row not kept
    stays counted in `more`. A valid empty list is a real "no pushes"; a malformed answer, or one whose every row is unusable, is None."""
    more, rows = raw.get("more") if isinstance(raw, dict) else None, raw.get("rows") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or _count(more) is None:
        return None
    kept = [r for r in (steward_export.project(r, steward_export.PUSH_ROW, "push", []) if isinstance(r, dict) else None
                        for r in rows[:PUSH_ROWS_MAX]) if r and {"id", "ts"} <= set(r)]
    return {"rows": kept, "more": more + max(0, len(rows) - PUSH_ROWS_MAX)} if kept or not rows else None


def ingest_push(log, store, arc, room, receipt, answer, wall=time.time, read_s=None):
    """Keep one verified room_read(push) answer as that room's push-log sample (P36-26); it replaces the room's older one in the view. Call it ONLY
    after the receipt echo held (mcp._room_read). Same returns as ingest: None when nothing was due or it was recorded, a string when the append failed.
    2a: the answer's `control`, re-projected through steward_export.project_control, rides the same sample with its OWN time: `control_at` (and
    `read_s`, the seconds this read took) are written only when the control validated AND read_s is a finite number >= 0, so rows that read fine
    beside a malformed or absent control never advance the control's age (the view takes it from the room's newest event that has control_at)."""
    data = answer.get("data") if isinstance(answer, dict) else None
    kept = _push(data) if isinstance(room, str) and registry.ID.fullmatch(room) else None
    if kept is None:
        return None
    at, fields, extra = int(wall()), {"push": kept}, {}
    control = steward_export.project_control(data.get("control")) if steward_export.finite(read_s) and read_s >= 0 else None
    if control is not None:
        fields.update(control=control, read_s=read_s)
        extra["control_at"] = at
    try:
        db.record(log, store, frm="room", to=["room"], kind="system", arc=arc, body=f"topbar push of {room} {receipt[:8]}",
                  meta={"event": EVENT, "room": room, "kind": PUSH_KIND, "receipt_id": receipt, "sampled_at": at, "fields": fields, **extra})
    except Exception as e:                    # noqa: BLE001: named to the caller, whose verified read stands
        return f"the push sample of {room} was not recorded ({type(e).__name__})"
    return None


def _latest(store):
    """-> {(room, kind): meta} of the newest steward_sample per room and answer kind (first-sight order, so the last wins)."""
    out = {}
    for e in store.bucket(("event", EVENT)):
        m = e.get("meta") or {}
        if isinstance(m.get("room"), str) and (m.get("kind") in KINDS or m.get("kind") == PUSH_KIND) and isinstance(m.get("fields"), dict) and _count(m.get("sampled_at")) is not None:
            out[(m["room"], m["kind"])] = m
    return out


def view(store, watch=None):
    """The cockpit's top-bar payload, from caches only: {memory?, disk?, usage, projects}. memory and disk are the scheduled passes' last
    readings (absent until a pass ran); usage is one reporter per reporter id (the vendor): its weekly windows from the room whose read_at
    is newest, with that room and its sampled_at; projects is each room's last ledger counts with its sampled_at, never a guessed zero."""
    out = {}
    for name, sample in (watch.sampled() if watch is not None else {}).items():
        if name in ("memory", "disk"):
            out[name] = sample
    latest, best, projects = _latest(store), {}, []
    for (room, kind), m in sorted(latest.items()):
        if kind == "brief" and "ledger" in m["fields"]:
            projects.append({"room": room, "sampled_at": m["sampled_at"], **m["fields"]["ledger"]})
        for r in (m["fields"].get("usage") or {}).get("reporters", []) if kind == "state" else []:
            weekly = [w for w in r.get("windows", []) if w.get("minutes") == WEEK]
            row = {**r, "windows": weekly, "room": room, "sampled_at": m["sampled_at"]}
            old = best.get(r.get("id"))
            if weekly and (old is None or (r.get("read_at") or "", m["sampled_at"]) > (old.get("read_at") or "", old["sampled_at"])):
                best[r.get("id")] = row
    out["usage"] = {"reporters": [best[k] for k in sorted(best)]}
    out["projects"] = projects
    return out


def _event_order(row):
    """Newest first by the event's own time, then its room-local number; never by when the sample was taken."""
    return row["ts"], int(row["id"].partition(":")[2] or 0) if row["id"].startswith("room:") else 0


def pushlog_view(store):
    """P36-26: the all-rooms push and denial log, from the caches only: each room's newest push sample merged newest-event-first. `rooms` lists every
    room that was read, an empty one included, with its sampled_at and `more` (rows the room had that this cache does not hold), so "no pushes
    as of T" differs from a room never read, and a log cut at PUSHLOG_MAX says how many rows it dropped (`cut`). It is a sample, never a history."""
    rooms, rows = [], []
    for (room, kind), m in sorted(_latest(store).items()):
        got = m["fields"].get("push") if kind == PUSH_KIND else None
        if not isinstance(got, dict) or not isinstance(got.get("rows"), list) or _count(got.get("more")) is None:
            continue
        rooms.append({"room": room, "sampled_at": m["sampled_at"], "rows": len(got["rows"]), "more": got["more"]})
        rows += [{**r, "room": room, "sampled_at": m["sampled_at"]} for r in got["rows"]]
    rows.sort(key=_event_order, reverse=True)
    return {"rows": rows[:PUSHLOG_MAX], "cut": max(0, len(rows) - PUSHLOG_MAX), "limit": PUSHLOG_MAX, "rooms": rooms, "control": _controls(store)}


def _controls(store):
    """P36-26 2a: each room's newest push control, from the newest event of that room that carries one (control_at), not from its newest push
    sample, so a later read whose control was malformed or absent leaves the earlier control and its time where they were. Re-projected on the way
    out; a room that never sent a control is absent here ("control not sampled"). `sampled_at` is this daemon's epoch SECONDS when the read was taken,
    `read_s` the seconds it took, `age_s` the room's own control age as it sent it: the page adds all three (2a C1)."""
    held = {}
    for e in store.bucket(("event", EVENT)):
        m = e.get("meta") or {}
        f = m.get("fields") if isinstance(m.get("fields"), dict) else {}
        control = steward_export.project_control(f.get("control"))
        if (isinstance(m.get("room"), str) and m.get("kind") == PUSH_KIND and _count(m.get("control_at")) is not None and control is not None
                and steward_export.finite(f.get("read_s")) and f["read_s"] >= 0):
            held[m["room"]] = {"room": m["room"], "sampled_at": m["control_at"], "read_s": f["read_s"], **control}
    return [held[room] for room in sorted(held)]
