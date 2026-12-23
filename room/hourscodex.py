"""P54-3e S2c: where could the card's Codex hours be lost? A read-only census of the room log's Codex `turn` rows, in the tracker's own terms
(agenthours._turn_credits and hour_events), so every row lands in exactly one bucket and the buckets sum to the log.

A finished turn is ELIGIBLE for the card only when its row carries a chair, an arc and a valid duration_ms, and is a system row. The
census splits every other finished row by the reason it would not be, counts turns that started and show no finish row at the sampled
log head (one may still be running; only the started row's timestamp is known), and sums the eligible rows by ET day and chair, to be
compared with the card's own stored Codex figure. It reads the log only: no transcript, rollout or file, and it writes nothing.

What the figures are not. "Credited" means eligible in the tracker's terms; the tracker also keeps a persisted per-arc work cursor, so
an eligible row is not demonstrated card credit. The card's stored figure and the log's rows are two independent samples, with no
guaranteed bound on how far one lags the other, so their difference is not by itself a counting error. The day table counts a turn on
the ET day its finish row was written.

Not covered, by design: headless reviewer runs write receipts, not turn rows, and are not read here; and whether turn time is the right
measure of a seat's hours is a definition question for the owner, not a count this census can settle."""
import datetime

from . import agenthours, config

STARTED = "inProgress"


def _day(ts):
    at = agenthours._seconds(ts)
    return datetime.datetime.fromtimestamp(at, config.ET).strftime("%Y-%m-%d") if at is not None else "unknown"


def _classify(rows, arc):
    """The classification half: every `turn` row into exactly one bucket. -> (n, dropped, statuses, days, chairs, started, closed);
    chairs is {chair: [credited, ms, no_duration, unfinished]} with unfinished still 0."""
    n = {"turn_rows": 0, "other_arc": 0, "started": 0, "finished": 0, "credited": 0, "no_duration": 0}
    dropped, statuses, days, chairs = {}, {}, {}, {}
    started, closed = set(), set()
    for _rowid, ts, row_arc, kind, meta in rows:
        n["turn_rows"] += 1
        if row_arc not in (arc, None):
            n["other_arc"] += 1
            continue
        chair, turn, status = meta.get("chair"), meta.get("turn"), meta.get("status")
        if status == STARTED:
            n["started"] += 1
            started.add((chair, turn))
            continue
        n["finished"] += 1
        closed.add((chair, turn))
        statuses[str(status)] = statuses.get(str(status), 0) + 1
        ms = agenthours._ms(meta.get("duration_ms"))
        reason = _drop_reason(chair, row_arc, kind)
        if reason:
            _drop(dropped, reason, ms)
        elif ms is None:
            n["no_duration"] += 1
            chairs.setdefault(chair, [0, 0, 0, 0])[2] += 1
        else:
            n["credited"] += 1
            _credit(days, chairs, ts, chair, ms)
    return n, dropped, statuses, days, chairs, started, closed


def _drop_reason(chair, row_arc, kind):
    """Why a finished row is not eligible in the tracker's terms (hour_events and _turn_credits), or None when it is."""
    return "no_chair" if not chair else "no_arc" if row_arc is None else "not_system" if kind != "system" else None


def _drop(dropped, reason, ms):
    d = dropped.setdefault(reason, {"rows": 0, "with_duration": 0, "hours": 0.0})
    d["rows"] += 1
    if ms is not None:
        d["with_duration"] += 1
        d["hours"] += ms / 3_600_000


def _credit(days, chairs, ts, chair, ms):
    """One eligible row into its ET finish day and its chair: [rows, ms]."""
    day, c = days.setdefault(_day(ts), [0, 0]), chairs.setdefault(chair, [0, 0, 0, 0])
    day[0], day[1], c[0], c[1] = day[0] + 1, day[1] + ms, c[0] + 1, c[1] + ms


def census(rows, arc, card_hours=None, detail=False):
    """rows: Log.turn_events(upto), (rowid, ts, arc, kind, meta) for every `turn` event. arc: this room's arc. rows of another arc are
    counted and skipped; a row with no arc could belong to any, so it is kept and bucketed as dropped. card_hours: the card's stored Codex
    work hours for the arc, or None. -> the result dict."""
    n, dropped, statuses, days, chairs, started, closed = _classify(rows, arc)
    unfinished = {}
    for chair, turn in started - closed:
        unfinished[chair] = unfinished.get(chair, 0) + 1
        chairs.setdefault(chair, [0, 0, 0, 0])[3] += 1
    hours = sum(v[1] for v in days.values()) / 3_600_000
    out = {
        "op": "codex", "arc": arc, "detail": bool(detail),
        "basis": "Counts of the log's Codex turn rows in the tracker's own terms. credited means eligible in the tracker's terms (a "
                 "persisted per-arc work cursor also applies), not demonstrated card credit. Rows dropped and finished rows with no "
                 "valid duration are not eligible; a started turn with no finish row at the sampled head may still be running. The "
                 "card figure and the log rows are independent samples with no guaranteed lag bound. The day table counts a turn on "
                 "the ET day its finish row was written. Reviewer receipts are not read here, and turn time versus seat time is a "
                 "definition, not a count.",
        "rows": n,
        "credited_hours": round(hours, 4),
        "card": {"codex_work_hours": None if card_hours is None else round(card_hours, 4),
                 "difference": None if card_hours is None else round(card_hours - hours, 4)},
        "finished_by_status": dict(sorted(statuses.items())),
        "dropped": {k: {**v, "hours": round(v["hours"], 4)} for k, v in sorted(dropped.items())},
        "started_never_finished": {"turns": sum(unfinished.values()), "by_chair": dict(sorted(unfinished.items(), key=lambda kv: str(kv[0])))},
        "chairs": {str(c): {"credited": v[0], "hours": round(v[1] / 3_600_000, 4), "no_duration": v[2], "unfinished": v[3]}
                   for c, v in sorted(chairs.items(), key=lambda kv: str(kv[0]))},
    }
    if detail:
        out["days"] = {d: {"credited": v[0], "hours": round(v[1] / 3_600_000, 4)} for d, v in sorted(days.items())}
    return out
