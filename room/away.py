"""The since-away list (P13-5, cxs2's feature; oc room:119527 on cxs2 room:119300 and 119515): what changed on one arc
since the owner last checked on this device, in four kinds and no others.

    desk      a Desk ask still open, filed after the marker          (store.desk: desk.build_desk's rows)
    tests     a red test-board row whose run finished after it       (store.tests_by_arc: state files, not log rows)
    board     a build-board move                                     (the log: meta.event "board", board.py)
    failures  a chair failure: an occupancy event marked `error`, or a not_going alarm's say (its ask to the owner is
              already a Desk row)

The marker is the browser's, one per arc and device: the {rowid, at} watermark an earlier answer handed back. The
rowid is the log's durable insert order, so a relay import with an old ts still counts as new and a restart changes
nothing. `at` is for the test rows alone, which carry a ran_at and no rowid; a row reaches the store up to one test
board poll after its ran_at, so the lower bound reaches back one poll and such a row may show twice, never not at all.
The watermark is read FIRST and every source is cut at it, so an event that lands mid-read is in the next answer.
"""
import time

from . import config
from .clock import epoch
from .store import utc_now

KINDS = ("desk", "tests", "board", "failures")
LINES = 20                                  # per kind; the count is always exact
BOARD = "json_extract(meta_json, '$.event') = 'board'"
FAILURES = ("json_extract(meta_json, '$.error') = 1"
            " OR (json_extract(meta_json, '$.event') = 'not_going' AND kind != 'ask')")


class Bad(ValueError):
    """A request the route refuses. The message names the field."""


def summary(store, log, arc, since=None, at=None):
    """-> {arc, watermark: {rowid, at}, since, kinds, timing}. With no marker (a first look on this device) `since` and `kinds`
    are None and there is no `timing`: there is nothing to compare against yet, and the watermark starts the count.
    P54-13b: `timing` is where this answer's own time went, whole milliseconds, for reading a slow answer: head_ms (the head and
    watermark interval: log.head() and utc_now(), so any writer-lock wait is in it but not proven to be all of it), desk_ms, tests_ms, board and failures as {wait_ms, query_ms}
    (the cold-read lock's wait and the two statements), total_ms. The parts need not add up to total_ms; the remainder is
    unattributed (Python work, the GIL, the marker check). The page reads only `kinds`, `watermark` and `since`."""
    if not arc:
        raise Bad("arc is required")
    mark = _marker(since, at)
    began = time.perf_counter()
    watermark = {"rowid": log.head(), "at": utc_now()}
    out = {"arc": arc, "watermark": watermark, "since": None, "kinds": None}
    if mark is None:
        return out
    lo, t = mark
    hi = watermark["rowid"]
    timing = out["timing"] = {"head_ms": _ms(began), "board": {}, "failures": {}}
    out["since"] = {"rowid": lo, "at": at}
    stamp = time.perf_counter()
    desk = _desk(store, arc, lo, hi)
    timing["desk_ms"], stamp = _ms(stamp), time.perf_counter()
    tests = _tests(store, arc, t, epoch(watermark["at"]))
    timing["tests_ms"] = _ms(stamp)
    out["kinds"] = {"desk": desk, "tests": tests, "board": _logged(log, BOARD, arc, lo, hi, "board", timing["board"]),
                    "failures": _logged(log, FAILURES, arc, lo, hi, "roster", timing["failures"])}
    timing["total_ms"] = _ms(began)
    return out


def _ms(since):
    return round((time.perf_counter() - since) * 1000)


def _marker(since, at):
    """-> (rowid, at's epoch seconds), or None when neither is given."""
    if since is None and at is None:
        return None
    if since is None or at is None:
        raise Bad("since and at go together: both from an earlier watermark, or neither")
    try:
        rowid = int(since)
    except ValueError:
        raise Bad(f"since must be a log rowid, got {since!r}") from None
    t = epoch(at)
    if rowid < 0 or t is None:
        raise Bad(f"since must be a rowid of 0 or more and at an ISO UTC time, got {since!r} and {at!r}")
    return rowid, t


def _line(id_, ts, text, go):
    return {"id": id_, "ts": ts, "text": (text or "")[:200], "go": go}


def _rowid(event_id):
    kind, _, n = str(event_id or "").partition(":")
    return int(n) if kind == "room" and n.isdigit() else -1


def _desk(store, arc, lo, hi):
    with store.lock:
        rows = [r for r in store.desk if r.get("arc") == arc and lo < _rowid(r.get("ask")) <= hi]
    rows.sort(key=lambda r: _rowid(r["ask"]), reverse=True)
    lines = []
    for r in rows[:LINES]:
        first = next((it.get("text") for it in r.get("items") or [] if it.get("state") == "open"), "")
        more = f" (+{r['open'] - 1} more)" if r.get("open", 0) > 1 else ""
        lines.append(_line(r["ask"], r.get("written_at"), f"{r.get('from')}: {first}{more}", "desk"))
    return {"count": len(rows), "lines": lines}


def _tests(store, arc, t, now):
    with store.lock:
        rows = store.tests_by_arc.get(arc)
        rows = list(store.tests if rows is None and arc == config.ROOM_ARC else rows or [])
    lo = t - config.INTERVALS["tests"]
    # P54-8: a row the Tests card shows dismissed (testboard.rows sets `dismissed` only while the dismissal's sig is the row's own,
    # so a later run's red is never hidden) is not news for the away summary either.
    red = sorted(((e, r) for r in rows if r.get("ok") is False and not r.get("dismissed")
                  for e in [epoch(r.get("ran_at"))] if e is not None and lo <= e <= now),
                 key=lambda p: p[0], reverse=True)
    lines = [_line(f"test:{r.get('suite')}", r.get("ran_at"),
                   f"{r.get('label') or r.get('suite')}: {r.get('passed')} of {r.get('total')} passed", "tests")
             for _, r in red[:LINES]]
    return {"count": len(red), "lines": lines}


def _logged(log, where, arc, lo, hi, go, timing):
    count, events = log.span(where, arc, lo, hi, LINES, timing)
    return {"count": count, "lines": [_line(ev["id"], ev["ts"], ev.get("subject") or ev.get("body"), go)
                                      for ev in events]}
