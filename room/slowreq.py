"""A slow-request diagnostic for the two routes a stall of the room hurts most: /mcp and /api/approve.

A tracked request still running after SLOW_S gets ONE block on stderr (which is room.log): its static route, age, thread and
stage, and the innermost frames of its own thread as file:function:line. No request body, query, header, local or source text
is read. It is evidence, not a verdict: it shows where THIS request's thread is waiting, not who holds what it waits on, and
it never aborts, retries or replays anything. A request blocked on Log._lock also gets the lock's holder: its thread, how long
it has held and its frames, from the lock's own owner record, read without taking the lock (orch#134). Only a thread that is
inside a `with Log._lock` is named; a holder stuck elsewhere, and a missing or useless stack, prove nothing about load. The approval wait (stage "hold") is expected and says so; it gets at most one
later block, when the wait outlasts its own hold limit (the one approve.py passes to stage(); HOLD_MAX_S only as the fallback).
The sink is stderr alone, so a stall in the database cannot swallow it.

The serve loop gets one more block: RoomServer.service_actions() stamps beat() once per serve_forever pass, and a stamp older
than ACCEPT_S gets ONE block with the serve thread's frames (re-armed by the next beat). It says only that the serve loop has
not progressed, never why. It sees nothing before the first beat, nothing after serve_forever returns (beat_end), and nothing
when the whole process is suspended or GIL-starved, since this watcher thread stops with it.
"""
import contextlib
import os
import sys
import threading
import time

from . import config

SLOW_S = 30.0
TICK_S = 5.0
MAX_FRAMES = 12
ACCEPT_S = 15.0

_here = threading.local()          # the tracked request on THIS thread: .watch and .token


class SlowWatch:
    def __init__(self, slow_s=SLOW_S, tick_s=TICK_S, hold_s=config.HOLD_MAX_S, clock=time.monotonic,
                 frames=sys._current_frames, write=None, accept_s=ACCEPT_S):
        self.slow_s, self.tick_s, self.hold_s, self.accept_s = slow_s, tick_s, hold_s, accept_s
        self._clock, self._frames = clock, frames
        self._write = write or (lambda text: sys.stderr.write(text))
        self._lock = threading.Lock()                # guards _live and _next only; nothing is formatted or written under it
        self._live, self._next = {}, 0
        self._beat = None                            # (stamp, serve thread ident) in one assignment, or None; _beat_done: reported
        self._beat_done = False
        self._thread = None
        self.lock = None                             # db.OwnedLock to name a holder for: set by the server, read without taking it
        self.stop = threading.Event()

    def begin(self, route):
        """-> a token, or None when tracking could not start. Never raises."""
        try:
            self._ensure_thread()                         # first: a failed start leaves no entry behind
            with self._lock:
                self._next += 1
                token = self._next
                self._live[token] = {"route": route, "t0": self._clock(), "ident": threading.get_ident(), "stage": None,
                                     "hold_t0": None, "hold_s": None, "slow_done": False, "hold_done": False}
            return token
        except Exception:                                 # noqa: BLE001 — a diagnostic never fails a request
            return None

    def end(self, token):
        try:
            with self._lock:
                self._live.pop(token, None)
        except Exception:                                 # noqa: BLE001
            pass

    def set_stage(self, token, name, hold_s=None):
        try:
            with self._lock:
                entry = self._live.get(token)
                if entry is not None:
                    entry["stage"] = name
                    entry["hold_t0"] = self._clock() if name == "hold" else None
                    entry["hold_s"] = hold_s
        except Exception:                                 # noqa: BLE001
            pass

    def beat(self):
        """The serve loop made a pass. Never raises."""
        try:
            with self._lock:
                self._beat, self._beat_done = (self._clock(), threading.get_ident()), False
            self._ensure_thread()
        except Exception:                                 # noqa: BLE001
            pass

    def beat_end(self):
        """serve_forever returned: a silence after this is a shutdown, not a stall."""
        try:
            with self._lock:
                self._beat = None
        except Exception:                                 # noqa: BLE001
            pass

    @contextlib.contextmanager
    def track(self, route):
        """Tracks the calling thread's request from here to the end of the block, on every exit."""
        token = self.begin(route)
        prev = (getattr(_here, "watch", None), getattr(_here, "token", None))
        _here.watch, _here.token = (self, token) if token is not None else prev
        try:
            yield
        finally:
            _here.watch, _here.token = prev
            if token is not None:
                self.end(token)

    def close(self):
        self.stop.set()

    def _ensure_thread(self):
        with self._lock:                                  # check and set together: two callers never start two watchers
            if self._thread is not None or self.stop.is_set():
                return
            thread = self._thread = threading.Thread(target=self._run, name="slow-request-watch", daemon=True)
        try:
            thread.start()
        except BaseException:
            with self._lock:
                self._thread = None                       # the next caller may try again
            raise

    def _run(self):
        while not self.stop.wait(self.tick_s):
            self.tick()

    def tick(self):
        """One pass: copy what is due under the lock, then format and write outside it."""
        try:
            now, due, silent = self._clock(), [], None
            with self._lock:
                if self._beat is not None and not self._beat_done and now - self._beat[0] >= self.accept_s:
                    self._beat_done = True
                    silent = (now - self._beat[0], self._beat[1])
                for entry in self._live.values():
                    if not entry["slow_done"] and now - entry["t0"] >= self.slow_s:
                        entry["slow_done"] = True
                        due.append((dict(entry), now - entry["t0"], None))
                    limit = entry["hold_s"] or self.hold_s
                    if entry["stage"] == "hold" and not entry["hold_done"] and now - entry["hold_t0"] > limit:
                        entry["hold_done"] = True
                        due.append((dict(entry), now - entry["t0"], f"the approval wait has outlasted its hold limit {limit:.0f} s"))
            if silent is not None:
                self._emit("\n".join([f"slow diagnostic: serve loop has not progressed for {silent[0]:.0f}s thread={silent[1]}",
                                      *self._frame_lines(silent[1])]) + "\n")
            for entry, age, note in due:
                self._report(entry, age, note)
        except Exception as e:                            # noqa: BLE001
            self._emit(f"slow diagnostic error: {type(e).__name__}\n")

    def _report(self, entry, age, note):
        stage = entry["stage"] or "none"
        if stage == "hold" and note is None:
            stage = "hold (expected: waiting on an approval answer)"
        head = f"slow diagnostic: route={entry['route']} age={age:.0f}s thread={entry['ident']} stage={stage}"
        if note:
            head += f" ({note})"
        self._emit("\n".join([head, *self._frame_lines(entry["ident"]), *self._holder_lines(entry["ident"])]) + "\n")

    def _holder_lines(self, ident):
        """When this request's thread is blocked on the watched lock, who holds it and where. One nonblocking read of the lock's
        owner and waiter records; the lock itself is never taken, so a stalled database cannot delay or swallow the block."""
        lock = self.lock
        try:
            if lock is None or ident not in lock.waiting:
                return []
            owner = lock.owner
            if owner is None:
                return ["  lock holder: none at the sample"]
            return [f"  lock holder: Log._lock thread={owner[0]} held={self._clock() - owner[1]:.0f}s", *self._frame_lines(owner[0])]
        except Exception as e:                            # noqa: BLE001
            return [f"  lock holder unavailable: {type(e).__name__}"]

    def _frame_lines(self, ident):
        lines = []
        try:
            frame = self._frames().get(ident)
            while frame is not None and len(lines) < MAX_FRAMES:
                code = frame.f_code
                lines.append(f"  at {os.path.basename(code.co_filename)}:{code.co_name}:{frame.f_lineno}")
                frame = frame.f_back
        except Exception as e:                            # noqa: BLE001
            lines.append(f"  frames unavailable: {type(e).__name__}")
        return lines

    def _emit(self, text):
        try:
            self._write(text)
        except Exception:                                 # noqa: BLE001
            pass


def stage(name, hold_s=None):
    """Mark the calling thread's tracked request as in `name`, a hold under its own `hold_s` limit. A no-op on an untracked thread."""
    watch, token = getattr(_here, "watch", None), getattr(_here, "token", None)
    if watch is not None and token is not None:
        watch.set_stage(token, name, hold_s)
