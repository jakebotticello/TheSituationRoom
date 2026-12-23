"""The activity stream (oc room:5088, owner room:5082): what each room chair shows in its terminal, live, so the owner can catch
a wrong direction mid-turn and stop it.

    a = Activity(store, adapters, on_turn_end)
    a.pass_()                                   the tailer's poll: every seated Claude chair's transcript, new lines only
    a.codex(chair, method, params, generation)  a Codex app-server's notification (it pushes; nothing is tailed)
    a.since(cursor, chair=None)                 -> {boot_id, cursor, ring, items}: GET /api/activity

Each item is {id, chair, generation, turn, ts, kind: text|tool|result, body}. Thinking is never shown. It is NOT the room
log: nothing here is recorded, so nothing here is anybody's mail or wakes a chair. It is held in a ring of RING items
per chair, in memory: a restart starts the rings over from the tail of each transcript (PRIME_BYTES). `turn` counts the
whole session's prompts: the ring reads only the tail, and count_prompts counts every line before it.

When a turn ends (a Claude transcript's `turn_duration` line, a Codex `turn/completed`), `on_turn_end(chair, generation,
turn, text)` is called with the turn's LAST text block, or not at all when the turn had no text. What a transcript
already held when the tailer began looking at it (a boot, a resume) fills the ring and never calls on_turn_end.
"""
import collections
import json
import os
import threading
import time

from . import clock, db, relay
from .transcript import clip

RING = 300                     # items kept per chair (oc room:5100: "a few hundred per chair is fine")
PRIME_BYTES = 256 * 1024       # how much of a transcript's tail a fresh daemon reads to fill a ring
READ_MAX = 4 * 1024 * 1024     # the most one pass reads from one transcript; the rest waits for the next pass
ARG_CHARS = 120                # a tool call's one-line argument summary
RESULT_CHARS = 120             # a tool result's first characters
TEXT_CHARS = 20000             # a text block is shown in full, up to this
KINDS = ("text", "tool", "result")
# A user line the CLI writes itself, never a prompt: an interrupt marker, a local command and its output.
SYNTHETIC = ("[Request interrupted by user", "<command-name>", "<command-message>", "<local-command-")
USER_MARK = b'"user"'            # a cheap pre-filter only: every line that has it is parsed and judged by is_prompt


def is_prompt(d):
    """A user prompt: a room wake or typed input, which starts a turn (oc room:4945). A tool result, a meta line, a
    compaction summary, a subagent's line and the CLI's own synthetic lines are not."""
    if d.get("type") != "user" or d.get("isMeta") or d.get("isCompactSummary") or d.get("isSidechain"):
        return False
    content = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
    if isinstance(content, str):
        said = content
    elif isinstance(content, list):
        texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        if not texts:
            return False                          # tool results only
        said = " ".join(texts)
    else:
        return False
    return not said.lstrip().startswith(SYNTHETIC)


def count_prompts(path, upto):
    """The prompts in `path` on every line that starts before byte `upto`: the turns a tail that begins there has
    not read. Only lines carrying a user type are parsed."""
    n, rest = 0, b""
    with open(path, "rb") as fh:
        left = upto
        while left > 0:
            chunk = fh.read(min(left, 1 << 20))
            if not chunk:
                break
            left -= len(chunk)
            lines = (rest + chunk).split(b"\n")
            rest = lines.pop()
            n += sum(_prompt_line(ln) for ln in lines)
        if rest:                                  # the line that straddles `upto`: the tail skips it, so count it here
            rest += fh.readline()
            n += _prompt_line(rest)
    return n


def _prompt_line(raw):
    if USER_MARK not in raw:
        return 0
    try:
        return 1 if is_prompt(json.loads(raw.decode("utf-8", "replace"))) else 0
    except ValueError:
        return 0


def arg_summary(name, args):
    """One line naming what a tool call does: the field that says it (command, path, pattern, url), else its JSON."""
    a = args if isinstance(args, dict) else {}
    for k in ("command", "file_path", "notebook_path", "path", "pattern", "url", "query", "description", "prompt"):
        if isinstance(a.get(k), str) and a[k].strip():
            return clip(a[k], ARG_CHARS)
    return clip(json.dumps(a, ensure_ascii=False), ARG_CHARS) if a else ""


def result_line(ok, text):
    text = clip(text or "", RESULT_CHARS)
    return ("ok" if ok else "error") + (f": {text}" if text else "")


def final_responses(log, store, arc, holders):
    """The on_turn_end the daemon uses (oc room:5088 §2): a conversation owner (`holders()` names them at each call)
    has its turn's last text posted to the owner's Conversation as a real log event, kind say with meta.auto. Every other
    chair's final text stays in the activity stream only. A turn with no text never reaches here."""
    def post(chair, generation, turn, text):
        if chair not in set(holders()) or not (text or "").strip():
            return None
        return db.record(log, store, frm=chair, to=["jake"], kind="say",
                         arc=arc(chair) if callable(arc) else arc, body=text,
                         meta={"auto": True, "event": "final_response", "generation": generation, "turn": turn})
    return post


def annotate(rows, act, turn_of):
    """Each roster row's `turn` (oc room:4945): a room chair's from the activity stream (its live session's prompts), a
    seat outside the room from `turn_of(session_id)` (lifecycle's turnstate reader), else None. -> rows, in place."""
    for r in rows:
        if r.get("origin") == "room":
            # This row's own session and generation, never the chair's name alone (room:5638: the handoff race)
            r["turn"] = (act.turn(r.get("chair"), r.get("session_id"), r.get("generation"))
                         if act is not None and r.get("session_id") else None)
        else:
            r["turn"] = turn_of(r["session_id"]) if r.get("session_id") and r.get("vendor") == "claude" else None
    return rows


def _result_text(content):
    if isinstance(content, list):
        return " ".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
    return content if isinstance(content, str) else ""


def _no_turn_yet(row, last):
    """True when this row's session has neither read nor acted: no good read of its own (`last` is the chair's
    (session_id, ...) at its last good read), and no chair event since it spawned. The roster's last_active_at is the
    CHAIR's newest event, so a successor inherits its predecessor's; only one at or after spawned_at is its own. An
    unreadable stamp on either side cannot tell, so it stays loud."""
    if last and last[0] == row.get("session_id"):
        return False
    if not row.get("last_active_at"):
        return True
    seen = clock.epoch(row["last_active_at"])
    born = clock.epoch(relay.written_at_utc(row.get("spawned_at")) or "")
    return seen is not None and born is not None and seen < born


class _Tail:
    """One chair's transcript: where the reader is, the turn it is in, and where it began looking. What was already in
    the file then (`quiet_until`) fills the ring but never posts a turn's end: a restart or a resume re-reads a tail, and
    must not re-post what was said before it looked."""

    def __init__(self, path, offset, quiet_until, session_id=None):
        self.path, self.offset, self.partial, self.quiet_until = path, offset, b"", quiet_until
        self.session_id = session_id             # whose count this is: turn() never hands it to another session
        self.turn, self.last_text = 0, None


class Activity:
    def __init__(self, store, adapters, on_turn_end=None, ring=RING, on_turn_time=None):
        self.store, self.adapters = store, adapters or {}
        self.on_turn_end = on_turn_end or (lambda chair, generation, turn, text: None)
        # P54-3c: every finished turn's elapsed time, text or not, a conversation holder or not (the Agent Hours card's Claude
        # source). `ts`, `uuid` and `session_id` are the transcript line's own: the turn's identity, for a backfill to dedupe on.
        self.on_turn_time = on_turn_time or (lambda chair, generation, turn, duration_ms, ts, uuid, session_id: None)
        self.ring = ring
        self._lock = threading.Lock()
        self._rings = {}            # chair -> deque of items
        self._tails = {}            # chair -> _Tail for the Claude transcript it reads now
        self._last = {}             # chair -> (session_id, turn, epoch) at its last good read: the OC cap's (oc g61)
        self._codex = {}            # chair -> {"turn", "last_text"}
        self._newest = {}           # chair -> epoch of its newest item: the line's own stamp, else when it arrived (Codex)
        self._seq = 0

    # ---- the stream ---------------------------------------------------------------------------------
    def _emit(self, chair, generation, turn, ts, kind, body):
        with self._lock:
            self._seq += 1
            item = {"id": self._seq, "chair": chair, "generation": generation, "turn": turn, "ts": ts, "kind": kind,
                    "body": body}
            self._rings.setdefault(chair, collections.deque(maxlen=self.ring)).append(item)
            at = clock.epoch(ts) if ts else time.time()
            if at is not None and at > self._newest.get(chair, 0):
                self._newest[chair] = at
        self.store.publish("activity", item)
        return item

    def since(self, cursor=0, chair=None):
        """Items after `cursor`, oldest first. A cursor from before a restart is void: `boot_id` says so."""
        with self._lock:
            rings = [self._rings.get(chair, ())] if chair else list(self._rings.values())
            items = sorted((i for r in rings for i in r if i["id"] > cursor), key=lambda i: i["id"])
            head = self._seq
        return {"boot_id": self.store.boot_id, "cursor": items[-1]["id"] if items else head, "ring": self.ring,
                "items": items}

    def last_at(self, chair):
        """Epoch of the chair's newest item (text, tool or result: a real turn at work), or None. The silence alarm's turn
        signal (oc#33): a chair deep in a long build posts nothing, but its transcript moves."""
        with self._lock:
            return self._newest.get(chair)

    def turn(self, chair, session_id=None, generation=None):
        """The chair's current turn (oc room:4945): the prompts in its live session so far, from 1. None when unknown:
        no session this daemon is reading, no prompt yet, or a count that belongs to ANOTHER occupant. Never 0 and never a
        guess.

        The count is only ever handed to the session (a Claude tail) or the generation (a Codex thread) it was counted
        for, because right after a handoff the roster can pair the new occupant with the old tail for a pass; the caller
        names it, or the chair's current roster row does. Until the tailer has read the new occupant, its turn is None,
        and lifecycle never fires on None."""
        if session_id is None and generation is None:
            session_id, generation = self._current(chair)
        with self._lock:
            tail, st = self._tails.get(chair), self._codex.get(chair)
        if tail is not None:
            n = tail.turn if session_id is not None and tail.session_id == session_id else None
        elif st is not None:
            n = st.get("turn") if generation is not None and st.get("generation") == generation else None
        else:
            n = None
        return n if isinstance(n, int) and n > 0 else None

    def last_read(self, chair):
        """(session_id, turn, seconds since) at the chair's last GOOD transcript read, or None when it never had one: the
        OC cap's input (oc g61 room:43560). Kept when a roster pass drops the chair's tail, so a brief gap reads as a
        known turn a few seconds old, never as unknown; only a read older than the cap's stale limit is distrusted."""
        with self._lock:
            last = self._last.get(chair)
        return None if last is None else (last[0], last[1], time.time() - last[2])

    def _current(self, chair):
        """(session_id, generation) of the chair's room row in the roster now, or (None, None)."""
        with self.store.lock:
            row = next((r for r in self.store.roster if r.get("origin") == "room" and r.get("chair") == chair), None)
        return (row.get("session_id"), row.get("generation")) if row else (None, None)

    # ---- Claude: the transcript, tailed -------------------------------------------------------------
    def pass_(self):
        """One poll over every seated Claude chair. A transcript that cannot be read is a room error naming the chair,
        never an empty stream: the whole pass raises after the others are read, and the poller records it. The one
        exception is a chair that has not had its first turn, whose transcript does not exist yet."""
        with self.store.lock:
            rows = [dict(r) for r in self.store.roster]
        failures, seen = [], set()
        for row in rows:
            chair = row.get("chair")
            a = self.adapters.get(chair)
            if row.get("origin") != "room" or getattr(a, "vendor", None) != "claude" or not row.get("session_id") \
                    or row.get("state") in (None, "vacant", "gone", "detached"):
                continue
            seen.add(chair)
            try:
                self._read(chair, row, a.transcript_of(row, self.store))
                tail = self._tails[chair]
                with self._lock:
                    self._last[chair] = (tail.session_id, tail.turn, time.time())   # a good read, grown or not
            except Exception as e:           # noqa: BLE001 — named below, per chair
                # A seat has no transcript until its first prompt (oc#231): that is "no turns yet", not a dark stream. Only a
                # session with no good read of its own and no activity since it spawned gets it; a file that goes missing
                # after a turn stays loud.
                if isinstance(e, FileNotFoundError) and _no_turn_yet(row, self._last.get(chair)):
                    continue
                failures.append(f"{chair}: {type(e).__name__}: {e}")
        with self._lock:
            for chair in set(self._tails) - seen:
                del self._tails[chair]       # vacated: its next occupant's transcript gets a tail of its own
        if failures:
            raise RuntimeError("activity: cannot read " + "; ".join(failures))

    def _read(self, chair, row, path):
        tail = self._tails.get(chair)
        size = os.stat(path).st_size             # FileNotFoundError is the loud failure: this chair's stream is dark
        if tail is None or tail.path != path or size < tail.offset:
            # Whenever it starts looking (a boot, a new or resumed occupant, a replaced file): the last PRIME_BYTES fill
            # the ring, quietly, and only what is written after that can post a turn's end.
            start = max(0, size - PRIME_BYTES)
            tail = _Tail(path, start, size, row.get("session_id"))
            if start:
                # count_prompts takes every line that starts BEFORE `start`, so the tail takes every line that starts AT
                # or after it: it drops a partial first line only when `start` really is mid-line (Fable F5).
                with open(path, "rb") as fh:
                    fh.seek(start - 1)
                    if fh.read(1) != b"\n":
                        tail.partial = None      # mid-line: drop up to the first newline
                tail.turn = count_prompts(path, start)       # the turn number is the whole session's, not the tail's
            self._tails[chair] = tail
        if size == tail.offset:
            return
        with open(path, "rb") as fh:
            fh.seek(tail.offset)
            chunk = fh.read(min(size - tail.offset, READ_MAX))
        at = tail.offset                         # the file offset `chunk` starts at
        tail.offset += len(chunk)
        if tail.partial is None:
            cut = chunk.find(b"\n")
            if cut < 0:
                return                           # still inside the first, partial line
            chunk, at, tail.partial = chunk[cut + 1:], at + cut + 1, b""
        at -= len(tail.partial)
        pieces = (tail.partial + chunk).split(b"\n")
        tail.partial = pieces.pop()
        generation = row.get("generation")      # the field _current reads: a seated room row always carries it
        for raw in pieces:
            at += len(raw) + 1                   # the offset just past this line
            if raw.strip():
                try:
                    d = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                self._line(chair, generation, tail, d, live=at > tail.quiet_until)

    def _line(self, chair, generation, tail, d, live=True):
        if d.get("isSidechain"):
            return                                # a subagent's own conversation, not the chair's terminal
        t, ts = d.get("type"), d.get("timestamp")
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        content = msg.get("content")
        if t == "system" and d.get("subtype") == "turn_duration":
            text, tail.last_text = tail.last_text, None
            if live and "durationMs" in d:
                self.on_turn_time(chair, generation, tail.turn, d["durationMs"], ts, d.get("uuid"), tail.session_id)
            if text and live:
                self.on_turn_end(chair, generation, tail.turn, text)
            return
        if t == "user":
            if is_prompt(d):
                tail.turn += 1                    # a prompt starts a turn
                tail.last_text = None
                return
            for b in content if isinstance(content, list) else ():
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    self._emit(chair, generation, tail.turn, ts, "result",
                               result_line(not b.get("is_error"), _result_text(b.get("content"))))
            return
        if t == "assistant" and isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and (b.get("text") or "").strip():
                    tail.last_text = b["text"]
                    self._emit(chair, generation, tail.turn, ts, "text", b["text"][:TEXT_CHARS])
                elif b.get("type") == "tool_use":
                    name = b.get("name") or "?"
                    self._emit(chair, generation, tail.turn, ts, "tool",
                               f"{name} {arg_summary(name, b.get('input'))}".strip())

    # ---- Codex: the app-server's own notifications --------------------------------------------------
    def codex(self, chair, method, params, generation=None):
        """A Codex chair's finished items and turn boundaries, as the daemon receives them (codex_event)."""
        st = self._codex.get(chair)
        if st is None or st.get("generation") != generation:
            st = self._codex[chair] = {"turn": 0, "last_text": None, "generation": generation}   # a new occupant: from 0
        if method == "turn/started":
            st["turn"] += 1
            st["last_text"] = None
            return
        if method == "turn/completed":
            text, st["last_text"] = st["last_text"], None
            if text:
                self.on_turn_end(chair, generation, st["turn"], text)
            return
        if method != "item/completed":
            return
        item, ts = params.get("item") or {}, None
        kind, turn = item.get("type"), st["turn"]
        ok = item.get("status") in (None, "completed") and item.get("exitCode") in (None, 0)
        if kind == "agentMessage" and (item.get("text") or "").strip():
            st["last_text"] = item["text"]
            self._emit(chair, generation, turn, ts, "text", item["text"][:TEXT_CHARS])
        elif kind == "commandExecution":
            self._emit(chair, generation, turn, ts, "tool", f"Shell {clip(item.get('command') or '', ARG_CHARS)}")
            self._emit(chair, generation, turn, ts, "result", result_line(ok, item.get("aggregatedOutput")))
        elif kind == "fileChange":
            paths = [c.get("path", "") for c in item.get("changes") or [] if isinstance(c, dict)]
            self._emit(chair, generation, turn, ts, "tool", f"Edit {clip(', '.join(paths), ARG_CHARS)}")
            self._emit(chair, generation, turn, ts, "result", result_line(ok, item.get("status")))
        elif kind == "mcpToolCall":
            name = f"{item.get('server', '')}.{item.get('tool', '')}".strip(".")
            self._emit(chair, generation, turn, ts, "tool", f"{name} {arg_summary(name, item.get('arguments'))}".strip())
            self._emit(chair, generation, turn, ts, "result", result_line(ok and not item.get("error"), item.get("status")))
