"""Slice 6: the chair's librarian. Spawn one over stdio, `boot` every part, then `declare` the chair.

    seat_chair(chair, harness_id, arc, seat="CC") -> {"sid", "parts", "declared", "text"}

A chair that is not declared gets no doorbell and no relay mail: the doorbell writes
`no-current-target` for it, which is the noise on the walk today. Declaring it closes that.

🔴 TWO TRAPS, both measured on this box, both the reason this file exists:

1. **The librarian returns failures with `isError: false`.** Every refusal is ordinary text that starts
   with `ERROR:`. So `_text()` parses the PREFIX and never trusts the flag. (2026-09-20, the declare probe:
   `canon/evidence/declare_probe.py`.)
2. **`boot` is paginated.** Part 1 mints the session id and prints
   `Next: boot('<project>', sid='s-xxxxxxxx', part=2)`; the reader has not booted until it has read every
   part. `boot()` follows that line to the end rather than reading part 1 and stopping.

Nothing is imported from the older MCP server; this speaks the same JSON-RPC every Claude session speaks, and
the librarian's own MCP entry is read (read-only) by `spawn.find_wallaby()`.
"""
import json
import re
import subprocess
import threading
import time

SID_RE = re.compile(r"=====\s*SESSION ID:\s*(s-[0-9a-f]+)\s*=====", re.I)
NEXT_PART_RE = re.compile(r"^Next:\s*boot\((.*?),\s*part=(\d+)\)", re.M)
PART_RE = re.compile(r"=====\s*PART\s+(\d+)\s+OF\s+(\d+)\b", re.I)
ERROR_PREFIX = "ERROR:"
MAX_PARTS = 20
BOOT_TIMEOUT_S = 90.0
CALL_TIMEOUT_S = 30.0
START_TIMEOUT_S = 30.0


class LibrarianError(Exception):
    """A refusal or a failure, with the librarian's own words where it gave any."""


def is_refusal(text):
    """🔴 The ONE test for a librarian failure: the text prefix. `isError` is false on refusals."""
    return isinstance(text, str) and text.lstrip().startswith(ERROR_PREFIX)


def parse_sid(text):
    m = SID_RE.search(text or "")
    return m.group(1) if m else None


class Librarian:
    """One stdio librarian process. Use it as a context manager; it is not thread-safe."""

    def __init__(self, entry, timeout=CALL_TIMEOUT_S):
        if not isinstance(entry, dict) or not entry.get("command"):
            raise LibrarianError(f"no librarian command in the MCP entry: {entry!r}")
        self.entry, self.timeout = entry, timeout
        self.proc = None
        self._lines, self._err = [], []
        self._parsed, self._replies = 0, {}            # _lines already parsed, and the id-carrying messages among them
        self._next_id = 0

    # ---- process -------------------------------------------------------------------------------
    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()
        return False

    def start(self):
        argv = [self.entry["command"], *(self.entry.get("args") or [])]
        env = self.entry.get("env") or None
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                         errors="replace", bufsize=1, env=env)
        except OSError as e:
            raise LibrarianError(f"could not start the librarian ({argv[0]}): {e}") from e
        threading.Thread(target=self._drain, args=(self.proc.stdout, self._lines), daemon=True).start()
        threading.Thread(target=self._drain, args=(self.proc.stderr, self._err), daemon=True).start()
        self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                 "clientInfo": {"name": "tsar-room", "version": "1"}},
                  timeout=START_TIMEOUT_S)
        self._notify("notifications/initialized")
        return self

    @staticmethod
    def _drain(pipe, into):
        for line in pipe:
            into.append(line)

    def close(self):
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        for pipe in (self.proc.stdout, self.proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass
        self.proc = None

    def stderr(self):
        return "".join(self._err)[-500:]

    # ---- JSON-RPC ------------------------------------------------------------------------------
    def _send(self, msg):
        if self.proc is None or self.proc.poll() is not None:
            raise LibrarianError(f"the librarian is not running (exit {self.proc.poll() if self.proc else None}); "
                                 f"stderr: {self.stderr()}")
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except OSError as e:
            raise LibrarianError(f"could not write to the librarian: {e}; stderr: {self.stderr()}") from e

    def _notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def _reply(self, rid):
        """The first message carrying id `rid`, or None yet. Each stdout line is parsed once, on the tick that first sees it
        (P55-16 F6), and no further than the match: a line that is not JSON is skipped, a reply for another id is kept for its
        own call, and a reply is dropped from `_replies` once its call takes it."""
        if rid in self._replies:
            return self._replies.pop(rid)
        for i in range(self._parsed, len(self._lines)):
            self._parsed = i + 1
            try:
                msg = json.loads(self._lines[i])
            except ValueError:
                continue
            if msg.get("id") == rid:
                return msg
            if msg.get("id") is not None:
                self._replies.setdefault(msg["id"], msg)
        return None

    def _rpc(self, method, params, timeout=None):
        self._next_id += 1
        rid = self._next_id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        end = time.monotonic() + (timeout or self.timeout)
        while time.monotonic() < end:
            msg = self._reply(rid)
            if msg is not None:
                if "error" in msg:
                    raise LibrarianError(f"{method}: {msg['error']}")
                return msg.get("result") or {}
            if self.proc.poll() is not None:
                raise LibrarianError(f"the librarian exited ({self.proc.poll()}) during {method}; "
                                     f"stderr: {self.stderr()}")
            time.sleep(0.05)
        raise LibrarianError(f"{method}: no answer in {timeout or self.timeout:g}s; stderr: {self.stderr()}")

    def call(self, tool, arguments, timeout=None):
        """The tool's TEXT. Raises LibrarianError on a refusal, read off the `ERROR:` prefix."""
        result = self._rpc("tools/call", {"name": tool, "arguments": arguments}, timeout=timeout)
        text = "\n".join(c.get("text", "") for c in (result.get("content") or []) if isinstance(c, dict))
        if is_refusal(text):
            raise LibrarianError(text.strip())
        if result.get("isError"):                      # belt: the flag is unreliable, not meaningless
            raise LibrarianError(text.strip() or f"{tool}: isError with no text")
        return text

    # ---- the two calls -------------------------------------------------------------------------
    def boot(self, project, timeout=BOOT_TIMEOUT_S):
        """Read EVERY part. Returns (sid, parts_read, full_text)."""
        text = self.call("boot", {"project": project}, timeout=timeout)
        sid = parse_sid(text)
        if not sid:
            raise LibrarianError(f"boot({project}) returned no '===== SESSION ID: s-… =====' line; "
                                 f"first 200 chars: {text[:200]!r}")
        parts, whole = 1, [text]
        m = PART_RE.search(text)
        total = int(m.group(2)) if m else 1
        while NEXT_PART_RE.search(text) and parts < min(total, MAX_PARTS):
            parts += 1
            text = self.call("boot", {"project": project, "sid": sid, "part": parts}, timeout=timeout)
            whole.append(text)
        if parts < total:
            raise LibrarianError(f"boot({project}) has {total} parts and only {parts} were read")
        return sid, parts, "\n".join(whole)

    def declare(self, **fields):
        return self.call("declare", {k: v for k, v in fields.items() if v not in (None, "")})


def find_entry():
    """The librarian's MCP entry, read read-only from the user config by spawn.find_wallaby()."""
    from .spawn import SpawnError, find_wallaby
    try:
        return find_wallaby()
    except SpawnError as e:
        raise LibrarianError(str(e)) from e


def seat_chair(chair, harness_id, arc, seat="CC", session="", what_for="", project="tsar",
               entry=None, librarian=None):
    """Boot a librarian for this chair and declare it. Returns the echo; raises LibrarianError.

    `harness_id` is the chair's Claude session id, which spawn passes as `--session-id`, so this can run
    as soon as the pane is up — before Claude has drawn a turn.
    """
    if not chair or not harness_id:
        raise LibrarianError(f"declare needs a chair and its harness id, got {chair!r} / {harness_id!r}")
    lib = librarian or Librarian(entry or find_entry())
    started = lib.proc is not None
    try:
        if not started:
            lib.start()
        sid, parts, _ = lib.boot(project)
        text = lib.declare(sid=sid, arc=arc, seat=seat, instance=chair, harness_id=harness_id,
                           session=session, what_for=what_for or f"room chair {chair}")
        return {"chair": chair, "sid": sid, "parts": parts, "declared": True, "text": text.strip()[:500]}
    finally:
        if librarian is None:
            lib.close()
