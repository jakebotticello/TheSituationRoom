"""The owner's words that reach an OC pane without the cockpit (oc#96 slice 2).

Remote Control from his phone and the pane's own keyboard type straight into a Claude OC's session, so the room never
saw them: in g58, 5 of the owner's 9 phone prompts exist only as the transcript's queue rows, absorbed mid-turn.
This tails each current Claude OC occupant's transcript, takes every input the model got from the session's first
injection on, subtracts the ones the room typed (occupancy's `inject` events, by digest), and files the rest as the owner's.
An input from before that first injection is skipped, not filed: the session was running before the room recorded what
it typed (a daemon from before this module), so its wakes there have no inject to subtract and would read as the owner's.
A session the room spawns starts with its ignition, an injection, so nothing of its own is ever skipped.

    Tailer(log, store, arc, typing).pass_(sessions)   one bridge pass over [(chair, session_id, transcript path)]
    oc_sessions(occ)                                  those sessions: the current Claude occupant of each OC chair
    digest(text) / normal(text)                       what an inject records, and what an input is matched by

What the transcript holds (live transcripts, 9-26): a prompt is a `type: user` record with a promptSource (typed |
queued | sdk) that is not `isMeta` (a skill load, an image note). Its content is a string, or a list of blocks: the text
blocks are joined, and an image is IMAGE, so an image-only prompt is still filed. A queued input is an `enqueue` row
carrying its content, then a `dequeue` (no content) and a `queued` prompt, or a `remove` with reason absorbed_mid_turn
and no prompt at all; any other remove reason took the text back out, unsent. A long burst lands inside one
`<pasted_content id=…>` wrapper, so both sides are canonicalized.

A peer Claude session's cross-session message reaches the pane the same way and is not the owner (oc#288): peer() tells it apart
by the transcript's own provenance, `origin.kind`, and only for a row with none by its complete outer
`<cross-session-message ...>` envelope. It is filed as a system line naming the sender, never as the owner's.
Filed: frm "jake" to the chair, kind say, meta {event: vendor_prompt, key, absorbed}, which the ledger and the
Conversation pane take unchanged and the chair's inbox never serves (desk.delivered_elsewhere: it came through the
pane).
An input that matches an injection whose delivery failed, or whose outcome is unknown, is quarantined: a system line,
attribution unknown, never subtracted and never the owner's. Idempotent by the key: a restart, or a replaced transcript
rescanned from 0, files nothing twice.
"""
import hashlib
import json
import os
import re

from . import config, db, projections, roles, roomconfig, transcript
from .clock import epoch as _epoch

EVENT = "vendor_prompt"
ABSORBED = "absorbed_mid_turn"
PEER_OPEN = "<cross-session-message"
IMAGE = "[image]"                  # an image block of a prompt, in the filed text
WINDOW_S = config.PROMPT_WINDOW_S
_WRAP = re.compile(r'\A\s*<pasted_content id="([^"\n]*)">\n(.*)\n</pasted_content id="\1">\s*\Z', re.S)


def normal(text):
    """`text` with ONE complete outer pasted_content wrapper removed, if it has one whose close tag carries the same
    id and whose body holds no second close of it (never an embedded or unmatched tag), then stripped. The inject
    payload and the transcript's content both go through this, so a pasted ignition digests like the line the room
    typed."""
    m = _WRAP.match(text)
    if m and f'</pasted_content id="{m.group(1)}">' not in m.group(2):
        text = m.group(2)
    return text.strip()


_ENVELOPE = re.compile(r'\A' + PEER_OPEN + r'((?: [A-Za-z-]+="[^"\n]*")*)>\n(.*)\n</cross-session-message>\Z', re.S)
_ATTR = re.compile(r' ([A-Za-z-]+)="([^"\n]*)"')
_CLOSE = "</cross-session-message>"


def peer(text, origin=None):
    """Is this input a peer session's message? `text` is already normal(): the caller normalizes once, so a doubly wrapped
    paste is not unwrapped twice into an envelope. -> None (the owner's, or not a peer), else {"attribution": "peer" | "unknown",
    "name", "from", "mode", "body", "attrs"}. `origin` is the transcript record's own provenance and outranks the text: kind
    "peer" is a peer, any other kind (a human quoting a whole envelope) is not. A row with no provenance (a queue row, a legacy
    record) is a peer only by a COMPLETE outer envelope, once normalized, never a substring; one that opens the tag and does
    not parse is "unknown", which is still never the owner's. The envelope's attributes are kept whole (`attrs`, hop-chain
    included): the sender's name is reported metadata, not an authenticated chair."""
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if kind not in (None, "peer"):
        return None
    t = text
    m = _ENVELOPE.match(t)
    if m and _CLOSE in m.group(2):
        m = None                   # a second close tag: not one envelope
    attrs = dict(_ATTR.findall(m.group(1))) if m else {}
    if kind == "peer":
        return {"attribution": "peer", "name": origin.get("name") or attrs.get("from-name", ""),
                "from": origin.get("from") or attrs.get("from", ""), "mode": origin.get("fromMode") or attrs.get("from-mode", ""),
                "body": origin.get("body") or (m.group(2) if m else t), "attrs": attrs}
    if m:
        return {"attribution": "peer", "name": attrs.get("from-name", ""), "from": attrs.get("from", ""),
                "mode": attrs.get("from-mode", ""), "body": m.group(2), "attrs": attrs}
    if t.startswith(PEER_OPEN):
        return {"attribution": "unknown", "name": "", "from": "", "mode": "", "body": t, "attrs": {}}
    return None


def digest(text):
    return hashlib.sha256(normal(text).encode("utf-8")).hexdigest()


def _text(content):
    """A prompt's content as one string: itself, or a list's text blocks joined, each image as IMAGE. None otherwise."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts = [b.get("text", "") if b.get("type") == "text" else IMAGE
             for b in content if isinstance(b, dict) and b.get("type") in ("text", "image")]
    return "\n".join(parts) if parts else None


def oc_sessions(occ):
    """(chair, session_id, transcript path) for each current Claude conversation owner."""
    cfg = roomconfig.current()
    holders = dict.fromkeys(h for role in roles.with_behavior("owns_conversation") for h in cfg.holders(role, "*"))
    for chair in holders:
        ref, a = occ.ref(chair), occ.adapters.get(chair)
        if ref is None or not ref.session_id or getattr(a, "vendor", None) != "claude":
            continue
        cwd = (occ.seating.last(chair) or {}).get("workspace") or occ.seating.workspace(chair)
        yield chair, ref.session_id, transcript.transcript_path(cwd, ref.session_id)


class _Session:
    """One transcript's reading: the bytes read so far (`offset`), the unfinished last line held back in `partial` until
    its newline comes, and the inputs not yet judged."""

    def __init__(self, ino=None):
        self.offset, self.partial, self.ino = 0, b"", ino
        self.waiting = []          # enqueues not yet prompted or removed, oldest first
        self.ready = []            # inputs in transcript order, not yet judged
        self.used = set()          # the inject ids an input of this session has paired with
        self.seen = {}             # (ts, digest) -> enqueues with both: the rare repeat's key suffix

    def take_waiting(self, dg):
        """The oldest waiting enqueue with this digest, removed: one enqueue pairs with one prompt or remove."""
        i = next((i for i, q in enumerate(self.waiting) if q["digest"] == dg), None)
        return None if i is None else self.waiting.pop(i)


def _input(key, ts, text, dg, absorbed=False, origin=None):
    return {"key": key, "ts": ts, "t": _epoch(ts), "text": text, "digest": dg, "absorbed": absorbed, "origin": origin}


def prompt_seen(path, offset, sha):
    """Did the transcript at `path` record, past byte `offset`, an input whose digest is `sha` (any input when `sha` is
    None: stacked unsubmitted wakes submit as one combined prompt)? The proof a typed turn was submitted (oc#270).
    Whole lines only; an unreadable or missing file is False."""
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            got = fh.read()
    except OSError:
        return False
    s = _Session()
    for raw in got.split(b"\n")[:-1]:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict):
            Tailer._take(s, "", d)
    return any(sha is None or i["digest"] == sha for i in s.ready)


def activity_seen(path, offset):
    """Did the transcript at `path` record, past byte `offset`, an `assistant` line or a queue-operation `enqueue`? A chair
    producing either is mid-turn, so a wake typed while its status read idle was queued, not stuck in the box (G11).
    Whole lines only; an unreadable or missing file is False."""
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            got = fh.read()
    except OSError:
        return False
    for raw in got.split(b"\n")[:-1]:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if _is_activity(d):
            return True
    return False


def _is_activity(d):
    return isinstance(d, dict) and (d.get("type") == "assistant"
                                    or (d.get("type") == "queue-operation" and d.get("operation") == "enqueue"))


def witness_snapshot(path, offset):
    """G11 diagnostic: ONE read of the transcript past byte `offset`, summarised without any record content. Taken at alarm time,
    so it is a snapshot, not the earlier judgment: a line that arrived since the last check shows here. Counts come from the same
    rules as prompt_seen (Tailer._take) and activity_seen (_is_activity). A field that could not be read is None, never 0.
    `path_digest` compares path identity across roots without naming the path. `read` is "ok", "missing" (no such file: not proof the path is wrong) or "error" (any other OSError, no text kept).
    Hypotheses it can support, not classifications: size_now < offset (a replaced file or a bad offset); partial_tail > 0 (an
    unfinished last line, not that earlier whole lines were unreadable); inputs 0 with prompt_seen False (nothing counted yet)."""
    out = {"path_slug": os.path.basename(os.path.dirname(path)), "path_digest": hashlib.sha256(os.fsencode(path)).hexdigest()[:16],
           "offset": offset, "read": "ok", "size_now": None, "bytes_sampled": None, "partial_tail": None, "inputs": None,
           "assistant": None, "enqueue": None, "first_input_ts": None, "prompt_seen": None, "activity_seen": None}
    try:
        with open(path, "rb") as fh:
            out["size_now"] = os.fstat(fh.fileno()).st_size
            fh.seek(offset)
            got = fh.read()
    except FileNotFoundError:
        out["read"] = "missing"
        return out
    except OSError:
        out["read"] = "error"
        return out
    *whole, tail = got.split(b"\n")
    s, assistant, enqueue = _Session(), 0, 0
    for raw in whole:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict):
            Tailer._take(s, "", d)
            assistant += d.get("type") == "assistant"
            enqueue += d.get("type") == "queue-operation" and d.get("operation") == "enqueue"
    out.update(bytes_sampled=len(got), partial_tail=len(tail), inputs=len(s.ready), assistant=assistant, enqueue=enqueue,
               first_input_ts=s.ready[0]["ts"] if s.ready else None, prompt_seen=bool(s.ready), activity_seen=bool(assistant or enqueue))
    return out


class Tailer:
    def __init__(self, log, store, arc, typing=frozenset):
        self.log, self.store, self.arc = log, store, arc
        self.typing = typing       # -> the inject ids whose delivery has not returned (Occupancy.typing)
        self._sessions = {}        # (chair, session_id, path) -> _Session, in memory: a restart rescans from 0

    def pass_(self, sessions):
        for chair, sid, path in sessions:
            injects = self._injects(sid)
            if not injects:
                continue           # the room typed nothing into it yet: "unmatched = the owner" has no floor to stand on
            s = self._sessions.setdefault((chair, sid, path), _Session())
            self._read(s, sid, path)
            self._judge(chair, sid, s, injects)

    # ---- reading ---------------------------------------------------------------------------------------------------
    def _read(self, s, sid, path):
        """Whole lines only: a partial last line waits for its newline. A file that shrank or was replaced is rescanned
        from 0 with a fresh session; the keys already filed stop a double."""
        try:
            st = os.stat(path)
        except OSError:
            return
        if st.st_size < s.offset or (s.ino is not None and st.st_ino != s.ino):
            s.__init__(st.st_ino)
        s.ino = st.st_ino
        if st.st_size == s.offset:
            return
        with open(path, "rb") as fh:
            fh.seek(s.offset)
            got = fh.read()
        s.offset += len(got)
        *lines, s.partial = (s.partial + got).split(b"\n")
        for raw in lines:
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if isinstance(d, dict):
                self._take(s, sid, d)

    @staticmethod
    def _take(s, sid, d):
        """One transcript record -> the inputs it completes, onto s.ready (see the module doc for the shapes)."""
        ts = d.get("timestamp")
        if d.get("type") == "queue-operation":
            text = d.get("content")
            if not isinstance(text, str):
                return             # a dequeue: its prompt record carries the text
            dg = digest(text)
            if d.get("operation") == "enqueue":
                n = s.seen[(ts, dg)] = s.seen.get((ts, dg), 0) + 1
                s.waiting.append(_input(f"{sid}:enqueue:{ts}:{dg[:16]}" + (f":{n}" if n > 1 else ""), ts, text, dg))
            elif d.get("operation") == "remove":
                q = s.take_waiting(dg)
                if q is not None and d.get("reason") == ABSORBED:
                    s.ready.append(dict(q, absorbed=True))
            return
        text = _text(d["message"].get("content")) if isinstance(d.get("message"), dict) else None
        if d.get("type") != "user" or not d.get("promptSource") or d.get("isMeta") or text is None:
            return                 # a tool result, a summary, an attachment, a skill load: not an input
        dg = digest(text)
        if (d.get("origin") or {}).get("kind") == "task-notification" or d.get("turnOrigin") == "task_notification":
            s.take_waiting(dg)      # Claude may enqueue the notification before recording its system prompt
            return
        origin = d.get("origin") if isinstance(d.get("origin"), dict) else None
        if origin is None and d.get("turnOrigin") == "peer":
            origin = {"kind": "peer"}
        q = s.take_waiting(dg) if d.get("promptSource") == "queued" else None
        s.ready.append(dict(q, origin=origin) if q is not None else _input(f"{sid}:prompt:{d.get('uuid')}", ts, text, dg, origin=origin))

    # ---- judging ---------------------------------------------------------------------------------------------------
    def _injects(self, sid):
        """This session's injections in inj order, each with its outcome: ok | error | None (no inject_done)."""
        with self.store.lock:
            done = projections.fold(self.store, "inject_done", ("event", "inject_done"), projections._InjectDone).outcome
            mine = list(projections.fold(self.store, "inject", ("event", "inject"), projections._Injects).by_session.get(sid, ()))
            out = [{"id": i, "row": row, "t": _epoch(ts), "sha": sha, "outcome": done.get(i)} for i, row, ts, sha in mine]
        return sorted(out, key=lambda j: j["row"])

    def _judge(self, chair, sid, s, injects):
        """INGRESS LIST. "Unmatched = the owner" stands only because these are every way text reaches a
        Claude pane; a new way in must be added here, and recorded as an inject if the room is the one typing:
          · adapter.deliver, called ONLY from occupancy._type, for occupancy.deliver (the Waker's wakes) and ignite
          · cockpit say/order (server.py /api/say) records a jake event and never types into the pane
          · /keys (server.py) is the owner's raw keyboard in the cockpit; interrupt sends Esc, never a prompt
          · Remote Control and the pane's physical keyboard are the owner
          · another Claude session's cross-session message is NOT the owner: peer() sorts it before the filing below
        Each input takes the oldest unused injection of the same session with its digest, typed at most WINDOW_S before
        the input (FIFO, one to one, so identical wakes pair off instead of blurring). One still being typed holds this
        input and every later one until the next pass."""
        floor, typing = injects[0]["t"] or 0, self.typing()
        while s.ready:
            inp = s.ready[0]
            if inp["t"] is None or inp["t"] < floor:
                s.ready.pop(0)
                continue
            j = next((j for j in injects if j["id"] not in s.used and j["sha"] == inp["digest"] and j["t"] is not None
                      and 0 <= inp["t"] - j["t"] <= WINDOW_S), None)
            if j is not None and j["id"] in typing:
                return
            s.ready.pop(0)
            if j is not None:
                s.used.add(j["id"])
                if j["outcome"] == "ok":
                    continue       # the room's own
            self._file(chair, sid, inp, j)

    def _file(self, chair, sid, inp, j):
        if inp["key"] in {(e.get("meta") or {}).get("key") for e in self.store.bucket(("event", EVENT))}:
            return
        meta = {"event": EVENT, "key": inp["key"], "chair": chair, "session_id": sid, "absorbed": inp["absorbed"],
                "at": inp["ts"]}
        text = normal(inp["text"])
        arc = roomconfig.current().arc_of(chair) or self.arc
        origin = inp.get("origin")
        origin_kind = (origin or {}).get("kind") or ""
        if j is None:
            who = peer(text, origin)
            if who is None:
                db.record(self.log, self.store, frm="jake", to=[chair], kind="say", arc=arc, body=text,
                          meta=dict(meta, attribution="jake", origin_kind=origin_kind))
                return
            sender = who["name"] or who["from"] or "an unnamed sender"
            line = (f"{chair} got a cross-session message from {sender} (a peer Claude session, not the owner): {who['body']}"
                    if who["attribution"] == "peer" else
                    f"{chair} got an input shaped like a cross-session message that did not parse, so it is not the owner's: {text}")
            db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=arc, body=line,
                      meta=dict(meta, attribution=who["attribution"], origin_kind=origin_kind,
                                peer={k: who[k] for k in ("name", "from", "mode", "attrs")}, envelope=text))
            return
        how = "failed" if j["outcome"] == "error" else "unknown"
        db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=arc, refs=[j["id"]],
                  body=f"{chair} got an input the room may have typed (injection {j['id']}, delivery {how}), so it is "
                       f"not filed as the owner's: {text}",
                  meta=dict(meta, attribution="unknown", inj=j["id"]))
