"""P54-3d slice 1: the Claude hours AUDIT. It credits nothing and writes nothing to the log or the arc record. Its one write is the
derived scan cache under state\\ (room/hourscache.py, P54-3e): turn fields only, rebuildable, never read as truth about the room.

What a chair's transcripts still hold, counted from their `turn_duration` lines, against what the room has already credited
forward (the `claude_turn` rows of P54-3c). The daemon runs it, never a chair. A line is only parsed when it carries the
`turn_duration` marker, and only type, subtype, isSidechain, uuid, sessionId, timestamp and durationMs are kept: no message
content is parsed, stored or returned.

Everything it reports is OBSERVED TRANSCRIPT TURN TIME: the duration of each turn_duration line the transcripts still hold,
counted on the ET day the turn ENDED (a turn that spans midnight sits wholly on its end day). It is candidate time, not an
exact chair-day total: turns with no uuid (fallback_keyed) may overlap forward credit or repeat across files, so it can
include duplicates. A missing file, a deleted day or a chair with no mapped session is a gap, listed as one, never read as
zero work and never as exact. A session whose file is not at its chair's seated folder is sought, by exact file name, in the
immediate folders under the projects root (a listing; no file is opened to look); one found there is read and reported
`relocated`, and one not found is "absent at known paths; other locations unknown", dated by the room's first record naming it."""
import datetime
import hashlib
import json
import math
import os
import time

from . import agenthours, config, hourscache

SESSION_EVENTS = ("spawn", "occupant_candidate", "occupant_activated")
MARKER = b'"turn_duration"'
CUT_S = 300          # the default cut is now minus this: a turn that ended later belongs to the forward path alone
SAVE_S = 10          # a scan with a cache saves it at least this often, so a crash or restart loses seconds of reading, not minutes
FOLDER_ERRORS = 20   # listing errors shown; the count is always whole


def _day(seconds):
    return datetime.datetime.fromtimestamp(seconds, config.ET).strftime("%Y-%m-%d")


def _et(seconds):
    return datetime.datetime.fromtimestamp(seconds, config.ET).strftime("%m-%d %H:%M")


def _hours(ms):
    return round(ms / 3_600_000, 4)


def _error(e):
    return f"{type(e).__name__}: {e.strerror or e}"


def sessions(rows, arc, vendor_of):
    """-> ({session_id: (chair, generation)} for Claude sessions, {"non_claude": n, "conflicts": n}, {claude_turn uuids},
    {"first": {session_id: the earliest row time naming it, or None}, "forward_rows": [(chair, turn time, duration_ms)]}).
    A session id the room's spawn, candidate and activation rows name for this arc. The vendor is the generation's own spawn
    stamp, else the chair's registry vendor (the Tracker's rule). The first row to name a session wins; a later row naming it
    for another chair or generation is counted as a conflict, never remapped."""
    stamped, named, forward, first, fwd = {}, [], set(), {}, []
    for _rowid, ts, row_arc, meta in rows:
        if row_arc != arc:
            continue
        chair, generation, event = meta.get("chair"), meta.get("generation"), meta.get("event")
        if event == "claude_turn":
            fwd.append((chair, meta.get("turn_ts") or ts, meta.get("duration_ms")))
            if isinstance(meta.get("turn_uuid"), str):
                forward.add(meta["turn_uuid"])
        if event == "spawn" and meta.get("vendor") and isinstance(generation, int):
            stamped.setdefault((chair, generation), meta["vendor"])
        if event in SESSION_EVENTS and isinstance(meta.get("session_id"), str) and meta["session_id"] \
                and isinstance(generation, int):
            named.append((meta["session_id"], chair, generation))
            at = agenthours._seconds(ts)
            if at is not None:
                first[meta["session_id"]] = min(at, first.get(meta["session_id"], at))
    found, counts, skipped = {}, {"non_claude": 0, "conflicts": 0}, set()
    for sid, chair, generation in named:
        if sid in found:
            counts["conflicts"] += found[sid] != (chair, generation)
        elif sid not in skipped:
            if (stamped.get((chair, generation)) or vendor_of(chair)) == "claude":
                found[sid] = (chair, generation)
            else:
                skipped.add(sid)
                counts["non_claude"] += 1
    return found, counts, forward, {"first": {sid: first.get(sid) for sid in found}, "forward_rows": fwd}


def _lines(path):
    """The turn_duration lines of one transcript: (n_bad, [{field: value}], size, mtime_ns, whole). Only marked lines are parsed.
    `size` is the bytes the read consumed and `mtime_ns` the file's before it; `whole` is true when the file was the same size and
    mtime after the read, so a cache may keep it (a file that grew or was rewritten mid-read is used once and read again)."""
    bad, out, consumed = 0, [], 0
    with open(path, "rb") as f:
        before = os.fstat(f.fileno())
        for raw in f:
            consumed += len(raw)
            if MARKER not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                bad += 1
                continue
            if isinstance(d, dict) and d.get("type") == "system" and d.get("subtype") == "turn_duration":
                out.append({k: d.get(k) for k in hourscache.TURN_KEYS})
        after = os.fstat(f.fileno())
    return bad, out, consumed, before.st_mtime_ns, after.st_size == consumed and after.st_mtime_ns == before.st_mtime_ns


def _read(path, cache):
    """-> (bad, turns, bytes_read, hit). A cached read is used when the file's size and mtime are exactly the cached ones."""
    if cache is not None:
        st = os.stat(path)                      # FileNotFoundError and the other OSErrors are the caller's, as for a direct read
        hit = cache.get(path, st.st_size, st.st_mtime_ns)
        if hit is not None:
            return hit[0], hit[1], 0, True
    bad, turns, size, mtime_ns, whole = _lines(path)
    if cache is not None and whole:
        cache.put(path, size, mtime_ns, bad, turns)
    return bad, turns, size, False


def _classify(d, cut, forward):
    """One turn_duration line -> (bucket, ms, at, uuid). bucket is the counter a line that credits nothing belongs to (sidechain,
    bad_duration, bad_timestamp, after_cut, forward_skipped), or "candidate" for a line that may be eligible."""
    ms, at = agenthours._ms(d["durationMs"]), agenthours._seconds(d["timestamp"])
    uuid = d["uuid"] if isinstance(d["uuid"], str) and d["uuid"] else None
    if d["isSidechain"]:
        bucket = "sidechain"
    elif ms is None:
        bucket = "bad_duration"
    elif at is None:
        bucket = "bad_timestamp"
    elif at > cut:
        bucket = "after_cut"
    elif uuid in forward:
        bucket = "forward_skipped"
    else:
        bucket = "candidate"
    return bucket, ms, at, uuid


class _Tally:
    """The aggregator: what the classified lines add up to (counters, the eligible tuples, the forward uuids skipped, and the
    (chair, session, ET day) coverage cells)."""

    def __init__(self, cut, forward):
        self.cut, self.forward = cut, forward
        self.n = {"eligible": 0, "forward_skipped": 0, "repeats_dropped": 0, "same_uuid_two_sessions": 0, "fallback_keyed": 0,
                  "sidechain": 0, "bad_duration": 0, "bad_timestamp": 0, "after_cut": 0, "bad_lines": 0}
        self.seen, self.tuples, self.skipped, self.cover = {}, [], [], {}

    def add(self, d, sid, chair, generation, path):
        bucket, ms, at, uuid = _classify(d, self.cut, self.forward)
        n = self.n
        if bucket != "candidate":
            n[bucket] += 1
            if bucket == "forward_skipped":
                self.skipped.append(uuid)
            return
        key = uuid or (sid, d["timestamp"], ms)
        if key in self.seen:
            n["repeats_dropped"] += 1
            n["same_uuid_two_sessions"] += self.seen[key] != sid
            return
        self.seen[key] = sid
        n["fallback_keyed"] += uuid is None
        n["eligible"] += 1
        self.tuples.append([uuid, d["sessionId"] or sid, d["timestamp"], ms, chair, generation, os.path.basename(path)])
        row = self.cover.setdefault((chair, sid, _day(at)), [0, 0, at, at])
        row[0] += 1
        row[1] += ms
        row[2], row[3] = min(row[2], at), max(row[3], at)


def _coverage(cover, detail):
    """-> (turns and ms per ET day, per chair, the coverage table rows, the merged cells) from the aggregator's cells."""
    days, per_chair, table = {}, {}, {}
    for (chair, sid, day), (turns, ms, first, last) in cover.items():
        d = days.setdefault(day, [0, 0])
        d[0], d[1] = d[0] + turns, d[1] + ms
        c = per_chair.setdefault(chair, [0, 0, day, day])
        c[0], c[1], c[2], c[3] = c[0] + turns, c[1] + ms, min(c[2], day), max(c[3], day)
        t = table.setdefault((chair, sid if detail else None, day), [0, 0, first, last, 0])
        t[0], t[1], t[2], t[3], t[4] = t[0] + turns, t[1] + ms, min(t[2], first), max(t[3], last), t[4] + 1
    rows = [[chair, sid, day, t[0], _hours(t[1]), _et(t[2]), _et(t[3])] if detail
            else [chair, day, t[4], t[0], _hours(t[1]), _et(t[2]), _et(t[3])]
            for (chair, sid, day), t in sorted(table.items(), key=lambda kv: (kv[0][0], kv[0][2], kv[0][1] or ""))]
    return days, per_chair, rows, table


def _forward_table(forward_rows):
    """The room's own `claude_turn` rows for this arc, per (chair, ET day of the turn's own time): rows emitted and their summed
    duration. Display only, never in the digest. -> (table rows, unusable count, hours)."""
    cells, unusable = {}, 0
    for chair, turn_ts, ms in forward_rows:
        at, ms = agenthours._seconds(turn_ts), agenthours._ms(ms)
        if at is None or ms is None:
            unusable += 1
            continue
        cell = cells.setdefault((str(chair), _day(at)), [0, 0])
        cell[0], cell[1] = cell[0] + 1, cell[1] + ms
    return [[c, day, v[0], _hours(v[1])] for (c, day), v in sorted(cells.items())], unusable, _hours(sum(v[1] for v in cells.values()))


def _listing(root, deadline, clock):
    """One metadata-only listing of the immediate folders under `root`: names only, no file is opened. -> {"paths": {session_id:
    [path]}, "folders": n listed, "errors": [{folder, error}], "complete": false when the deadline stopped it}. The deadline is
    checked between folders; a folder that will not list is named, never read as holding nothing."""
    paths, errors, listed = {}, [], 0
    try:
        with os.scandir(root) as it:
            folders = sorted(e.path for e in it if e.is_dir())
    except OSError as e:
        return {"paths": {}, "folders": 0, "errors": [{"folder": str(root), "error": _error(e)}], "complete": True}
    for folder in folders:
        if deadline is not None and clock() >= deadline:
            return {"paths": paths, "folders": listed, "errors": errors, "complete": False}
        try:
            with os.scandir(folder) as it:
                for e in it:
                    if e.name.endswith(".jsonl") and e.is_file():
                        paths.setdefault(e.name[:-6], []).append(e.path)
        except OSError as e:
            errors.append({"folder": folder, "error": _error(e)})
        listed += 1
    return {"paths": {sid: sorted(p) for sid, p in paths.items()}, "folders": listed, "errors": errors, "complete": True}


class _Reader:
    """The file-reading half of an audit: one transcript at a time into the tally, with the cache, the read counters, the sessions
    that read (`present`, per chair) and the files that would not (`errors`)."""

    def __init__(self, arc, cut_iso, tally, cache, clock):
        self.arc, self.cut_iso, self.tally, self.cache, self.clock = arc, cut_iso, tally, cache, clock
        self.reads, self.spent, self.saved_at = {"cache_hits": 0, "files_read": 0, "bytes_read": 0}, 0.0, clock() if cache is not None else 0
        self.present, self.errors = {}, []

    def found(self, chair):
        self.present[chair] = self.present.get(chair, 0) + 1

    def file(self, chair, generation, sid, path):
        """Read one file into the tally. -> "read", "missing" (not there) or "error" (there, will not read; named in `errors`)."""
        began = time.perf_counter()
        try:
            bad, lines, nbytes, hit = _read(path, self.cache)
            self.spent += time.perf_counter() - began
            self.reads["cache_hits" if hit else "files_read"] += 1
            self.reads["bytes_read"] += nbytes
            if self.cache is not None and not hit and self.clock() - self.saved_at >= SAVE_S:
                self.cache.hold_cut(self.arc, self.cut_iso)     # a scan this far is unfinished: its cut is the one to resume under
                self.cache.save()
                self.saved_at = self.clock()
        except FileNotFoundError:
            return "missing"
        except OSError as e:                # the file may be there and unreadable: not a gap in the corpus, an error in the scan
            self.errors.append({"chair": chair, "generation": generation, "path": path, "error": _error(e)})
            return "error"
        self.tally.n["bad_lines"] += bad
        for d in lines:
            self.tally.add(d, sid, chair, generation, path)
        return "read"


def _same_path(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _locate(reader, absent, root, deadline, clock):
    """The path-resolution phase: look for each session absent at its seated folder by exact name under `root`, and read what is found.
    absent: [(session_id, chair, generation, expected path)]. The listing and the relocated reads run inside the deadline.
    -> (listing, remaining, unresolved, relocated): the unresolved are the sessions still not found, `remaining` is how many the
    deadline or a partial listing left unsearched (0 when the search finished), `relocated` is one entry per file read elsewhere."""
    listing = _listing(root, deadline, clock)
    if not listing["complete"]:
        return listing, len(absent), absent, []
    unresolved, relocated = [], []
    for i, (sid, chair, generation, expected) in enumerate(absent):
        if deadline is not None and clock() >= deadline:
            return listing, len(absent) - i, unresolved + absent[i:], relocated
        got = False
        for path in listing["paths"].get(sid, ()):
            if not _same_path(path, expected) and reader.file(chair, generation, sid, path) == "read":
                got = True
                relocated.append({"chair": chair, "generation": generation, "session": sid,
                                  "folder": os.path.basename(os.path.dirname(path))})
        if got:
            reader.found(chair)
        else:
            unresolved.append((sid, chair, generation, expected))
    return listing, 0, unresolved, relocated


def _missing(absent, first):
    """-> ({chair: {generation: [session ids]}}, {chair: {ET day: count}}): the sessions no file was found for, each dated by the
    room's earliest record naming it (`first`: session id -> epoch seconds or None), "unknown" when none parses."""
    missing, days = {}, {}
    for sid, chair, generation, _expected in absent:
        missing.setdefault(chair, {}).setdefault(generation, []).append(sid)
        key, by_day = _day(first[sid]) if first.get(sid) is not None else "unknown", days.setdefault(chair, {})
        by_day[key] = by_day.get(key, 0) + 1
    return missing, days


def audit(rows, *, arc, cut, path_of, vendor_of, chairs=(), detail=False, deadline=None, clock=time.monotonic, cache=None, root=None):
    """rows: Log.hour_events(0, head). cut: epoch seconds, floored once here to a whole second: a turn after it belongs to the forward
    path alone, and the filter, the digest and the echo all use that one value. path_of(chair, session_id) -> the transcript path.
    chairs: this arc's Claude chairs, so one with no mapped session shows as a gap.
    deadline: a `clock()` value; once it passes, no further file or folder is opened and the result is incomplete.
    cache: a hourscache.Cache (P54-3e). A file it holds at the same size and mtime is not re-read, and what a call reads it saves
    (at the deadline, at the end and every SAVE_S), so repeated calls finish a scan no one budget could. With none, every file is read.
    root: the projects folder (P54-3e S2b). A session whose file is not at path_of is looked for by exact name in its immediate
    folders; one found is read and listed as relocated. With none, only path_of is tried.
    -> the result dict. `audit_id` digests the eligible tuples, the forward uuids skipped and the cut, not the display, and is
    given only to a COMPLETE scan: a deadline stop, a read error or a folder that would not list is `complete` false, carries no
    id, and a rerun is the retry. A cached scan and a cold one over the same files and cut give the same audit_id."""
    cut = math.floor(cut)
    found, counts, forward, extra = sessions(rows, arc, vendor_of)
    cut_iso = datetime.datetime.fromtimestamp(cut, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tally = _Tally(cut, forward)
    reader = _Reader(arc, cut_iso, tally, cache, clock)
    remaining, absent, relocated = 0, [], []
    order = sorted(found.items(), key=lambda kv: (kv[1], kv[0]))
    for index, (sid, (chair, generation)) in enumerate(order):
        if deadline is not None and clock() >= deadline:
            remaining = len(order) - index
            break
        path = path_of(chair, sid)
        status = reader.file(chair, generation, sid, path)
        if status == "read":
            reader.found(chair)
        elif status == "missing":
            absent.append((sid, chair, generation, path))
    listing = None
    if absent and root is not None and not remaining:
        listing, remaining, absent, relocated = _locate(reader, absent, root, deadline, clock)
    present, read_errors = reader.present, reader.errors
    missing, missing_days = _missing(absent, extra["first"])
    listing_errors = listing["errors"] if listing else []
    complete = not remaining and not read_errors and not listing_errors
    unsearched = bool(absent) and (listing is None or not listing["complete"] or bool(listing_errors) or remaining > 0)
    cache_error = None
    if cache is not None:
        cache.hold_cut(arc, None if complete else cut_iso)
        cache_error = cache.save()
    digest = hashlib.sha256(json.dumps({"eligible": sorted(tally.tuples, key=repr), "forward_skipped": sorted(tally.skipped), "cut": cut_iso},
                                       separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    days, per_chair, coverage, table = _coverage(tally.cover, detail)
    fwd_table, fwd_unusable, fwd_hours = _forward_table(extra["forward_rows"])
    by_folder = {}
    for r in relocated:
        by_folder[r["folder"]] = by_folder.get(r["folder"], 0) + 1
    return {
        "op": "audit", "arc": arc, "cut": cut_iso, "detail": bool(detail), "complete": complete, "audit_id": digest if complete else None,
        "basis": ("" if complete else "PARTIAL, no audit_id: the scan did not finish, so no figure here is a whole-corpus one. ")
                 + "OBSERVED TRANSCRIPT TURN TIME from the turn_duration lines the transcripts still hold, counted on the ET day "
                 "each turn ENDED (a turn spanning midnight sits wholly on its end day); it may include duplicates when "
                 "fallback_keyed is above 0 (uuid-less turns can overlap forward credit or repeat across files) and is not "
                 "an exact chair-day total; a gap is not zero work",
        "scan": {"sessions_total": len(order), "read": sum(present.values()), "remaining": remaining,
                 "read_error_count": len(read_errors), "read_errors": read_errors[:20],
                 **reader.reads, "read_seconds": round(reader.spent, 2), "cache": cache.state if cache is not None else "off", "cache_error": cache_error,
                 "listing": "off" if root is None else "not needed" if listing is None else "complete" if listing["complete"] else "partial",
                 "listing_folders": listing["folders"] if listing else 0, "listing_error_count": len(listing_errors),
                 "listing_errors": listing_errors[:FOLDER_ERRORS]},
        "sessions": {"mapped": len(found), **counts, "found": sum(present.values()), "relocated": len(relocated),
                     "missing": sum(len(s) for gens in missing.values() for s in gens.values())},
        "turns": {**tally.n, "hours": _hours(sum(v[1] for v in days.values()))},
        "earliest": _et(min((t[2] for t in table.values()), default=0)) if table else None,
        "latest": _et(max((t[3] for t in table.values()), default=0)) if table else None,
        "chairs": {c: {"sessions_found": present.get(c, 0), "turns": v[0], "hours": _hours(v[1]), "first": v[2], "last": v[3]}
                   for c, v in sorted(per_chair.items())},
        "days": {d: {"turns": v[0], "hours": _hours(v[1])} for d, v in sorted(days.items())},
        "coverage_columns": ["chair", "session", "day", "turns", "hours", "first", "last"] if detail
                            else ["chair", "day", "sessions", "turns", "hours", "first", "last"],
        "coverage": coverage,
        "forward": {"basis": "forward rows emitted, observed time by the turn's own ET day, not proven card credit",
                    "columns": ["chair", "day", "rows", "hours"], "table": fwd_table, "unusable_rows": fwd_unusable, "hours": fwd_hours},
        "gaps": {"missing_files": {c: {g: (s if detail else len(s)) for g, s in sorted(gens.items())}
                                   for c, gens in sorted(missing.items())},
                 "missing_by_day": {c: dict(sorted(d.items())) for c, d in sorted(missing_days.items())},
                 "missing_basis": ("absent at the chair's seated folder only; other locations unknown" if root is None else
                                   "UNSEARCHED beyond the chair's seated folder: the folder search did not finish (a partial listing, a "
                                   "folder that would not list, or the deadline), so these are not shown absent at known paths; other "
                                   "locations unknown" if unsearched else
                                   "absent at known paths (the chair's seated folder and each immediate folder under the projects root); "
                                   "other locations unknown")
                                  + ". Each day is the ET day of the room's earliest record naming the session, not when its file was lost",
                 "relocated": {"files": len(relocated), "by_folder": dict(sorted(by_folder.items())),
                               **({"sessions": relocated} if detail else {})},
                 "chairs_without_session": sorted(set(chairs) - {c for c, _g in found.values()})},
    }
