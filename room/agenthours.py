"""Durable Claude/Codex hours per arc, credited once when a generation ends."""
import datetime
import threading

from . import arcid, config, db, jsonstore, roomconfig

END = {"occupant_vacated", "occupant_candidate_failed", "boot_resume_failed"}
VENDORS = ("claude", "codex")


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
        data = arcid.load(self.path)
        for arc, entry in data.items():
            self.totals[arc] = {v: max(0.0, float((entry.get("agent_hours") or {}).get(v, 0))) for v in VENDORS}
            self.cursors[arc] = int(entry.get("agent_hours_cursor") or 0)
        # One scan rebuilds live starts and catches terminal rows written before a prior crash.
        for rowid, ts, arc, meta in log.hour_events():
            self._fold(rowid, ts, arc, meta)
        for arc in set(self.totals) | set(self.cursors) | {config.ROOM_ARC}:
            self._save(arc)

    def _vendor(self, chair):
        seat = roomconfig.current().chairs.get(chair)
        return getattr(seat, "vendor", None)

    def _end(self, arc, chair, generation, at, rowid):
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

    def _save(self, arc):
        totals = self.totals.setdefault(arc, {v: 0.0 for v in VENDORS})
        with arcid._lock:
            data = arcid.load(self.path)
            entry = dict(data.get(arc) or {})
            entry["agent_hours"] = dict(totals)
            entry["agent_hours_cursor"] = self.cursors.get(arc, 0)
            data[arc] = entry
            jsonstore.write_atomic(self.path, data)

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
