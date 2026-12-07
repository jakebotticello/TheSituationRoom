"""The room's mode (P11-5, owner room:176564, 176583; oc rulings room:176898, 177011): Live, Away or Dormant.

    m = Mode(store, log, arc)         m.get() -> {mode, source, since, by[, error]}
    m.set("away", by="jake")          one durable change: state/mode.json, one `mode` event, SSE `mode`; -> the stored read-back
    m.name()                          the bare mode, for the gates that ask on every pass

LIVE is today's room. AWAY: the silence alarm recurs every 30 minutes while the quiet continues (silence.AWAY_TICK_S). DORMANT: no
new wake from the Waker (a chair's mail waits), the silence alarm and the pager, and queued Fable reviews do not start (one
already running finishes); a turn in flight is never cut off. The owner's own mail in Dormant puts the room back to Live first
(`jake_mail`, hooked into db.record), so the chair it is for wakes once.

A file that cannot be read or fails `check` is never taken as the owner's word: it reads as Live with source "error" and the
reason, so a damaged file can never idle the room. silence.json is never touched, so Live returns today's settings.
"""
import os
import threading
import time

from . import config, db, jsonstore

MODES = ("live", "away", "dormant")
PATH = config.STATE / "mode.json"


def check(mode):
    """Raise ValueError naming what is wrong with a mode; the one rule the file, the route and the tool share."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {list(MODES)}, got {mode!r}")


def _read(path):
    """{mode, since, by} as stored, or raises FileNotFoundError / OSError / ValueError."""
    raw = jsonstore.load(path, strict=True)
    if not isinstance(raw, dict):
        raise ValueError(f"expected an object with mode, since and by, got {type(raw).__name__}")
    if set(raw) !={"mode", "since", "by"}:
        raise ValueError(f"expected exactly mode, since and by, got {sorted(raw)}")
    check(raw["mode"])
    if isinstance(raw["since"], bool) or not isinstance(raw["since"], int) or not isinstance(raw["by"], str):
        raise ValueError("since must be a whole number and by a string")
    return raw


class Mode:
    def __init__(self, store, log, arc, path=None, now=time.time):
        self.store, self.log, self.arc, self.path, self.now = store, log, arc, path or PATH, now
        self._lock = threading.Lock()
        self._seen = None                       # ((size, mtime_ns), settings): a pass that finds the file unchanged reads nothing

    def get(self):
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return {"mode": "live", "source": "default", "since": None, "by": None}
        except OSError as e:
            return {"mode": "live", "source": "error", "since": None, "by": None, "error": f"{self.path}: {e}"}
        key = (st.st_size, st.st_mtime_ns)
        if self._seen and self._seen[0] == key:
            return dict(self._seen[1])
        try:
            out = {**_read(self.path), "source": "state"}
        except OSError as e:                    # a transient read failure is not cached: the next pass reads the file again
            return {"mode": "live", "source": "error", "since": None, "by": None, "error": f"{self.path}: {e}"}
        except ValueError as e:                 # a bad file stays bad until it changes, so that is cached under its stat key
            out = {"mode": "live", "source": "error", "since": None, "by": None, "error": f"{self.path}: {e}"}
        self._seen = (key, out)
        return dict(out)

    def name(self):
        return self.get()["mode"]

    def set(self, mode, by):
        """Change the mode. -> the stored read-back (the echo is the file, canon 0.4). A change to the mode already held
        writes nothing and records nothing, except Live read from a missing or damaged file: that writes the file and
        records live -> live."""
        check(mode)
        if not isinstance(by, str) or not by:
            raise ValueError("a mode change records who made it")
        with self._lock:
            was = self.get()
            if was["mode"] == mode and was["source"] == "state":
                return was
            jsonstore.write_atomic(self.path, {"mode": mode, "since": int(self.now()), "by": by})
            self._seen = None
            echo = self.get()
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc,
                      body=f"room mode {was['mode']} -> {mode} by {by}",
                      meta={"event": "mode", "mode": mode, "was": was["mode"], "by": by})
            self.store.publish("mode", echo)    # under the lock: close changes publish in the order they were made
        return echo

    def jake_mail(self):
        """The owner's own mail reached the room: in Dormant, back to Live before anything routes it."""
        if self.name() == "dormant":
            self.set("live", "jake")
