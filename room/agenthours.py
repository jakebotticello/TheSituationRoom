"""Durable Claude/Codex hours per arc, for the OC's hours tool: the card draws neither (it draws seatedcard.py's). `agent_hours`
is seat tenure, credited once when a generation ends. `work_hours` is the elapsed time of FINISHED TURNS, credited as their rows
are written. A turn's elapsed time can include waits inside it: a proxy for working time, not compute time."""
import datetime
import pathlib
import threading

from . import arcid, config, db, jsonstore, roomconfig

END = {"occupant_vacated", "occupant_candidate_failed", "boot_resume_failed"}
VENDORS = ("claude", "codex")
MAX_TURN_MS = 30 * 86_400_000     # a data-acceptance bound, not a hung-turn timeout: a longer figure is not credited
TOOL_TIME_MIN_MS = 60_000         # P54-19: a shorter call gets no `tool_time` row
CHECKPOINT_VERSION = 1            # bump when _fold's rules change, so the whole log is folded again
CHECKPOINT_KEYS = {"version", "scanned", "starts", "vendors", "closed", "cursors", "work_cursors"}


def _checkpoint_path(path):
    path = pathlib.Path(path)
    return path.with_name(path.stem + "_hours_checkpoint.json")


def _check_rows(name, rows, tail):
    """A ValueError unless `rows` is a list of (arc, chair, generation) rows, each followed by one value of a `tail` type
    (the start time or the vendor stamp) when `tail` is given."""
    if type(rows) is not list:
        raise ValueError(f"{name} is not a list")
    for row in rows:
        if not (type(row) is list and len(row) == (4 if tail else 3) and type(row[0]) is str and type(row[1]) is str
                and type(row[2]) in (int, float, str, bool) and (tail is None or type(row[3]) in tail)):
            raise ValueError(f"a bad {name} row: {row!r}")


def _check_checkpoint(data):
    """-> `data` when it is a whole boot checkpoint, else a ValueError naming what is wrong with it."""
    unknown, missing = sorted(set(data) - CHECKPOINT_KEYS), sorted(CHECKPOINT_KEYS - set(data))
    if unknown or missing:
        raise ValueError(f"unknown keys {unknown}, missing keys {missing}")
    if data["version"] != CHECKPOINT_VERSION:
        raise ValueError(f"version {data['version']!r}, not {CHECKPOINT_VERSION}")
    if type(data["scanned"]) is not int or data["scanned"] < 0:
        raise ValueError(f"scanned is {data['scanned']!r}")
    for name in ("cursors", "work_cursors"):
        if type(data[name]) is not dict or any(type(v) is not int for v in data[name].values()):
            raise ValueError(f"{name} is not a rowid per arc")
    for name, tail in (("starts", (int, float)), ("vendors", (str,)), ("closed", None)):
        _check_rows(name, data[name], tail)
    return data


def write_checkpoint(path, data):
    """The checkpoint's one writer: anything but a whole checkpoint is refused before a byte is written.
    -> what the file holds afterwards, read back."""
    jsonstore.write_atomic(path, _check_checkpoint(data))
    stored = jsonstore.load(path, strict=True)
    if stored != data:
        raise ValueError(f"{path} does not hold what was written")
    return stored


def _ms(value):
    """A turn's duration if it is a number from 0 to MAX_TURN_MS (a bool is not one), else None. Compared, never
    converted: a huge int would raise OverflowError in math.isfinite, and NaN, inf and negatives all fail the range."""
    return value if type(value) in (int, float) and 0 <= value <= MAX_TURN_MS else None


def tool_time(chair, tool, tool_use_id, duration_ms):
    """-> the {"body", "meta"} of one `tool_time` row (who, which tool, how long, never its input or output), or None for
    an unusable duration or one under TOOL_TIME_MIN_MS. Both vendors' rows are built here."""
    ms = _ms(duration_ms)
    if ms is None or ms < TOOL_TIME_MIN_MS:
        return None
    tool = str(tool)[:200]
    return {"body": f"{chair} {tool} ran {ms / 1000:.0f} s",
            "meta": {"event": "tool_time", "chair": chair, "tool": tool, "tool_use_id": str(tool_use_id)[:200],
                     "duration_ms": ms}}


def _turn_credits(meta):
    """-> [(vendor, duration_ms)] for the finished turns one event holds. The vendor is the row's own source, never the
    chair's registry vendor. Codex: a `turn` event that is not turn/started (that one is inProgress, no duration). Claude
    (P54-3c): the daemon's own `claude_turn` row, written from the chair's transcript `turn_duration` line (activity.py;
    the main conversation only, a subagent's turn is inside its parent's). The room-receipts mod's `usage_receipt` turn rows
    credit nothing: the daemon's row is the one Claude source, and a seat that had the mod on would be counted twice."""
    event = meta.get("event")
    if event == "turn" and meta.get("status") != "inProgress":
        return [("codex", _ms(meta.get("duration_ms")))]
    if event == "claude_turn":
        return [("claude", _ms(meta.get("duration_ms")))]
    return []


def _seconds(value):
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (AttributeError, TypeError, ValueError):
        return None


class Tracker:
    def __init__(self, log, path=None):
        self.log, self.path = log, path or arcid.PATH
        self._lock = threading.RLock()
        self.starts = {}
        self.vendors = {}      # (arc, chair, generation) -> the vendor its spawn row stamped
        self.closed = set()
        self.totals = {}
        self.cursors = {}
        self.work = {}            # arc -> {vendor: hours of finished turns}
        self.work_cursors = {}    # arc -> the newest row credited, saved with `work` in one write (a replay credits nothing twice)
        self.scanned = 0        # the newest row catch_up has looked at, matching or not; the boot scan sets it
        self._dirty = set()
        data = arcid.load(self.path)
        for arc, entry in data.items():
            self.totals[arc] = {v: max(0.0, float((entry.get("agent_hours") or {}).get(v, 0))) for v in VENDORS}
            self.cursors[arc] = int(entry.get("agent_hours_cursor") or 0)
            self.work[arc] = {v: max(0.0, float((entry.get("work_hours") or {}).get(v, 0))) for v in VENDORS}
            self.work_cursors[arc] = int(entry.get("work_hours_cursor") or 0)
        # One scan rebuilds live starts and catches terminal rows written before a prior crash. Its upper bound is read
        # first, so a row written during the scan is catch_up's, never skipped between the two.
        head = log.head()
        for rowid, ts, arc, meta in log.hour_events(self._resume(head), head):
            self._fold(rowid, ts, arc, meta)
        self.scanned = head
        for arc in set(self.totals) | set(self.cursors) | set(self.work) | {config.ROOM_ARC}:
            self._save(arc)
        self._checkpoint()

    def _resume(self, head):
        """-> the rowid the boot scan starts after: the checkpoint's `scanned`, with its starts, vendor stamps and closed
        set restored, or 0 (the whole log) when it cannot be trusted. Totals stay in the arc record alone, saved before the
        checkpoint was written, so that record only has to be at least as far as the checkpoint's cursors."""
        try:
            data = _check_checkpoint(jsonstore.load(_checkpoint_path(self.path), strict=True))
            if data["scanned"] > head:
                raise ValueError(f"it scanned to {data['scanned']}, past the log's head {head}")
            behind = sorted({arc for name, mine in (("cursors", self.cursors), ("work_cursors", self.work_cursors))
                             for arc, at in data[name].items() if mine.get(arc, 0) < at})
            if behind:
                raise ValueError(f"the arc record is behind it for {behind}")
        except (OSError, ValueError) as e:
            print(f"agenthours: no usable hour checkpoint, scanning the whole log: {type(e).__name__}: {e}", flush=True)
            return 0
        self.starts = {tuple(row[:3]): row[3] for row in data["starts"]}
        self.vendors = {tuple(row[:3]): row[3] for row in data["vendors"]}
        self.closed = {tuple(row) for row in data["closed"]}
        return data["scanned"]

    def _checkpoint(self):
        """Boot only: here the state is a rowid-ordered fold up to `scanned`. Live state is not one (record() folds its row
        ahead of `scanned`, and catch_up folds nothing), so it is never written."""
        try:
            write_checkpoint(_checkpoint_path(self.path), {
                "version": CHECKPOINT_VERSION, "scanned": self.scanned,
                "starts": [[*key, at] for key, at in self.starts.items()],
                "vendors": [[*key, vendor] for key, vendor in self.vendors.items()],
                "closed": [list(key) for key in self.closed],
                "cursors": dict(self.cursors), "work_cursors": dict(self.work_cursors)})
        except (OSError, ValueError) as e:
            print(f"agenthours: the hour checkpoint was not written: {type(e).__name__}: {e}", flush=True)

    def _vendor(self, chair):
        seat = roomconfig.current().chairs.get(chair)
        return getattr(seat, "vendor", None)

    def _end(self, arc, chair, generation, at, rowid):
        if generation is None:      # an old row that names none ends none; a None key in `closed` fails the checkpoint's row check
            return
        key = (arc, chair, generation)
        if key in self.closed:
            return
        self.closed.add(key)
        start = self.starts.pop(key, None)
        stamped = self.vendors.pop(key, None)
        if start is None or at is None or rowid <= self.cursors.get(arc, 0):
            return
        # The vendor the generation's own spawn row named; a row from before that stamp falls back to the chair's current
        # vendor, which is wrong for a cross-vendor swap's predecessor (history is not corrected).
        vendor = stamped or self._vendor(chair)
        if vendor in VENDORS:
            totals = self.totals.setdefault(arc, {v: 0.0 for v in VENDORS})
            totals[vendor] += max(0.0, at - start) / 3600

    def _fold(self, rowid, ts, arc, meta):
        if not isinstance(meta, dict):
            return
        chair, generation, event = meta.get("chair"), meta.get("generation"), meta.get("event")
        if not arc or not chair:
            return
        self._work(rowid, arc, meta)
        at = _seconds(ts)
        if event == "spawn" and meta.get("action") != "resume":
            predecessor = meta.get("predecessor")
            if predecessor is None:
                live = [g for a, c, g in self.starts if a == arc and c == chair and isinstance(g, int)
                        and isinstance(generation, int) and g < generation]
                predecessor = max(live) if live else None
            if predecessor is not None:
                self._end(arc, chair, predecessor, at, rowid)
        if generation is not None and at is not None:
            self.starts.setdefault((arc, chair, generation), at)
            if event == "spawn" and meta.get("vendor") in VENDORS:
                self.vendors.setdefault((arc, chair, generation), meta["vendor"])
        if event == "occupant_activated":
            predecessor = meta.get("predecessor")
            if predecessor is not None:
                self._end(arc, chair, predecessor, at, rowid)
        elif event == "handoff_lease_granted":
            # Older activation rows lack predecessor; the next lease row names it.
            self._end(arc, chair, generation, at, rowid)
        elif event in END:
            self._end(arc, chair, generation, at, rowid)
        self.cursors[arc] = max(self.cursors.get(arc, 0), rowid)

    def _work(self, rowid, arc, meta):
        """Credit the finished turns one event holds, once: only past this arc's work cursor."""
        credits = _turn_credits(meta)
        if not credits or rowid <= self.work_cursors.get(arc, 0):
            return
        self.work_cursors[arc] = rowid
        self._dirty.add(arc)
        work = self.work.setdefault(arc, {v: 0.0 for v in VENDORS})
        for vendor, ms in credits:
            if ms is not None:
                work[vendor] += ms / 3_600_000

    def catch_up(self):
        """Credit the turns finished since the last look; the roster pass calls it. The upper bound is read before the
        query, and `scanned` moves to it even when nothing matched, so a quiet tail is never read twice and no row falls
        between two passes. The work totals and their cursor go to disk in one write."""
        with self._lock:
            upto = self.log.head()
            if upto > self.scanned:
                for rowid, ts, arc, meta in self.log.hour_events(self.scanned, upto):
                    if isinstance(meta, dict) and arc and meta.get("chair"):
                        self._work(rowid, arc, meta)
                self.scanned = upto
            for arc in sorted(self._dirty):
                self._save(arc)

    def _save(self, arc):
        totals = self.totals.setdefault(arc, {v: 0.0 for v in VENDORS})
        work = self.work.setdefault(arc, {v: 0.0 for v in VENDORS})
        with arcid._lock:
            data = arcid.load(self.path)
            entry = dict(data.get(arc) or {})
            entry["agent_hours"] = dict(totals)
            entry["agent_hours_cursor"] = self.cursors.get(arc, 0)
            entry["work_hours"] = dict(work)
            entry["work_hours_cursor"] = self.work_cursors.get(arc, 0)
            data[arc] = entry
            jsonstore.write_atomic(self.path, data)
        self._dirty.discard(arc)

    def record(self, store, *, chair, event, body, arc, **meta):
        """Serialize append and accounting; a crash between them is recovered by the boot scan."""
        with self._lock:
            ev = db.record(self.log, store, frm="room", to=[chair], kind="system", arc=arc,
                           body=body, meta=dict(meta, event=event, chair=chair))
            rowid = ev["source"]["rowid"]
            self._fold(rowid, ev["ts"], arc, ev["meta"])
            if event in END or event == "occupant_activated" or (event == "spawn" and meta.get("predecessor")):
                self._save(arc)
            return ev
