"""The owner's interactive PowerShell terminal (orch#161 / P23-142): the session host and the terminal's own credential.

One ConPTY PowerShell per Steward daemon, in the same pseudoconsole and kill-on-close job `shim.PseudoConsole` gives a chair. It is
the owner's tool, not a seat: no chair, no Steward tool and no room-log body ever reaches it. Output lives in this process's memory (a ring
buffer), never in a file a chair could read; the room log gets metadata only (start, end, byte counts), never a key or a screen byte.

    Terminals.open(cols, rows)       -> the live session, or a new one
    Terminals.follow(sid, cursor)    -> a generator of the output the page streams
    Terminals.write / resize / close
    Terminals.check(token)           -> whether a presented terminal token is this boot's

The terminal token is its own 256-bit secret, minted at construction and held here only. server.py gives it to one page (the pane's
iframe on the localhost origin) and requires it, with the exact localhost Origin and a frame-owned peer, on every terminal route. The
room token never opens this surface.
"""
import base64
import hmac
import os
import secrets
import shutil
import subprocess
import threading
import time

from . import shim
from .writes import RoomError

RING_BYTES = 256 * 1024
CHUNK_BYTES = 64 * 1024            # one streamed event carries at most this much
IN_MAX = 64 * 1024                 # one input request carries at most this much
COLS, ROWS = (20, 400), (5, 200)
HEARTBEAT_S = 15
END_WAIT_S = 10
REFUSED_EVERY_S = 60
SHELLS = ("pwsh.exe", "powershell.exe")
ENV_DROP = ("ROOM_", "TSAR_", "CLAUDE_CODE_")     # the room's and the chair launcher's variables stay out of the owner's shell


XTERM = "xterm/6.0.0"      # under web/, not web/vendor/ (.gitignore line 11 ignores any vendor/); @xterm/xterm 6.0.0 and @xterm/addon-fit 0.11.0, MIT, pinned in SHA256SUMS there
ASSETS = {"terminal.js": ("terminal/terminal.js", "text/javascript"), "terminal.css": ("terminal/terminal.css", "text/css"),
          "xterm.js": (f"{XTERM}/xterm.js", "text/javascript"), "xterm.css": (f"{XTERM}/xterm.css", "text/css"),
          "addon-fit.js": (f"{XTERM}/addon-fit.js", "text/javascript")}      # the only files /terminal/a/<name> serves: a name, never a path
PAGE = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Terminal</title>'
        '<meta name="terminal-token" content="{token}">'
        '<link rel="stylesheet" href="/terminal/a/xterm.css"><link rel="stylesheet" href="/terminal/a/terminal.css"></head>'
        '<body><div id="note">Installs and restarts of the room end running commands here.</div><div id="t"></div>'
        '<script src="/terminal/a/xterm.js"></script><script src="/terminal/a/addon-fit.js"></script>'
        '<script type="module" src="/terminal/a/terminal.js"></script></body></html>')


def csp(parent_origin):
    """The terminal page's policy. 'unsafe-inline' is for STYLES only: xterm 6.0.0 builds <style> elements and has no nonce option (measured
    8 style-src-elem violations without it). Scripts stay 'self', and the page has no HTML injection point (xterm writes text nodes)."""
    return ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
            f"base-uri 'none'; form-action 'none'; frame-ancestors {parent_origin}")


def _clamp(value, bounds, what):
    if type(value) is not int or not bounds[0] <= value <= bounds[1]:
        raise RoomError(400, f"{what} is an integer from {bounds[0]} to {bounds[1]}")
    return value


class _Session:
    def __init__(self, sid, pty, shell, cols, rows):
        self.id, self.pty, self.shell, self.cols, self.rows = sid, pty, shell, cols, rows
        self.ring, self.base = bytearray(), 0          # base: the absolute offset of ring[0]
        self.cond = threading.Condition()
        self.end = None                                # {"reason", "exit"} once over
        self.bytes_in = self.bytes_out = 0
        self.closing, self.why = False, "closed"       # why: the end reason once `closing` is set; a self-exit sets it to "exited"
        self.io = threading.Lock()                     # held by write, resize and the final pty.close(), so no call runs on a closed handle


class Terminals:
    def __init__(self, cwd, emit, pty_class=shim.PseudoConsole, environ=None, which=shutil.which):
        """`emit(event, body, meta)` writes the room-log row (metadata only); a failing emit never stops the terminal."""
        self.token = secrets.token_urlsafe(32)
        self._cwd, self._emit, self._pty, self._which = str(cwd), emit, pty_class, which
        self._environ = environ
        self._lock = threading.Lock()
        self._session = None
        self._refused = {}

    def check(self, presented):
        return isinstance(presented, str) and hmac.compare_digest(presented.encode("utf-8"), self.token.encode("utf-8"))

    def _env(self):
        return {k: v for k, v in (self._environ if self._environ is not None else os.environ).items() if not k.upper().startswith(ENV_DROP)}

    def _note(self, event, body, **meta):
        try:
            self._emit(event, body, meta)
        except Exception:                              # noqa: BLE001: a record that did not write never ends the owner's shell
            pass

    def refuse(self, reason):
        """A refused call leaves one row per reason a minute (the reason is a fixed word, never a header value or the token)."""
        now = time.monotonic()
        if now - self._refused.get(reason, -REFUSED_EVERY_S) >= REFUSED_EVERY_S:
            self._refused[reason] = now
            self._note("terminal_refused", f"terminal refused: {reason}", reason=reason)

    def _live(self, sid):
        s = self._session
        if s is None or s.id != sid:
            raise RoomError(404, "no such terminal session; open one")
        return s

    def open(self, cols, rows):
        """-> the view of the live session (attached), or of a new one. A second open never starts a second shell."""
        cols, rows = _clamp(cols, COLS, "cols"), _clamp(rows, ROWS, "rows")
        with self._lock:
            s = self._session
            if s is not None and s.end is None:
                self._note("terminal_attach", f"terminal attach {s.id}", session=s.id)
                return self._view(s, True)
            shell = next((p for p in map(self._which, SHELLS) if p), None)
            if shell is None:
                raise RoomError(503, "no PowerShell (pwsh.exe or powershell.exe) was found")
            pty = None
            try:
                pty = self._pty(cols, rows)
                pty.spawn(subprocess.list2cmdline([shell, "-NoLogo"]), self._cwd, self._env())
            except (shim.ShimError, OSError) as e:
                if pty is not None:
                    pty.close()
                self._note("terminal_refused", "terminal start failed", reason=f"{type(e).__name__}: {e}")
                raise RoomError(503, f"the terminal would not start: {e}") from None
            s = self._session = _Session(secrets.token_hex(8), pty, shell, cols, rows)
            threading.Thread(target=self._pump, args=(s,), daemon=True, name="terminal-pump").start()
            threading.Thread(target=self._watch, args=(s,), daemon=True, name="terminal-watch").start()
            self._note("terminal_open", f"terminal open {s.id} {cols}x{rows}", session=s.id, shell=shell, pid=pty.pid, cols=cols, rows=rows)
            return self._view(s, False)

    def _view(self, s, attached):
        with s.cond:
            return {"session": s.id, "attached": attached, "base": s.base, "end_cursor": s.base + len(s.ring), "cols": s.cols, "rows": s.rows}

    def _pump(self, s):
        while True:
            data = s.pty.read()
            if not data:
                break
            with s.cond:
                s.ring += data
                s.bytes_out += len(data)
                over = len(s.ring) - RING_BYTES
                if over > 0:
                    del s.ring[:over]
                    s.base += over
                s.cond.notify_all()
        code = s.pty.wait(5)
        with s.cond:
            s.end = {"reason": s.why if s.closing else "exited", "exit": code}
            mine = not s.closing                       # decided with `end`, under the lock close() decides on
            s.cond.notify_all()
        if mine:                                       # a close() in flight closes the handles itself, once its end() is done with them
            with s.io:
                s.pty.close()
        self._note("terminal_end", f"terminal end {s.id} {s.end['reason']}", session=s.id, reason=s.end["reason"], exit=code,
                   bytes_in=s.bytes_in, bytes_out=s.bytes_out)

    def _watch(self, s):
        """The shell leaving on its own (`exit`): ConPTY keeps the output pipe open until its console is closed (measured, orch#161: typing exit
        left the pump in read() forever), so the end is detected on the process handle and the console is closed to release the pump."""
        while True:
            with s.io:                                 # each look at the process handle is inside io, so the final pty.close() cannot overlap it
                if s.end is not None:
                    return
                gone = s.pty.wait(0) is not None
            if gone:
                break
            with s.cond:
                s.cond.wait_for(lambda: s.end is not None, 0.5)
        with s.cond:
            first = s.end is None and not s.closing
            if first:
                s.closing, s.why = True, "exited"
        if first:
            s.pty.end()
            with s.cond:
                s.cond.wait_for(lambda: s.end is not None, END_WAIT_S)
            if s.end is not None:
                with s.io:
                    s.pty.close()

    def follow(self, sid, cursor):
        """-> a generator of ("out", {cursor, reset, data}) / ("beat", {}) / ("end", {reason, exit}) from `cursor` (None: from the start
        of the ring). `reset` is true when the stream does not continue the client's screen (a first read, or the ring moved past its
        cursor). The session and the cursor are checked now, before the caller sends any header."""
        s = self._live(sid)
        if cursor is not None and (type(cursor) is not int or cursor < 0):
            raise RoomError(400, "cursor is a non-negative integer")
        with s.cond:
            if cursor is not None and cursor > s.base + len(s.ring):
                raise RoomError(400, "cursor is past the end of the output")
        return self._follow(s, cursor)

    def _follow(self, s, cursor):
        while True:
            with s.cond:
                if cursor is not None and cursor > s.base + len(s.ring):
                    raise RoomError(400, "cursor is past the end of the output")
                waited = True
                while cursor is not None and s.base + len(s.ring) <= cursor and s.end is None and waited:
                    waited = s.cond.wait(HEARTBEAT_S)
                reset = cursor is None or cursor < s.base
                start = s.base if reset else cursor
                chunk = bytes(s.ring[start - s.base:start - s.base + CHUNK_BYTES])
                end, now = s.end, start + len(chunk)
                more = now < s.base + len(s.ring)
            if chunk or reset:
                yield "out", {"cursor": now, "reset": reset, "data": base64.b64encode(chunk).decode("ascii")}
                cursor = now
            elif end is None:
                yield "beat", {}
            if end is not None and not more:
                yield "end", end
                return

    def write(self, sid, data):
        if not isinstance(data, str):
            raise RoomError(400, "data is a string")
        try:
            raw = data.encode("utf-8")
        except UnicodeEncodeError:
            raise RoomError(400, "data is not valid text (a lone surrogate)") from None
        if not raw or len(raw) > IN_MAX:
            raise RoomError(400, f"data is 1 to {IN_MAX} bytes")
        s = self._live(sid)
        n = 0
        with s.io:
            if s.end is not None:
                raise RoomError(409, "the terminal has ended; open a new one")
            try:
                while n < len(raw):                    # a pipe write may come up short; finish it or fail loud
                    took = s.pty.write(raw[n:])
                    if took <= 0:
                        raise shim.ShimError("the pipe took no bytes")
                    n += took
            except shim.ShimError as e:
                s.bytes_in += n
                raise RoomError(502, f"the terminal took {n} of {len(raw)} bytes, then: {e}") from None
            s.bytes_in += n
        return {"bytes": n}

    def resize(self, sid, cols, rows):
        cols, rows = _clamp(cols, COLS, "cols"), _clamp(rows, ROWS, "rows")
        s = self._live(sid)
        with s.io:
            if s.end is not None:
                raise RoomError(409, "the terminal has ended; open a new one")
            try:
                s.pty.resize(cols, rows)
            except shim.ShimError as e:
                raise RoomError(502, f"the terminal would not resize: {e}") from None
        s.cols, s.rows = cols, rows
        return {"cols": cols, "rows": rows}

    def close(self, sid):
        """End the shell and its job, and wait for the pump to say so. -> {"ended": {reason, exit}}."""
        s = self._live(sid)
        with s.cond:
            first = s.end is None and not s.closing    # the one close() that ends the shell owns the handles afterwards
            if first:
                s.closing = True
        if first:
            s.pty.end()
        with s.cond:
            s.cond.wait_for(lambda: s.end is not None, END_WAIT_S)
        if s.end is None:
            raise RoomError(504, f"the shell was still running {END_WAIT_S} s after its console was closed")
        if first:
            with s.io:                                 # waits out any write or resize already inside the pty
                s.pty.close()
        return {"ended": s.end}

    def stop(self):
        """The daemon is going down: end the shell. (Its job also dies with this process, which is the guarantee; this is the tidy path.)"""
        with self._lock:
            s = self._session
        if s is None:
            return
        with s.cond:
            first = s.end is None and not s.closing    # claimed under the lock the pump and close() decide on; it leaves the handles to the process exit
            if first:
                s.closing = True
        if first:
            try:
                s.pty.end()
            except Exception:                          # noqa: BLE001: the job's KILL_ON_JOB_CLOSE is the backstop
                pass
