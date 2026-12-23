"""P54-3 step 1: the Agent Hours card's figure. Seated minus idle (room/seatedhours.py owns the rules), kept current by reading only the
log rows added since the last pass, because the whole-log scan no longer finishes inside its budget (orch 1510369).

INVARIANT: the state's totals are the active time of the signal rows with rowid <= `cursor`. The log stamps a row's ts as it appends it,
so each chair's signals arrive in time order, and its newest counted second (`last`) is all a later window needs. Named residual
(orch 1510656): a signal older than that second adds nothing; it is counted in `regressions`, never rebuilt for.

Spans are rebuilt from every lifecycle row each step and none is stored, so a row that opens a span after its signals were read leaves
them uncounted. A new RULES or T, or a cursor past the log's head, reads again from the first row. Until a pass reaches the head, the
card's stored figure stands: no partial one is published.

P54-19: beside the card runs a shadow, `measured`: the union of the same signal windows and each measured run time
(seatedhours.measured_rows). A measured run reaches further back than signals already counted, so `last` cannot serve it: the
shadow holds its counted intervals and adds only what a new one does not cover. A run is capped at MEASURED_CAP_S, and an
interval that ended more than that before the newest one is dropped: no later window reaches it. Each newly covered second is
credited to the vendor of the span that owns its interval's end. The card's own totals never read a measured row."""
import datetime
import time

from . import arcid, config, db, jsonstore, seatedhours as sh

RULES = 6               # bump when what counts changes (seatedhours' signals or spans included): the next pass rereads the whole log
PATH = config.STATE / "seated_hours.json"
REFRESH_S = 900
CHUNK = 20_000          # rowids one step reads
PAUSE_S = 0.5           # between steps while behind the head, so a first build never holds the daemon
BUDGET_S = 60           # one step's reads; the first step after a boot can outrun 10
MEASURED_CAP_S = 6 * 3600   # the most one measured run adds to the shadow, and how far back it keeps intervals


def _fresh():
    return {"rules": RULES, "t": sh.T_DEFAULT, "cursor": 0, "last": {}, "totals": {}, "regressions": {}, "life_rows": 0,
            "shadow": {"held": {}, "totals": {}, "skipped": 0}}


def load(path):
    state = jsonstore.load(path)
    return state if (state.get("rules"), state.get("t")) == (RULES, sh.T_DEFAULT) else _fresh()


def step(path, state, now=None):
    """Read one chunk of the log at `path` into `state`. -> True when the state now reaches the head. A read that fails raises and
    leaves `state` as it was."""
    conn = sh.connect(path, BUDGET_S)
    try:
        head = sh.head_rowid(conn)
        after = state["cursor"] if state["cursor"] <= head else 0
        upto = min(head, after + CHUNK)
        life = sh.life_rows(conn)
        signals, letters = sh.signal_rows(conn, after, upto), sh.letter_rows(conn, after, upto)
        measured = sh.measured_rows(conn, after, upto)
    finally:
        conn.close()
    if after != state["cursor"]:
        state.update(_fresh())
    spans = sh.seat_spans(life, int(time.time() if now is None else now))     # read after the rows: none is later than it
    held = {}
    for s in spans:
        held.setdefault((s["arc"], s["chair"]), []).append(s)
    points = sh.points_by_chair(signals, letters, spans)[0]
    _count(state, held, points)
    _shadow(state["shadow"], held, points, measured)
    state["cursor"], state["life_rows"] = upto, len(life)
    return upto == head


def _union(held, lo, hi):
    """Add [lo, hi] to `held`, disjoint sorted intervals none of which ends after `hi`. -> the seconds it newly covers."""
    taken = 0
    while held and held[-1][1] >= lo:
        a, b = held.pop()
        taken, lo = taken + b - a, min(lo, a)
    held.append([lo, hi])
    return hi - lo - taken


def _shadow(shadow, spans, points, measured):
    """P54-19: union each signal's T window and each measured run into `shadow`, per arc and chair, clipped to the span that
    owns its end. An end older than the newest one held is skipped and counted, as `_count` does. Vendors share a chair's
    intervals: a span whose vendor is proven later must not count the same seconds again."""
    windows = {key: [(sec, sh.T_DEFAULT) for sec, _name in chair_points] for key, chair_points in points.items()}
    for sec, arc, chair, seconds in measured:
        if sec is not None and (arc, chair) in spans and seconds is not None and seconds > 0:
            windows.setdefault((arc, chair), []).append((sec, min(int(seconds), MEASURED_CAP_S)))
    for (arc, chair), ends in windows.items():
        chair_held = shadow["held"].setdefault(arc, {}).setdefault(chair, [])
        total = shadow["totals"].setdefault(arc, dict.fromkeys(sh.KINDS, 0))
        shadow["skipped"] += _union_chair(sh._index(spans[(arc, chair)]), chair_held, ends, total)


def _union_chair(index, held, ends, total):
    """Union one chair's (end, window) pairs into its held intervals, adding the seconds newly covered to `total` under the owning
    span's vendor. -> the ends skipped."""
    skipped = 0
    for sec, window in sorted(ends):
        owner = sh._owner(index, sec)
        if owner is None:
            continue
        if held and sec < held[-1][1]:
            skipped += 1
            continue
        lo = max(sec - window, owner["start"])
        if sec > lo:
            total[owner["vendor"]] += _union(held, lo, sec)
            while held[0][1] < sec - MEASURED_CAP_S:
                held.pop(0)
    return skipped


def _count(state, held, points):
    """Add each point's T window to its vendor's total: clipped to the span that owns it and to what `last` has already covered."""
    for (arc, chair), chair_points in points.items():
        index = sh._index(held[(arc, chair)])
        last = state["last"].setdefault(arc, {}).setdefault(chair, {})
        total = state["totals"].setdefault(arc, dict.fromkeys(sh.KINDS, 0) | {"since": None})
        for sec, _name in chair_points:
            owner = sh._owner(index, sec)
            vendor = owner["vendor"]
            before = last.get(vendor, 0)
            if sec < before:
                key = f"{arc}/{chair}"
                state["regressions"][key] = state["regressions"].get(key, 0) + 1
                continue
            last[vendor] = sec
            lo = max(sec - sh.T_DEFAULT, owner["start"], before)
            if sec > lo:
                total[vendor] += sec - lo
                total["since"] = lo if total["since"] is None else min(total["since"], lo)


def figures(state):
    """-> {arc: {"claude", "codex", "unknown": hours, "measured": the shadow's total hours, "measured_claude", "measured_codex",
    "measured_unknown": its hours by vendor, "since": the first counted activity, "as_of": now}}; an arc with none is left out."""
    as_of, shadow = db.utc_now(), state["shadow"]["totals"]
    return {arc: {**{v: round(t[v] / 3600, 4) for v in sh.KINDS}, "as_of": as_of,
                  "measured": round(sum(shadow.get(arc, {}).values()) / 3600, 4),
                  **{f"measured_{v}": round(shadow.get(arc, {}).get(v, 0) / 3600, 4) for v in sh.KINDS},
                  "since": datetime.datetime.fromtimestamp(t["since"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for arc, t in state["totals"].items() if t["since"] is not None}


def refresh(path, publish, stop, *, state_path=None, record_path=None):
    """One pass: step to the head, saving after each chunk, then store the figures and tell the open pages. A step that fails raises:
    the poller names it, and the last saved step and the card's figure stand."""
    state_path = state_path or PATH
    state = load(state_path)
    while True:
        at_head = step(path, state)
        jsonstore.write_atomic(state_path, state)
        if at_head:
            break
        if stop.wait(PAUSE_S):
            return
    arcid.put_seated(figures(state), record_path)
    publish()
