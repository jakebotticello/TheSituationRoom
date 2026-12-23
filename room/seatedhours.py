"""P54-3: seated minus idle, the measure of Agent Hours from the room log (orch GO 1507743, revw 1507698; the owner approved T=5, 1510098).
This module is read-only: it writes nothing, to the log or the arc record. It runs on its own read-only connection under a deadline,
never on the writer lock (the pattern of room/dbmeasure.py). `measure` is the whole-log measurement behind the OC's op=seated;
room/seatedcard.py keeps the card's figure by the same rules, reading only the rows added since its last pass.

Definition: a chair is SEATED from its generation's start to its stop (the tracker's own rule, agenthours.py). It is ACTIVE
where one of its own work signals falls: each signal counts the T seconds before it, clipped to the seated span, and overlapping windows
are counted once, so a silent stretch counts nothing. Idle = seated minus active. Signals are rows the CHAIR produced: its own letters,
final_response, approval, ran, mediated, Codex turn (finished) and item rows, usage_receipt and claude_turn rows. Pokes the ROOM
initiates (woke, inject, batch, wake_held, anchor_due, delivered) are never signals. A Codex turn row is a POINT with a T window; its
full duration appears only as a sensitivity. The claude_turn on/off comparison is a sensitivity to extra telemetry, not a proven
historical undercount. No bound is asserted for the answer: the turn-time total is not a lower bound of it.

A generation's vendor is what the log PROVES: its spawn row's stamp or host, a successor's activation stamp or candidate rollout, or,
before a handoff could change vendor, its predecessor's. With none it is `unknown`: in the total, in neither vendor's figure
(the owner room:1512818). The chair's vendor today is never used: it says nothing about an earlier generation."""
import bisect
import datetime
import json
import sqlite3
import threading
import time

from . import agenthours, arcid, config, db

BUDGET_S = 60
PROGRESS_EVERY = 20000
T_DEFAULT = 300
T_SENSITIVITY = (120, 300, 600, 900, 1800)
WAKE_W = 600             # a run is "wake-only" when it begins within this many seconds after a room-only wake and no other wake joins it
LIFECYCLE = ("spawn", "occupant_activated", "occupant_vacated", "occupant_candidate_failed", "boot_resume_failed", "handoff_lease_granted",
             "occupant_candidate")                  # a candidate row is vendor evidence only
KINDS = agenthours.VENDORS + ("unknown",)
# What a spawn row's body says it brought up (occupancy.py), for the rows written before the vendor was stamped.
HOST_VENDOR = {": pane up,": "claude", ": stream up,": "claude", ": app-server up,": "codex"}
# 5cfd27aa (oc#264), the first code whose handoff could change a chair's vendor: an earlier successor ran on its predecessor's.
SWAP_SINCE = int(datetime.datetime(2026, 10, 8, 0, 3, 32, tzinfo=datetime.timezone.utc).timestamp())
NO_GENERATION = 10 ** 12                            # a spawn naming no generation is filed at rowid - this, below every real one
SIGNALS = ("final_response", "approval", "ran", "mediated", "turn", "item", "usage_receipt", "claude_turn")
LETTERS = ("say", "ask", "answer", "report")
NOT_CHAIRS = ("room", "jake", "all")
SECONDS = "CAST(strftime('%s', ts) AS INTEGER)"
_lock = threading.Lock()


class Busy(RuntimeError):
    """A measurement is already running."""


def _marks(names):
    return ",".join("?" * len(names))


def connect(path, budget_s, clock=time.monotonic):
    """-> a read-only connection in one read transaction, whose statements are aborted once `budget_s` has passed."""
    deadline = clock() + budget_s
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1, isolation_level=None)
    conn.execute("BEGIN")          # before the handler: the abort lands on the first read, inside the caller's try
    conn.set_progress_handler(lambda: 1 if clock() > deadline else 0, PROGRESS_EVERY)
    return conn


def head_rowid(conn):
    return conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]


def life_rows(conn):
    """Every lifecycle row, oldest first; an unstamped spawn's vendor is read off its body. `+rowid` keeps the event-name index:
    ordering on the bare rowid walks the whole table."""
    out = []
    for rowid, sec, arc, meta_json, body in conn.execute(
            f"SELECT rowid, {SECONDS}, arc, meta_json, body FROM events WHERE {db.EVENT_NAME} IN ({_marks(LIFECYCLE)}) ORDER BY +rowid",
            LIFECYCLE):
        meta = json.loads(meta_json)
        if meta.get("event") == "spawn" and meta.get("vendor") not in agenthours.VENDORS:
            meta["vendor"] = next((v for mark, v in HOST_VENDOR.items() if mark in body), None)
        out.append((rowid, sec, arc, meta))
    return out


def signal_rows(conn, after, upto):
    """The signal rows with rowid in (after, upto]. A Codex `userMessage` item is the wake's own input, not the chair's work."""
    return conn.execute(
        f"SELECT {SECONDS}, arc, {db.EVENT_NAME}, COALESCE(json_extract(meta_json, '$.chair'), frm), json_extract(meta_json, '$.status'),"
        f" json_extract(meta_json, '$.duration_ms') FROM events WHERE {db.EVENT_NAME} IN ({_marks(SIGNALS)}) AND rowid > ? AND rowid <= ?"
        f" AND NOT ({db.EVENT_NAME} = 'item' AND json_extract(meta_json, '$.item') IS 'userMessage')",
        SIGNALS + (after, upto)).fetchall()


def letter_rows(conn, after, upto):
    """The chairs' own letters with rowid in (after, upto]."""
    return conn.execute(
        f"SELECT {SECONDS}, arc, frm FROM events WHERE rowid > ? AND rowid <= ? AND kind IN ({_marks(LETTERS)})"
        f" AND frm NOT IN ({_marks(NOT_CHAIRS)}) AND {db.EVENT_NAME} IS NULL", (after, upto) + LETTERS + NOT_CHAIRS).fetchall()


def measured_rows(conn, after, upto):
    """P54-19: the measured run times with rowid in (after, upto], as (the row's logging second, arc, chair, seconds): every
    `tool_time` row, and a valid, on-time seam run's receipt, whose length is ran_at - started_at (None without both) and is
    anchored at the logging second, not at ran_at. None of these is a signal: the card never reads them."""
    return conn.execute(
        f"SELECT {SECONDS}, arc, json_extract(meta_json, '$.chair'), CASE {db.EVENT_NAME} WHEN 'tool_time'"
        " THEN json_extract(meta_json, '$.duration_ms') / 1000.0 ELSE strftime('%s', json_extract(meta_json, '$.receipt.ran_at'))"
        " - strftime('%s', json_extract(meta_json, '$.receipt.started_at')) END"
        f" FROM events WHERE {db.EVENT_NAME} IN ('tool_time', 'seam_run_result') AND rowid > ? AND rowid <= ?"
        f" AND ({db.EVENT_NAME} = 'tool_time' OR (json_extract(meta_json, '$.valid') IS 1 AND json_extract(meta_json, '$.late') IS 0))",
        (after, upto)).fetchall()


def scan(path, budget_s, clock=time.monotonic):
    """-> {"complete", "error", "head", "life": [(rowid, sec, arc, meta)], "signals": [(sec, arc, name, chair, status, duration_ms)],
    "letters": [(sec, arc, frm)], "wakes": [(rowid, sec, arc, chair, sender)]}: one snapshot of the log's rows that matter, read-only."""
    out = {"complete": False, "error": None, "head": 0, "life": [], "signals": [], "letters": [], "wakes": []}
    try:
        conn = connect(path, budget_s, clock)
    except sqlite3.Error as e:
        out["error"] = f"open: {type(e).__name__}: {e}"
        return out
    try:
        out["head"] = head_rowid(conn)
        out["life"] = life_rows(conn)
        out["signals"] = signal_rows(conn, 0, out["head"])
        out["letters"] = letter_rows(conn, 0, out["head"])
        out["wakes"] = conn.execute(          # one row per (wake, letter it was woken for): the letter's sender classifies the wake
            f"SELECT w.rowid, {SECONDS.replace('ts', 'w.ts')}, w.arc, json_extract(w.meta_json, '$.chair'), r.frm FROM events w,"
            f" json_each(w.refs_json) j JOIN events r ON r.rowid = CAST(substr(j.value, 6) AS INTEGER)"
            f" WHERE {db.EVENT_NAME.replace('meta_json', 'w.meta_json')} = 'woke'").fetchall()
        out["complete"] = True
    except sqlite3.OperationalError as e:
        out["error"] = "deadline: the scan was aborted at its budget" if "interrupted" in str(e) else f"{type(e).__name__}: {e}"
    except (sqlite3.Error, OSError, ValueError) as e:
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        conn.close()
    return out


def seat_spans(life, end_sec):
    """The tracker's own seated rule over the lifecycle rows: a generation starts at the first row naming it and ends at its stop row or
    its successor's start; one still open ends at `end_sec`. A resume after a stop opens a second span.
    -> [{arc, chair, generation, vendor (one of KINDS), start, end, open}]."""
    state = ({}, {}, set(), [], {})        # starts, vendors, closed, spans, {(arc, chair): [its no-generation segment, first later named at]}
    for rowid, at, arc, meta in life:
        if arc and at is not None:
            _fold_life(state, rowid, arc, at, meta)
    starts, vendors, _closed, spans, loose = state
    for (arc, chair), (segment, named_at) in loose.items():      # no later spawn or stop: ended where the log names a generation again
        _close_span(state, (arc, chair, segment), starts.get((arc, chair, segment)) if named_at is None else named_at)
    for key in list(starts):
        _close_span(state, key, end_sec, is_open=True)
    for s in spans:                        # resolved last: a later resume row may be what proves a generation's vendor
        s["vendor"] = vendors.get((s["arc"], s["chair"], s["generation"])) or "unknown"
    return spans


def _close_span(state, key, at, is_open=False):
    """End one generation's span at `at`, once (an open one at the scan's end)."""
    starts, _vendors, closed, spans, _loose = state
    if key in closed and not is_open:
        return
    closed.add(key)
    start = starts.pop(key, None)
    if start is not None and at is not None:
        spans.append({"arc": key[0], "chair": key[1], "generation": key[2], "start": start, "end": max(at, start), "open": is_open})


def _predecessor(starts, arc, chair, generation, meta):
    """The generation a spawn replaces: the row's own `predecessor`, else the newest open generation below it."""
    predecessor = meta.get("predecessor")
    if predecessor is None:
        live = [g for a, c, g in starts if a == arc and c == chair and isinstance(g, int) and isinstance(generation, int) and g < generation]
        predecessor = max(live) if live else None
    return predecessor


def _segment(state, rowid, arc, at, meta):
    """A spawn that names no generation is its own segment, held until its chair's next fresh spawn or stop.
    -> (the row's generation, or the new segment's, and whether the row is a fresh spawn)."""
    loose = state[4]
    chair, generation, event = meta["chair"], meta.get("generation"), meta.get("event")
    if generation is not None:
        for entry in loose.values():
            entry[1] = at if entry[1] is None else entry[1]
    fresh = event == "spawn" and meta.get("action") != "resume"
    if (arc, chair) in loose and (fresh or event in agenthours.END):
        _close_span(state, (arc, chair, loose.pop((arc, chair))[0]), at)
    if fresh and generation is None:
        generation = rowid - NO_GENERATION
        loose[(arc, chair)] = [generation, None]
    return generation, fresh


def _vendor_evidence(starts, vendors, key, at, meta):
    """What one row proves about the vendor of generation `key`, (arc, chair, generation)."""
    event, stamp = meta.get("event"), meta.get("vendor")
    if event == "occupant_candidate" and meta.get("rollout"):          # only Codex records one; without it, nothing is shown
        vendors[key] = "codex"
    elif event == "spawn" and stamp in agenthours.VENDORS:
        vendors.setdefault(key, stamp)
    elif event == "occupant_activated":
        if stamp in agenthours.VENDORS:
            vendors[key] = stamp
        elif at < SWAP_SINCE and key not in vendors and (inherited := vendors.get((*key[:2], _predecessor(starts, *key, meta)))):
            vendors[key] = inherited


def _fold_life(state, rowid, arc, at, meta):
    """One lifecycle row into the span state: a spawn closes its predecessor, a row naming a generation opens it, a stop closes it. A
    candidate row holds no seat and only proves a vendor."""
    starts, vendors, closed, _spans, _loose = state
    chair, event = meta.get("chair"), meta.get("event")
    if not chair:
        return
    generation, fresh = _segment(state, rowid, arc, at, meta)
    key = (arc, chair, generation)
    if generation is not None:
        _vendor_evidence(starts, vendors, key, at, meta)
    if event == "occupant_candidate":
        return
    if fresh:
        predecessor = _predecessor(starts, arc, chair, generation, meta)
        if predecessor is not None:
            _close_span(state, (arc, chair, predecessor), at)
    elif event == "spawn":
        closed.discard(key)                                # a resume keeps its generation, and may have vacated it first
    if generation is not None and key not in closed and event != "occupant_candidate_failed":   # it never held the seat
        starts.setdefault(key, at)
    if event == "occupant_activated" and meta.get("predecessor") is not None:
        _close_span(state, (arc, chair, meta["predecessor"]), at)
    elif event in ("handoff_lease_granted", *agenthours.END):
        _close_span(state, key, at)


def _day_seconds(lo, hi, into, key=None):
    """Add the seconds of [lo, hi) to `into` by ET day (and `key` when given), splitting at each ET midnight."""
    while lo < hi:
        d = datetime.datetime.fromtimestamp(lo, config.ET)
        nxt = (d.replace(hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)).timestamp()
        cut = min(hi, nxt)
        slot = d.strftime("%Y-%m-%d") if key is None else (d.strftime("%Y-%m-%d"), key)
        into[slot] = into.get(slot, 0) + (cut - lo)
        lo = cut


def _merge(spans_of_chair):
    out = []
    for s in sorted(spans_of_chair, key=lambda s: s["start"]):
        if out and s["start"] <= out[-1][1]:
            out[-1][1] = max(out[-1][1], s["end"])
        else:
            out.append([s["start"], s["end"]])
    return out


def _index(spans_of_chair):
    """-> (spans sorted by start, their starts, the running maximum of their ends): what `_owner` searches."""
    lst = sorted(spans_of_chair, key=lambda s: s["start"])
    ends, top = [], 0
    for s in lst:
        top = max(top, s["end"])
        ends.append(top)
    return lst, [s["start"] for s in lst], ends


def _owner(index, t):
    """The span a point belongs to: of the spans containing t, the newest generation; None when no span holds it. Walks back from the
    last span that started by t, and stops once no earlier span can reach t."""
    lst, starts, ends = index
    i, best = bisect.bisect_right(starts, t) - 1, None
    while i >= 0 and ends[i] >= t:
        s = lst[i]
        if t <= s["end"] and (best is None or s["generation"] > best["generation"]):
            best = s
        i -= 1
    return best


def points_by_chair(signals, letters, spans, drop=()):
    """-> ({(arc, chair): sorted [(sec, name)]}, per-name counts {name: {rows, used, no_span, first}}). A row whose chair has no span in its
    arc, or that falls outside every span, is counted `no_span` and never used."""
    grouped = {}
    for s in spans:
        grouped.setdefault((s["arc"], s["chair"]), []).append(s)
    by_chair = {key: _index(lst) for key, lst in grouped.items()}
    pts, cov = {}, {}

    def take(sec, arc, chair, name, status=None):
        c = cov.setdefault(name, {"rows": 0, "used": 0, "no_span": 0, "first": None})
        c["rows"] += 1
        if sec is None or (name == "turn" and status == "inProgress") or name in drop:
            return
        spans_of = by_chair.get((arc, chair))
        if not spans_of or _owner(spans_of, sec) is None:
            c["no_span"] += 1
            return
        c["used"] += 1
        c["first"] = sec if c["first"] is None else min(c["first"], sec)
        pts.setdefault((arc, chair), []).append((sec, name))

    for sec, arc, name, chair, status, _ms in signals:
        take(sec, arc, chair, name, status)
    for sec, arc, frm in letters:
        take(sec, arc, frm, "letter")
    for lst in pts.values():
        lst.sort()
    return pts, cov


def run(spans, pts, wakes, T, extra=None):
    """One pass at window T seconds. -> {"vendor": {v: active s}, "day": {(day, v): s}, "chair": {(arc, chair): {...}}, "intervals": [...],
    "wake_only": {(arc, chair): [runs, s]}}. `extra`: {(arc, chair): [(lo, hi)]} intervals added whole (the Codex full-duration sensitivity)."""
    grouped = {}
    for s in spans:
        grouped.setdefault((s["arc"], s["chair"]), []).append(s)
    out = {"vendor": {}, "day": {}, "chair": {}, "intervals": [], "wake_only": {}}
    for key, members in grouped.items():
        index = _index(members)
        runs, silent = _bursts(index, pts.get(key, ()), T)
        merged = _merged_intervals(index, runs, T, (extra or {}).get(key, ()))
        active = 0
        for lo, hi, vendor, _first, _last in merged:
            active += hi - lo
            out["vendor"][vendor] = out["vendor"].get(vendor, 0) + (hi - lo)
            _day_seconds(lo, hi, out["day"], vendor)
            out["intervals"].append((lo, hi, vendor, key))
        out["chair"][key] = {"active": active, "spans_without_signal": silent, "spans": len(index[0]), "vendor": index[0][-1]["vendor"]}
        wake_runs = _wake_only(merged, sorted(wakes.get(key, ())))
        if wake_runs[0]:
            out["wake_only"][key] = list(wake_runs)
    return out


def _bursts(index, points, T):
    """-> ([(span, first point, last point)] for each burst of one chair's points no more than T apart inside a span, and how many of its
    spans hold no point at all)."""
    lst = index[0]
    per_span = {id(s): [] for s in lst}
    for sec, _name in points:
        per_span[id(_owner(index, sec))].append(sec)
    runs = []
    for s in lst:
        burst = None                                # [first point, last point]
        for t in per_span[id(s)] + [None]:
            if burst is not None and (t is None or t - burst[1] > T):
                runs.append((s, burst[0], burst[1]))
                burst = None
            if t is not None:
                burst = [t, t] if burst is None else [burst[0], t]
    return runs, sum(1 for s in lst if not per_span[id(s)])


def _merged_intervals(index, runs, T, extra):
    """-> [[lo, hi, vendor, first point, last point]], disjoint and sorted: each burst's window clipped to its span, plus the `extra`
    (lo, hi) intervals whole (clipped to the span holding their end), overlaps joined. A joined interval keeps the earliest first point
    and the latest last point of the bursts in it (None when only extra intervals are in it)."""
    ivs = [(max(s["start"], first - T), last, s["vendor"], first, last) for s, first, last in runs]
    for lo, hi in extra:
        owner = _owner(index, hi)
        if owner is not None:
            ivs.append((max(lo, owner["start"]), hi, owner["vendor"], None, None))
    by_vendor = {}                                  # intervals of two vendors are never joined: a vendor swap keeps each side's own
    for iv in ivs:
        by_vendor.setdefault(iv[2], []).append(iv)
    merged = []
    for group in by_vendor.values():
        begin = len(merged)
        for lo, hi, vendor, first, last in sorted(group, key=lambda iv: iv[:2]):
            if len(merged) > begin and lo <= merged[-1][1]:
                top = merged[-1]
                top[1] = max(top[1], hi)
                top[3] = top[3] if first is None else (first if top[3] is None else min(top[3], first))
                top[4] = max(top[4] or 0, last or 0) or None
            else:
                merged.append([lo, hi, vendor, first, last])
    return sorted(merged, key=lambda m: m[:2])


def _wake_only(merged, wk):
    """-> (runs, seconds) of the intervals that begin within WAKE_W after a room-only wake and that no other wake joins. `wk` is the
    chair's sorted [(sec, room_only)]."""
    wsecs = [w[0] for w in wk]
    runs = seconds = 0
    for lo, hi, _vendor, first, last in merged:
        if first is None or not wsecs:
            continue
        begin = bisect.bisect_left(wsecs, first - WAKE_W)
        near = wk[begin:bisect.bisect_right(wsecs, first)]
        others = [w for w in wk[begin:bisect.bisect_right(wsecs, last)] if not w[1]]
        if any(w[1] for w in near) and not others:
            runs += 1
            seconds += hi - lo
    return runs, seconds


def classify_wakes(rows):
    """-> ({(arc, chair): sorted [(sec, room_only)]}, {"room_only": n, "other": n}): a wake is room-only when every letter it was typed
    for was sent by the room itself."""
    senders = {}
    for rowid, sec, arc, chair, sender in rows:
        e = senders.setdefault(rowid, [sec, arc, chair, set()])
        e[3].add(sender)
    out, counts = {}, {"room_only": 0, "other": 0}
    for sec, arc, chair, who in senders.values():
        room_only = who == {"room"}
        counts["room_only" if room_only else "other"] += 1
        out.setdefault((arc, chair), []).append((sec, room_only))
    return out, counts


def _hours(s):
    return round(s / 3600, 4)


def measure(path, *, t_seconds=T_DEFAULT, budget_s=BUDGET_S, quiet=None, clock=time.monotonic, now=None):
    """The whole measurement. `quiet`: (lo, hi) epoch seconds, a window whose active time is shown per T. Raises Busy when one is running."""
    if not _lock.acquire(blocking=False):
        raise Busy("a seated-hours measurement is already running")
    try:
        started = clock()
        deadline = started + budget_s
        raw = scan(path, budget_s, clock)
        out = {"complete": False, "error": raw["error"], "budget_s": budget_s, "t_seconds": t_seconds, "log_head": raw["head"]}
        if not raw["complete"]:
            return out
        end_sec = int(now if now is not None else time.time())
        spans = seat_spans(raw["life"], end_sec)
        pts, cov = points_by_chair(raw["signals"], raw["letters"], spans)
        wakes, wake_counts = classify_wakes(raw["wakes"])
        base = run(spans, pts, wakes, t_seconds)
        out.update({"complete": True, **_report(spans, base, cov, wake_counts)})
        sens, partial = _sensitivity_by_t(spans, pts, wakes, base, t_seconds, quiet, clock, deadline)
        out["sensitivity_by_T"] = sens
        if not partial and clock() <= deadline:
            out["codex_full_turn_duration"] = _codex_full_duration(raw["signals"], spans, pts, wakes, t_seconds, out["active"]["hours"])
        if not partial and clock() <= deadline:
            out["claude_turn_sensitivity"] = _claude_turn_effect(raw, spans, wakes, base, t_seconds)
        out["partial_after_deadline"] = partial or clock() > deadline
        out["elapsed_s"] = round(clock() - started, 2)
        return out
    finally:
        _lock.release()


def _seated_totals(spans):
    """-> (seated seconds per chair as a union of its spans, the same by (ET day, vendor), the sum over generations per vendor, the union
    per vendor)."""
    by_chair, by_chair_vendor = {}, {}
    for s in spans:
        by_chair.setdefault((s["arc"], s["chair"]), []).append(s)
        by_chair_vendor.setdefault((s["arc"], s["chair"], s["vendor"]), []).append(s)
    union, by_day, gen_sum, union_vendor = {}, {}, {}, {}
    for key, lst in by_chair.items():
        union[key] = sum(hi - lo for lo, hi in _merge(lst))
    for (arc, chair, vendor), lst in by_chair_vendor.items():        # a vendor swap's two sides are each counted under their own vendor
        for lo, hi in _merge(lst):
            union_vendor[vendor] = union_vendor.get(vendor, 0) + hi - lo
            _day_seconds(lo, hi, by_day, vendor)
        for s in lst:
            gen_sum[vendor] = gen_sum.get(vendor, 0) + s["end"] - s["start"]
    return union, by_day, gen_sum, union_vendor


def _stored_tenure():
    """The tracker's own seated-time total per vendor from the arc record, to compare with, never to match."""
    stored = {v: 0.0 for v in agenthours.VENDORS}
    for entry in arcid.load().values():
        for v in agenthours.VENDORS:
            stored[v] += float((entry.get("agent_hours") or {}).get(v, 0) or 0)
    return {v: round(stored[v], 4) for v in agenthours.VENDORS}


def _report(spans, base, cov, wake_counts):
    """The answer's body at the chosen T: seated, active and idle, the day table, signal coverage, wakes and each chair."""
    union, seated_day, gen_sum, union_vendor = _seated_totals(spans)
    days = sorted({d for d, _v in list(base["day"]) + list(seated_day)})
    return {
        "basis": "SEATED MINUS IDLE, measured read-only: active = the T seconds before each chair-originated signal, inside seated spans, "
                 "overlaps counted once. Room-initiated pokes are not signals. Nothing is credited or stored.",
        "seated": {"generations": len({(s["arc"], s["chair"], s["generation"]) for s in spans}),
                   "generations_without_vendor": len({(s["arc"], s["chair"], s["generation"]) for s in spans if s["vendor"] == "unknown"}),
                   "open": sum(1 for s in spans if s["open"]),
                   "hours_by_generation_sum": {v: _hours(gen_sum.get(v, 0)) for v in KINDS},
                   "hours_union_per_chair": {v: _hours(union_vendor.get(v, 0)) for v in KINDS},
                   "stored_agent_hours": _stored_tenure(),
                   "note": "stored_agent_hours is the tracker's own tenure total from the arc record, shown to compare, not asserted equal"},
        "active": {"hours": {v: _hours(base["vendor"].get(v, 0)) for v in KINDS},
                   "total_hours": _hours(sum(base["vendor"].values())),
                   "idle_hours": _hours(sum(union_vendor.values()) - sum(base["vendor"].values()))},
        "days": {d: {v: {"seated": _hours(seated_day.get((d, v), 0)), "active": _hours(base["day"].get((d, v), 0))}
                     for v in KINDS} for d in days},
        "signals": {n: {**c, "first": datetime.datetime.fromtimestamp(c["first"], config.ET).strftime("%Y-%m-%d %H:%M") if c["first"] else None}
                    for n, c in sorted(cov.items())},
        "wakes": {**wake_counts, "note": "room_only: every letter the wake was typed for was sent by the room itself"},
        "chairs": {f"{a}/{c}": {"vendor": v["vendor"], "seated_h": _hours(union.get((a, c), 0)), "active_h": _hours(v["active"]),
                                "spans": v["spans"], "spans_without_signal": v["spans_without_signal"],
                                "wake_only_runs": base["wake_only"].get((a, c), [0, 0])[0],
                                "wake_only_h": _hours(base["wake_only"].get((a, c), [0, 0])[1])}
                   for (a, c), v in sorted(base["chair"].items())},
        "wake_only": {"runs": sum(v[0] for v in base["wake_only"].values()),
                      "hours": _hours(sum(v[1] for v in base["wake_only"].values())),
                      "note": f"runs that begin within {WAKE_W // 60} min after a room-only wake and are joined by no other wake; "
                              "a diagnostic for the over-credit, not removed from active"}}


def _sensitivity_by_t(spans, pts, wakes, base, t_seconds, quiet, clock, deadline):
    """-> ({"T=<min>min": total, wake-only and (with `quiet`) that window's hours}, whether the deadline stopped it early)."""
    sens = {}
    for T in T_SENSITIVITY:
        if clock() > deadline:
            return sens, True
        r = base if T == t_seconds else run(spans, pts, wakes, T)
        row = {"total_hours": _hours(sum(r["vendor"].values())), "wake_only_hours": _hours(sum(v[1] for v in r["wake_only"].values()))}
        if quiet:
            row["quiet_window_hours"] = {v: _hours(sum(min(hi, quiet[1]) - max(lo, quiet[0]) for lo, hi, vv, _k in r["intervals"]
                                                      if vv == v and hi > quiet[0] and lo < quiet[1])) for v in KINDS}
        sens[f"T={T // 60}min"] = row
    return sens, False


def _codex_full_duration(signals, spans, pts, wakes, t_seconds, baseline):
    """SENSITIVITY: each finished Codex turn counted over its whole duration as well as a point."""
    full = {}
    for sec, arc, name, chair, status, ms in signals:
        dur = agenthours._ms(ms)
        if name == "turn" and status != "inProgress" and dur and sec is not None:
            full.setdefault((arc, chair), []).append((sec - dur / 1000, sec))
    wide = run(spans, pts, wakes, t_seconds, extra=full)
    return {"hours": {v: _hours(wide["vendor"].get(v, 0)) for v in KINDS}, "baseline_hours": baseline,
            "note": "SENSITIVITY ONLY: each finished Codex turn counted over its whole duration as well as a point; the owner rejected time-inside-turns "
                    "as the normal measure"}


def _claude_turn_effect(raw, spans, wakes, base, t_seconds):
    """SENSITIVITY TO EXTRA TELEMETRY: Claude active hours per day with and without the claude_turn rows, from 12-11."""
    fewer, _cov = points_by_chair(raw["signals"], raw["letters"], spans, drop=("claude_turn",))
    without = run(spans, fewer, wakes, t_seconds)
    days = sorted({d for (d, v), s in base["day"].items() if v == "claude"})
    return {"note": "SENSITIVITY TO EXTRA TELEMETRY: claude_turn rows exist from 12-11 only; this is not a proven undercount for earlier days",
            "claude_hours_by_day": {d: {"with_claude_turn": _hours(base["day"].get((d, "claude"), 0)),
                                        "without": _hours(without["day"].get((d, "claude"), 0))}
                                    for d in days if d >= "2026-12-11"}}
