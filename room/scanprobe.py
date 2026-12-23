"""A per-request probe for the two scans behind /api/state's delivery rows (P54-50 Fix 5): where a slow read spends its time.

batches.unresolved and bridge.unconfirmed take an optional Probe. None is the default and every other caller passes none, so
nothing here runs for them. With one, each scan's time is split into the wait to take store.lock, the work under it, and (for
unresolved) the row work after it, of which the cold Log.get reads are timed apart, and the claims that were open per chair.
All of it lands in the request's Server-Timing header: seconds as laps, counts and samples as `desc` text, never a batch or mail id.

A wait on store.lock past SLOW_S gets a SAMPLE of who holds it, taken while this thread is still blocked: the owner thread id and
name and its innermost frames as file:function:line (no locals, no source text). A sample is a hint, never proof: the RLock
keeps no hold stamp, so the owner is read from its repr (`owner=<ident>`), and "unknown" when that does not parse. The lock is never
wrapped or changed: reentrancy and _is_owned are the RLock's own, and a call that finds the lock free costs one acquire.
"""
import contextlib
import os
import re
import sys
import threading
import time

SLOW_S = 0.1              # a wait this long gets sample 1; the one after SECOND_S more gets sample 2
SECOND_S = 0.3
MAX_FRAMES = 3
MAX_SAMPLES = 4
DESC_MAX = 700
CHAIRS_SHOWN = 12
BY_CHAIR_S = 0.02         # a chair under this and holding no open claim is left out of by_chair
# The laps a probe fills, in the order the header names them. unresolved and unconfirmed are the totals (native_watch times them);
# the rest are parts of them: acquire + scan + rows is the unresolved total, and cold is a part of rows.
LAPS = ("unresolved", "unconfirmed", "unresolved_acquire", "unresolved_scan", "unresolved_rows", "unresolved_cold",
        "unconfirmed_acquire", "unconfirmed_work")
# P54-50 Fix 7: the two parts of the counts lap (Log.desk_counts): the wait for its own lock, and the time under it. NESTED in counts.
COUNT_LAPS = ("counts_acquire", "counts_query")


def _ms(seconds):
    return f"{seconds * 1000:.0f}"


def _owner_of(lock):
    """The thread ident `lock` says owns it, 0 when free, None when its repr cannot say."""
    found = re.search(r"owner=(\d+)", repr(lock))
    return int(found.group(1)) if found else None


def _where(ident):
    """basename:function:line of the innermost MAX_FRAMES frames of that thread, or '?' when it has none."""
    frame, out = sys._current_frames().get(ident), []
    while frame is not None and len(out) < MAX_FRAMES:
        out.append(f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_code.co_name}:{frame.f_lineno}")
        frame = frame.f_back
    return "<".join(out) or "?"


class Probe:
    def __init__(self, laps):
        self.laps = laps                      # the request's Server-Timing steps: name -> seconds
        self.open, self.chairs, self.counts, self.samples = {}, {}, {"hit": 0, "miss": 0, "cold": 0}, []

    def add(self, name, seconds):
        self.laps[name] = self.laps.get(name, 0.0) + seconds

    def chair(self, chair, scan, seconds):
        row = self.chairs.setdefault(chair, {"unresolved": 0.0, "unconfirmed": 0.0})
        row[scan] += seconds

    def cold(self, seconds):
        """One real Log.get (Store.get's cold branch) and its seconds."""
        self.counts["cold"] += 1
        self.add("unresolved_cold", seconds)

    def take(self, lock, name):
        """Acquire `lock`, the wait counted under `<name>_acquire`; a wait past SLOW_S is sampled while still blocked."""
        started = time.perf_counter()
        if not lock.acquire(timeout=SLOW_S):
            self._sample(lock, name, started)
            if not lock.acquire(timeout=SECOND_S):
                self._sample(lock, name, started)
                lock.acquire()
        waited = time.perf_counter() - started
        self.add(f"{name}_acquire", waited)
        return waited

    def _sample(self, lock, name, started):
        if len(self.samples) >= MAX_SAMPLES:
            return
        owner = _owner_of(lock)
        who = "unknown" if owner is None else "free" if owner == 0 else \
            f"{owner}({next((t.name for t in threading.enumerate() if t.ident == owner), '?')}) at {_where(owner)}"
        self.samples.append(f"{name} waited {_ms(time.perf_counter() - started)}ms owner={who}")

    def notes(self):
        """{name: desc text} for the header: counts and samples, ASCII only, no quote, each under DESC_MAX."""
        shown = sorted(self.open.items())
        notes = {"open_claims": " ".join(f"{c}={n}" for c, n in shown) + f" hit={self.counts['hit']} miss={self.counts['miss']}"
                                f" cold={self.counts['cold']}"}
        rows = sorted(((c, self.chairs.get(c, {})) for c in {*self.open, *self.chairs}),
                      key=lambda r: -(r[1].get("unresolved", 0.0) + r[1].get("unconfirmed", 0.0)))
        rows = [r for r in rows if self.open.get(r[0]) or sum(r[1].values()) >= BY_CHAIR_S][:CHAIRS_SHOWN]
        if rows:
            notes["by_chair"] = " | ".join(f"{c} open={self.open.get(c, 0)} res={_ms(v.get('unresolved', 0.0))}ms"
                                           f" unc={_ms(v.get('unconfirmed', 0.0))}ms" for c, v in rows)
        if self.samples:
            notes["lock_sample"] = "a sample, a hint and not a proof: " + " / ".join(self.samples)
        return {k: re.sub(r"[^ -~]|\"", "_", v)[:DESC_MAX] for k, v in notes.items()}


@contextlib.contextmanager
def held(lock, probe, name, phase, chair=None):
    """`with lock:` for a caller that may be probed. With a probe: the wait is `<name>_acquire`, the time held is `<name>_<phase>`,
    and both count toward `chair`'s row of the scan `name`."""
    if probe is None:
        with lock:
            yield
        return
    waited = probe.take(lock, name)
    started = time.perf_counter()
    try:
        yield
    finally:
        lock.release()
        worked = time.perf_counter() - started
        probe.add(f"{name}_{phase}", worked)
        if chair is not None:
            probe.chair(chair, name, waited + worked)
