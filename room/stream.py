"""Wake C (oc#245): a Claude chair as a `claude -p` stream-json process the daemon owns, the third adapter beside the
pane (adapter.ClaudeAdapter, the rollback) and Codex's app-server. The room writes one JSON line to its stdin per turn;
it reads events from its stdout. Probed on 2.1.292 (_scratch probes, rooms 271609, 272401, 272558, 272677).

    StreamProc     one process: its pipes, its reader thread, its state, and the FIFO of messages sent and not yet started
    StreamAdapter  the adapter verbs over it; a ClaudeAdapter underneath, so the tile, transcript and spec are the pane's

THE RECEIPT. Each message the room sends is queued with the sha256 of its exact bytes. Claude Code runs one
UserPromptSubmit hook per submitted message, in order; room/hook_streamrx.py writes `ROOMRX <sha256 of the prompt>`
to stderr, and the stream's `hook_response` carries it back. A match to the head of the queue is that message's turn
start, by id and by bytes, duplicates included. One result may cover several messages, so a result is never a receipt.
No match in RECEIPT_ALERT_S is ONE alert (`stream_no_receipt`) and nothing else: this adapter never holds a wake, never
retypes one and never refuses the next (the wake-hold that froze chairs stays dead).
"""
import collections
import hashlib
import json
import os
import pathlib
import subprocess
import threading
import time

from . import adapter, prompts, spawn, stream_view
from .adapter import AdapterError, Unsupported, SUPPORTED, HOOK
from .hook_streamrx import INTERRUPTED, PREFIX      # the hook's two names: the receipt line and the interrupt flag file

RECEIPT_ALERT_S = 60.0                   # a sent message with no turn start this long is one alert
START_GRACE_S = 2.0                      # spawn waits this long to catch a process that dies at once (a bad flag)
STOP_GRACE_S = 5.0                       # stdin closed, then this long before the process tree is killed
STDERR_TAIL = 2000                       # bytes of stream.err an exit event carries
CREATION = 0x00000200 | 0x08000000       # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW: no console, no Ctrl-C from the daemon's


class StreamError(Exception):
    pass


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class StreamProc(dict):
    """One chair's process. Thread-safe: the reader thread and the room's calls share `lock`. `emit(event, text, **meta)`
    records a room event; it is called outside the lock.

    It IS a dict {key, generation, dir}, the same shape as a pane's runtime handle: everything that reads a seat's files
    by `handle["dir"]` (status.json for context and usage, the feed for Screen) reads this one unchanged. Identity, not
    contents, is what compares and hashes."""
    __hash__, __eq__, __ne__ = object.__hash__, object.__eq__, object.__ne__
    readonly_screen = True               # feed.keys refuses it: there is no pty behind the Screen

    def __init__(self, chair, generation, prepared, emit, clock=time.monotonic, popen=subprocess.Popen):
        super().__init__(key=spawn.key(chair, generation), generation=generation, dir=str(prepared["cdir"]))
        self.chair, self.generation, self.prepared, self.emit = chair, generation, prepared, emit
        self.view = stream_view.View(prepared["cdir"], prepared["session_id"])
        self.clock, self._popen = clock, popen
        self.lock = threading.Lock()
        self.proc, self.state, self.failure = None, "starting", None
        self.pending = collections.deque()       # {id, sha, sent, alerted}, oldest first
        self.seq = 0
        self.model = None                        # the model the stream's init reported
        self.last_result = None
        self.closing = False
        self.cdir = pathlib.Path(prepared["cdir"])

    # ---- lifecycle ---------------------------------------------------------------------------------------------
    def start(self):
        """Start the process and wait START_GRACE_S for an immediate exit. Raises StreamError with the stderr tail."""
        self.cdir.mkdir(parents=True, exist_ok=True)
        with open(self.cdir / "stream.err", "ab") as err:
            self.proc = self._popen(self.prepared["argv"], cwd=self.prepared["cwd"], env=self.prepared["env"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, creationflags=CREATION)
        threading.Thread(target=self._read, name=f"stream-{self.chair}", daemon=True).start()
        end = self.clock() + START_GRACE_S
        while self.clock() < end:
            if self.proc.poll() is not None:
                raise StreamError(f"claude exited at once with code {self.proc.returncode}: {self.stderr_tail()}")
            time.sleep(0.1)
        with self.lock:
            if self.state == "starting":
                self.state = "idle"             # -p stream-json takes stdin at once; there is no dialog to wait behind
        return self

    def stderr_tail(self):
        try:
            with open(self.cdir / "stream.err", "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - STDERR_TAIL))
                return fh.read().decode("utf-8", "replace").strip()
        except OSError:
            return ""

    @property
    def dead(self):
        return self.proc is None or self.proc.poll() is not None

    def stop(self):
        """Close stdin (a clean end), then kill the tree after STOP_GRACE_S. -> the return code, or None if it will not die."""
        self.closing = True
        try:
            self.proc.stdin.close()
            self.proc.wait(STOP_GRACE_S)
        except (OSError, subprocess.TimeoutExpired):
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
            try:
                self.proc.wait(STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                pass
        with self.lock:
            self.state = "gone"
        return self.proc.poll()

    # ---- driving it --------------------------------------------------------------------------------------------
    def send(self, text):
        """One user turn: queue it with its bytes' sha256, then write the line. -> {msg, sha256}. Raises StreamError."""
        line = json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"   # ASCII-escaped
        digest = sha(text)
        with self.lock:
            if self.dead or self.state == "gone":
                raise StreamError(f"{self.chair}: the claude process is not running")
            self.seq += 1
            item = {"id": f"m{self.seq}", "sha": digest, "sent": self.clock(), "alerted": False,
                    "join": prompts.digest(text)}       # the `inject` event's own digest, so a receipt joins its inject
            self.pending.append(item)
            prior, self.state = self.state, "busy"
            try:
                self.proc.stdin.write(line.encode("utf-8"))
                self.proc.stdin.flush()
            except OSError as e:
                self.pending.remove(item)
                self.state = prior
                raise StreamError(f"{self.chair}: stdin refused the turn: {e}") from e
        self.view.sent(text)
        return {"msg": item["id"], "sha256": digest}

    def interrupt(self):
        """Interrupt the running turn; the process stays up. The next prompt carries a one-line note (hook_streamrx)."""
        (self.cdir / INTERRUPTED).write_text("1", encoding="ascii")
        with self.lock:
            self.seq += 1
            req = {"type": "control_request", "request_id": f"int-{self.seq}", "request": {"subtype": "interrupt"}}
            try:
                self.proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
                self.proc.stdin.flush()
            except OSError as e:
                raise StreamError(f"{self.chair}: stdin refused the interrupt: {e}") from e
        return {"interrupted": True}

    def check_alerts(self):
        """One `stream_no_receipt` per message sent RECEIPT_ALERT_S ago with no turn start. An event only: nothing is held."""
        late = []
        with self.lock:
            now = self.clock()
            for item in self.pending:
                if not item["alerted"] and now - item["sent"] >= RECEIPT_ALERT_S:
                    item["alerted"] = True
                    late.append((item["id"], round(now - item["sent"])))
        for mid, age in late:
            self.emit("stream_no_receipt", f"{self.chair}: message {mid} has no turn start after {age}s (nothing is held)",
                      msg=mid, seconds=age)

    # ---- reading it --------------------------------------------------------------------------------------------
    def _read(self):
        for raw in self.proc.stdout:
            try:
                self._event(json.loads(raw.decode("utf-8", "replace")))
            except ValueError:
                continue
            except Exception as e:                 # noqa: BLE001 — a bad event never ends the reader, or the chair goes deaf
                self.emit("stream_event_error", f"{self.chair}: {type(e).__name__}: {e}")
        self._exited()

    def _event(self, e):
        kind, sub = e.get("type"), e.get("subtype")
        self.view.event(e)                  # the Screen feed and status.json: what the cockpit and the context readers see
        if kind == "system" and sub == "init":
            self.model = e.get("model") or self.model
        elif kind == "system" and sub == "hook_response" and e.get("hook_event") == "UserPromptSubmit":
            for ln in str(e.get("stderr") or "").splitlines():
                if ln.startswith(PREFIX):
                    self._receipt(ln[len(PREFIX):].strip())
        elif kind == "result":
            with self.lock:
                self.last_result = {k: e.get(k) for k in ("subtype", "is_error", "stop_reason", "usage", "modelUsage",
                                                          "total_cost_usd", "session_id")}
                if not self.dead and self.state != "gone":
                    self.state = "busy" if self.pending else "idle"     # a queued message's own turn is still coming

    def _receipt(self, digest):
        """A turn start for `digest`: the head of the queue's receipt, else a named anomaly. In order, duplicates included."""
        with self.lock:
            head = self.pending[0] if self.pending else None
            if head is not None and head["sha"] == digest:
                self.pending.popleft()
                got = ("stream_receipt", head["id"], round(self.clock() - head["sent"], 3), head["join"])
            elif head is None:
                got = ("stream_unsolicited_turn", None, None, None)
            else:
                skipped = [i["id"] for i in self.pending if i["sha"] == digest]
                got = ("stream_receipt_mismatch", head["id"], None, skipped[0] if skipped else None)
        event, mid, secs, later = got           # `later`: the digest to join, or the later message a mismatch matched
        if event == "stream_receipt":
            self.emit(event, f"{self.chair}: {mid} started a turn after {secs}s", msg=mid, seconds=secs, sha256=digest,
                      digest=later)
        elif event == "stream_unsolicited_turn":
            self.emit(event, f"{self.chair}: a turn started on a prompt the room did not send", sha256=digest)
        else:
            self.emit(event, f"{self.chair}: a turn started on bytes that are not the oldest sent message {mid}"
                      + (f" (they are {later}'s)" if later else ""), expected=mid, sha256=digest, later=later)

    def _exited(self):
        rc = self.proc.wait()
        with self.lock:
            was, self.state = self.state, "gone"
            unstarted = [i["id"] for i in self.pending]          # sent, never started a turn: the wake they carried re-sends
        self.view.show(f"{stream_view.RED}── process exited (rc {rc}) ──{stream_view.OFF}\n")
        if not self.closing and was != "gone":
            self.failure = f"claude exited (rc {rc})"
            self.emit("stream_exited", f"{self.chair}: {self.failure}: {self.stderr_tail()[-400:]}", rc=rc,
                      state_was=was, unstarted=unstarted)


class StreamAdapter(adapter.ClaudeAdapter):
    """The vendor seam over a StreamProc. It inherits the pane adapter's spec, tile reader and transcript path (the chair
    is the same Claude Code, with the same JSONL), and replaces everything that touched the shim."""
    lane, host = "H", "stream"
    TYPED_MAX = None                    # a stream message is not typed into a pane, so the pane's burst bound does not apply
    resumes_at_boot = True              # the process dies with the daemon that owns its stdin; the session does not

    def __init__(self, chair, emit=None, popen=subprocess.Popen, **kw):
        super().__init__(chair, **kw)
        self._emit, self._popen = emit or (lambda *a, **k: None), popen
        self.launch = kw.get("launch") or spawn.stream_launch

    def capabilities(self):
        return {"spawn": SUPPORTED, "stop": SUPPORTED, "deliver": SUPPORTED, "nudge": HOOK, "interrupt": SUPPORTED,
                "observe": SUPPORTED, "state": SUPPORTED, "usage": SUPPORTED, "approvals": SUPPORTED}

    def handle_of(self, row):
        return None                     # a process does not outlive the daemon that owns its pipes

    def spawn(self, req):
        spec = self._spec(req)
        spec["stream"] = True
        try:
            prepared = self.launch(spec)
        except spawn.SpawnError as e:
            raise AdapterError(e.detail, e.echo, 502 if e.echo else 400) from e      # the pane's mapping
        key = spawn.key(req.chair, req.generation)
        proc = StreamProc(req.chair, req.generation, prepared,
                          lambda event, text, **meta: self._emit(req.chair, event, text, generation=req.generation, **meta),
                          popen=self._popen)
        try:
            proc.start()
        except (StreamError, OSError) as e:
            if proc.proc is not None and not proc.dead:
                proc.stop()
            raise AdapterError(f"{key}: {e}", prepared["echo"]) from e
        return dict(prepared["echo"], pid=proc.proc.pid), proc

    def _live(self, handle):
        if handle is None or handle.dead:
            raise AdapterError(f"{self.chair} has no live stream process in this daemon")
        return handle

    def deliver(self, handle, text):
        try:
            return self._live(handle).send(text)
        except StreamError as e:
            raise AdapterError(str(e)) from e

    def interrupt(self, handle):
        try:
            return self._live(handle).interrupt()
        except StreamError as e:
            raise AdapterError(str(e)) from e

    def stop(self, handle, others=()):
        """Stop this occupant's process and prove it exited. Another occupant's process is its own, never touched."""
        h = self._live(handle)
        rc = h.stop()
        if not h.dead:
            raise AdapterError(f"{self.chair}: the claude process (pid {h.proc.pid}) did not exit")
        return {"stopped": h.prepared["session_id"], "pid": h.proc.pid, "rc": rc}

    def exited(self, handle):
        return handle is not None and handle.proc is not None and handle.proc.poll() is not None

    def retire(self, handle):
        raise Unsupported(f"{self.chair}: a stream chair has no pane to keep as scrollback")

    def state(self, handle):
        if handle is None:
            return None
        if handle.dead:
            return "gone"
        handle.check_alerts()
        return handle.state

    def usage(self, handle):
        return handle.last_result if handle is not None else None

    def approvals(self):
        return "hook"
