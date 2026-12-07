"""Usage receipts: the batches a chair's room-receipts mod posts (mods pilot, oc g182; mod at room/mods/room-receipts).

    POST /api/chair/receipt  {"v": 1, "session_id": str, "counts": {"sent","queued","dropped"}, "rows": [row, ...]}

A row is one fact the CLI reported: a model request (`step`), a finished turn (`turn`), a compaction (`compact`), a
context measurement (`measure`) or a session edge (`session`). Each carries a `key`, its dedupe key (session, loop, turn
and step), so a retried batch cannot inflate a total. Only counts, ids, model names and timings ride a row: no prompt, no
tool content, no secret.

Best-effort, said plainly: the mod keeps a bounded ring while the room is down and drops the oldest, so a receipt lost to
an outage is a known gap and `counts` says how many. This is telemetry, never a delivery guarantee.
"""
import collections
import json
import math
import os
import threading
from datetime import datetime, timezone

from . import db, projections
from .writes import RoomError

VERSION = 1
EVENT = "usage_receipt"   # meta.event of a recorded batch
MAX_ROWS = 200            # the mod's ring size; a batch past it is not the mod
KEYS_KEPT = 20000         # dedupe keys remembered, newest; a replay past that window counts as new
KINDS = ("step", "turn", "compact", "measure", "session")
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
COUNT_KEYS = ("sent", "queued", "dropped")
# Row field -> the scalar types it may hold. Anything not listed refuses the batch by name.
FIELDS = {
    "key": (str,), "kind": (str,), "ts": (int, float), "agent_id": (str, type(None)), "turn_id": (str,),
    "index": (int,), "model": (str, type(None)), "stop_reason": (str, type(None)), "tool_uses": (int,),
    "message_count": (int,), "reason": (str,), "duration_ms": (int, float), "trigger": (str,),
    "tokens_before": (int, type(None)), "tokens_after": (int, type(None)), "context_tokens": (int, type(None)),
    "context_window": (int, type(None)), "context_percent": (int, float, type(None)), "cost_usd": (int, float, type(None)),
    "edge": (str,), "source": (str,),     # absent = the room-receipts mod; the daemon's own rows name theirs
    "turn_source": (str,), "epoch": (int,), "total_tokens": (int,),    # the Codex rows (eng_cc3): turn inferred or the vendor's
}
STR_CAP = 200


def _is(v, types):
    return isinstance(v, types) and not (isinstance(v, bool) and bool not in types) and not (isinstance(v, float) and not math.isfinite(v))


def _row(i, row):
    if not isinstance(row, dict):
        raise RoomError(400, f"receipt row {i} is not an object")
    unknown = sorted(set(row) - set(FIELDS) - {"usage", "rate_limits"})
    if unknown:
        raise RoomError(400, f"/api/chair/receipt row {i} does not handle {unknown}")
    if row.get("kind") not in KINDS:
        raise RoomError(400, f"receipt row {i}: kind must be one of {list(KINDS)}")
    if not row.get("key"):
        raise RoomError(400, f"receipt row {i} has no dedupe key")
    for k, v in row.items():
        if k in ("usage", "rate_limits"):
            continue
        if not _is(v, FIELDS[k]):
            raise RoomError(400, f"receipt row {i}: {k} has the wrong type")
        if isinstance(v, str) and len(v) > STR_CAP:
            raise RoomError(400, f"receipt row {i}: {k} is over {STR_CAP} characters")
    use = row.get("usage")
    if use is not None:
        if not isinstance(use, dict) or set(use) - set(USAGE_KEYS) or not all(_is(v, (int,)) and v >= 0 for v in use.values()):
            raise RoomError(400, f"receipt row {i}: usage holds only {list(USAGE_KEYS)}, as non-negative integers")
    limits = row.get("rate_limits")
    if limits is not None:
        ok = isinstance(limits, list) and len(limits) <= 8 and all(
            isinstance(w, dict) and set(w) <= {"kind", "percent_used", "resets_at"} and _is(w.get("percent_used", 0), (int, float))
            and isinstance(w.get("kind"), str) and isinstance(w.get("resets_at", ""), str) for w in limits)
        if not ok:
            raise RoomError(400, "receipt row %d: rate_limits is a short list of {kind, percent_used, resets_at}" % i)
    return row


def checked(body):
    """-> (rows, counts), or a 400 naming what is wrong. The whole batch is judged before any of it is kept."""
    if not isinstance(body, dict):
        raise RoomError(400, "receipt body must be a JSON object")
    unknown = sorted(set(body) - {"v", "session_id", "counts", "rows"})
    if unknown:
        raise RoomError(400, f"/api/chair/receipt does not handle {unknown}")
    if body.get("v") != VERSION:
        raise RoomError(400, f"receipt version {body.get('v')!r}: this room takes {VERSION}")
    if not isinstance(body.get("session_id"), str) or not body["session_id"]:
        raise RoomError(400, "receipt needs a session_id")
    counts = body.get("counts") or {}
    if not isinstance(counts, dict) or set(counts) - set(COUNT_KEYS) or not all(_is(v, (int,)) and v >= 0 for v in counts.values()):
        raise RoomError(400, f"receipt counts hold only {list(COUNT_KEYS)}, as non-negative integers")
    rows = body.get("rows")
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise RoomError(400, f"receipt rows must be a list of at most {MAX_ROWS}")
    return [_row(i, r) for i, r in enumerate(rows)], counts


class Keys(projections.Eager):
    """What the room remembers of every `usage_receipt`, fed by each upsert (Store.register_fold) so it holds whether or not
    the event's dict is still in memory (orch#99 S1): `seen`, the row keys in log order, trimmed to the newest KEYS_KEPT, and
    `spools`, every (chair, spool file id) ever recorded. Every event trims, in the replay as after it, as `take` does: a key
    repeated after it was trimmed is remembered again at the end, so a restart rebuilds the memory the live process held."""
    STATE_VERSION = 2

    def __init__(self, store):
        self.seen, self.spools = collections.OrderedDict(), set()

    def prepare(self, e):
        m = e.get("meta") or {}
        chair = m.get("chair")
        keys = [(chair, r.get("key")) for r in m.get("rows") or ()]
        pair = (chair, m["spool"]) if m.get("spool") is not None else None
        for k in keys:
            hash(k)
        hash(pair)

        def apply():
            for k in keys:
                self.seen[k] = True
            if pair is not None:
                self.spools.add(pair)
            while len(self.seen) > KEYS_KEPT:
                self.seen.popitem(last=False)
        return apply


class Receipts:
    def __init__(self, log, store):
        self.log, self.store = log, store
        self._keys = store.eager("receipts") if hasattr(store, "eager") else None     # the registered fold, or None (a bare Store)
        self._seen = self._keys.seen if self._keys is not None else collections.OrderedDict()
        self._files = set()                     # (chair, spool file id) of files that may still be on disk; forget() trims it
        self._lock = threading.Lock()

    @property
    def registered(self):
        """Whether the room's Store feeds the key memory itself, so prime and know need no events."""
        return self._keys is not None

    def prime(self, events):
        """Rebuild the row-key memory from the log's `usage_receipt` events, oldest first, at boot: the newest KEYS_KEPT."""
        if self._keys is not None:
            return                               # the registered fold saw every event at replay
        with self._lock:
            for e in events:
                m = e.get("meta") or {}
                for r in m.get("rows") or ():
                    self._seen[(m.get("chair"), r.get("key"))] = True
                while len(self._seen) > KEYS_KEPT:              # per event, as the fold and `take` do
                    self._seen.popitem(last=False)

    def know(self, events, on_disk):
        """Keep, from the log's events, the spool file ids whose files are on disk now: `on_disk` is a set of
        (chair, id), listed BEFORE the first scan of that directory. A file left over from before the key window is
        still known by its id and deleted, never ingested again, and no id outlives its file (`forget`)."""
        with self._lock:
            if self._keys is not None:
                self._files |= {pair for pair in on_disk if pair in self._keys.spools}
                return
            for e in events:
                m = e.get("meta") or {}
                if (m.get("chair"), m.get("spool")) in on_disk:
                    self._files.add((m["chair"], m["spool"]))

    def forget(self, chair, spool):
        """A spool file is gone from disk, so its id can never be read again (a name is never reused)."""
        with self._lock:
            self._files.discard((chair, spool))

    def take(self, chair, arc, generation, body, spool=None):
        """Validate, drop the rows already taken, record one `usage_receipt` event for the rest.
        -> {"accepted", "duplicate", "event"}; `event` is None when a batch held nothing new and no counts.
        `spool` is a spool file's id (room/spool.py): an id already recorded takes nothing, and a new one is always
        recorded, empty or not, in the same event as its rows, so the id and the rows are one commit."""
        rows, counts = checked(body)
        with self._lock:                        # the check, the write and the memory are one step: two requests can't both pass it
            if spool is not None and (chair, spool) in self._files:
                return {"accepted": 0, "duplicate": len(rows), "event": None}
            fresh, keys = [], set()
            for r in rows:
                k = (chair, r["key"])
                if k not in self._seen and k not in keys:      # a key repeated inside the batch is a duplicate too
                    keys.add(k)
                    fresh.append(r)
            duplicate = len(rows) - len(fresh)
            event = None
            ev = None
            if fresh or any(counts.values()) or spool is not None:
                meta = {"event": EVENT, "chair": chair, "generation": generation, "v": VERSION,
                        "session_id": body["session_id"], "counts": counts, "duplicate": duplicate, "rows": fresh}
                if spool is not None:
                    meta["spool"] = spool
                # The durable commit and the publish are split because they fail differently: a failed commit loses
                # nothing (this raises, the caller retries), while a failed publish AFTER it has committed the event, and
                # a retry must not record it twice. db.publish owns that recovery (pending, catch_up).
                ev = self.log.transact(lambda tx: tx.event(
                    frm="room", to=[chair], kind="system", arc=arc, body=f"usage receipt from {chair}: {len(fresh)} rows", meta=meta))
                event = ev["id"]
            if spool is not None:
                self._files.add((chair, spool))
            for r in fresh:                     # remembered once the append returned (a failed one loses nothing), oldest first
                self._seen[(chair, r["key"])] = True
            while len(self._seen) > KEYS_KEPT:
                self._seen.popitem(last=False)
        if ev is not None:
            db.publish(self.log, self.store, ev)     # committed, remembered, deduped: a failure only leaves the stream behind, for catch_up
        return {"accepted": len(fresh), "duplicate": duplicate, "event": event}


# ---- the room's recorded step tokens (P23-2 N4, REV room:547694) -----------------------------------------------------
# A row's `source` -> (vendor id, label, the usage counts a complete step carries). Absent is the room-receipts mod (Claude),
# which sends all four counts, so a Claude step missing one is partial. codex.USAGE_SOURCE is the app-server's rows:
# codex.usage_counts leaves out a count the vendor did not send, so a Codex step is complete with input and output, and a
# cache count it does carry is summed. Any other source is unattributed, never folded into a vendor.
TOKEN_SOURCES = {None: ("claude", "Claude", frozenset(USAGE_KEYS)),
                 "codex_app_server": ("codex", "Codex", frozenset({"input_tokens", "output_tokens"}))}
INCOMPLETE = "zero components with a nonzero total"      # codex._usage_rows' reason prefix: the counts are not to be trusted


def _iso(at):
    """Epoch seconds as an ISO UTC stamp, or None when this platform's clock can't date it (on Windows, a large negative or
    past year 3000): a recorded ts is replayed at every boot, so it must never raise here (f-r 551869 F1)."""
    try:
        return datetime.fromtimestamp(int(at), timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def room_tokens(receipts, failed=(), silent=()):
    """The room's recorded step tokens per vendor: the sum of `usage` over kind "step" rows, each (chair, key) once across
    the whole history given, the vendor taken from the row's source and never from a chair's vendor today. Codex's
    cumulative total_tokens and the turn, compact, measure and session rows are never counted. A step whose usage is
    missing, lacks a count its source always sends (TOKEN_SOURCES), or is flagged is incomplete: it makes that vendor's figure a floor, never a zero. These are recorded
    request counts since the first attributed step with a datable ts, not billing: the gaps say what the receipts are known to have missed.
    `receipts` are usage_receipt events; `failed` and `silent` are the usage_receipt_failed and receipts_silent events.
    -> {"since", "vendors": [{"id", "label", "steps", "incomplete", "tokens"}], "gaps": {...}}; tokens is None with no
    complete step."""
    seen, drops, since, unattributed = set(), {}, None, 0
    vendors = {vid: {"id": vid, "label": label, "steps": 0, "incomplete": 0, "tokens": None} for vid, label, _ in TOKEN_SOURCES.values()}
    for e in receipts:
        m = e.get("meta") or {}
        load = (m.get("chair"), (m.get("spool") or "http")[:32])      # `dropped` is cumulative per mod load: its max, then loads add;
        # HTTP batches carry no load id, so they share one bucket and its max is a floor across those loads
        drops[load] = max(drops.get(load, 0), (m.get("counts") or {}).get("dropped") or 0)
        for r in m.get("rows") or ():
            if r.get("kind") != "step" or (m.get("chair"), r.get("key")) in seen:
                continue
            seen.add((m.get("chair"), r.get("key")))
            if r.get("source") not in TOKEN_SOURCES:
                unattributed += 1
                continue
            vid, _, required = TOKEN_SOURCES[r.get("source")]
            v = vendors[vid]
            v["steps"] += 1
            at = _epoch(r.get("ts"))
            if at is not None and (since is None or at < since) and _iso(at):     # a ts with no date never starts it (f-r 551869 F1)
                since = at
            use = r.get("usage")
            if not isinstance(use, dict) or not required <= set(use) or str(r.get("reason") or "").startswith(INCOMPLETE):
                v["incomplete"] += 1
                continue
            v["tokens"] = (v["tokens"] or 0) + sum(use.values())
    return {"since": _iso(since) if since is not None else None,
            "vendors": list(vendors.values()),
            "gaps": {"dropped": sum(drops.values()), "failed": len(failed), "silent": len(silent), "unattributed": unattributed}}


# ---- the receipt check (P18-9 stage 2): a chair's receipt rows against its own transcript ----------------------------
TRANSCRIPT_MAX = 64 * 1024 * 1024     # a bigger file is named unreadable, not read
WINDOW_PAD_S = 2                      # a step's ts is stamped just after its transcript line is written
AGENTS_MAX = 50


def _add(total, use):
    for k in USAGE_KEYS:
        total[k] = total.get(k, 0) + ((use or {}).get(k) or 0)


def _epoch(ts):
    """Epoch seconds from the mod's ms clock or a transcript's ISO stamp; None when it is neither."""
    if isinstance(ts, (int, float)):
        return ts / 1000 if ts > 1e11 else ts
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _sum_transcript(path, lo, hi, first, last):
    """{"requests", "boundary_requests", usage keys} over one jsonl. A request is one message id, its usage the maximum of
    each component over its lines (a streamed message repeats the id with partial counts, so lines are never summed).
    A line with no id is its own request. The window applies AFTER that, on the request's newest line; a request inside
    the pad but outside [first, last] is counted in `boundary_requests`. -> (totals, None) or (None, why)."""
    try:
        if os.path.getsize(path) > TRANSCRIPT_MAX:
            return None, f"{path} is over {TRANSCRIPT_MAX // 2**20} MB"
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as e:
        return None, f"{type(e).__name__}: {path}"
    seen = {}
    for n, line in enumerate(raw.splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message") if isinstance(d, dict) and d.get("type") == "assistant" else None
        if not isinstance(m, dict) or not isinstance(m.get("usage"), dict) or m.get("model") == "<synthetic>":
            continue
        at = _epoch(d.get("timestamp"))
        if at is None:
            continue
        req = seen.setdefault(m.get("id") or f"line{n}", {"at": at, "use": {}})
        req["at"] = max(req["at"], at)
        for k in USAGE_KEYS:
            req["use"][k] = max(req["use"].get(k, 0), m["usage"].get(k) or 0)
    inside = [r for r in seen.values() if lo <= r["at"] <= hi]
    out = {"requests": len(inside), "boundary_requests": sum(1 for r in inside if not first <= r["at"] <= last)}
    for r in inside:
        _add(out, r["use"])
    return out, None


def compare(events, chair, session, transcript, limit=20):
    """One chair's receipts for one session beside the numbers in its own transcript, over the window from its first
    receipt to its last. NUMBERS ONLY, never transcript text. `events`: the usage_receipt events; `session` None = the
    newest one's; `transcript` = the session's jsonl path or None. Subagent lines are read from <transcript minus .jsonl>/
    subagents/agent-<id>.jsonl. Per-turn is not claimed: a transcript line carries no turn id this check has proven."""
    mine = [e for e in events if (e.get("meta") or {}).get("chair") == chair]
    if session is None and mine:
        session = mine[-1]["meta"]["session_id"]
    mine = [e for e in mine if e["meta"].get("session_id") == session]
    if not mine:
        return {"chair": chair, "session": session, "error": "no usage receipts from this chair for this session"}
    rec, turns, stamps, keys, dupes, idx = {}, {}, [], set(), 0, {}
    for e in mine:
        for r in e["meta"].get("rows") or ():
            if r.get("key") in keys:         # the dedupe memory holds KEYS_KEPT keys: a retry replayed past that window persists twice
                dupes += 1
                continue
            keys.add(r.get("key"))
            agent = r.get("agent_id") or "main"
            if r.get("kind") == "step":
                row = rec.setdefault(agent, {"requests": 0})
                row["requests"] += 1
                _add(row, r.get("usage"))
                if _epoch(r.get("ts")) is not None:
                    stamps.append(_epoch(r["ts"]))
                if r.get("turn_id") and isinstance(r.get("index"), int):     # a row with no turn or index is not in the gap check
                    idx.setdefault((agent, r["turn_id"]), set()).add(r["index"])
            elif r.get("kind") == "turn":
                _add(turns.setdefault(agent, {}), r.get("usage"))
    gaps = sum(max(s) + 1 - len(s) for s in idx.values())
    drops = [(e["meta"].get("counts") or {}).get("dropped", 0) for e in mine]
    per_load = {}      # `dropped` is cumulative per mod load: the max within one load (a spool id starts with its nonce), then loads add;
    # HTTP batches carry no load id, so they share one bucket and its max is a floor across those loads
    for e in mine:
        load = (e["meta"].get("spool") or "http")[:32]
        per_load[load] = max(per_load.get(load, 0), (e["meta"].get("counts") or {}).get("dropped", 0))
    out = {"chair": chair, "session": session, "receipt_batches": len(mine), "receipts": rec, "turn_rows": turns,
           "duplicate_rows_persisted": dupes, "step_index_gaps": gaps,     # a gap: a step receipt never arrived
           "dropped_last": drops[-1], "dropped_max": max(drops),          # cumulative per mod load: never summed
           "dropped_total": sum(per_load.values()),                     # a floor: the max of each load, added across loads
           "per_turn": "unavailable: no turn id in the transcript is proven; totals over the window only"}
    if any(a != "main" for a in rec):
        out["subagents"] = "separable by agent_id; a match with the transcript is not claimed"
    if not stamps:
        return dict(out, transcript="no step carries a ts, so no window")
    first, last = min(stamps), max(stamps)
    lo, hi = first - WINDOW_PAD_S, last + WINDOW_PAD_S
    out["window"] = {"first": first, "last": last, "pad_s": WINDOW_PAD_S}
    if not transcript:
        return dict(out, transcript="unreadable: the room knows no transcript path for this chair")
    got, why = {}, []
    main, miss = _sum_transcript(transcript, lo, hi, first, last)
    if main is not None:
        got["main"] = main
    else:
        why.append(miss)
    subs = os.path.join(transcript[:-len(".jsonl")] if transcript.endswith(".jsonl") else transcript, "subagents")
    try:
        names = sorted(n for n in os.listdir(subs) if n.startswith("agent-") and n.endswith(".jsonl"))
    except OSError:
        names = []
    for n in names[:AGENTS_MAX]:
        agent = n[len("agent-"):-len(".jsonl")]
        row, miss = _sum_transcript(os.path.join(subs, n), lo, hi, first, last)
        if row is None:
            why.append(miss)
        elif row["requests"]:
            got[agent] = row
    if len(names) > AGENTS_MAX:
        why.append(f"{len(names) - AGENTS_MAX} subagent files past the first {AGENTS_MAX} were not read")
    out["transcript"] = got if not why else dict(got, unreadable=why)
    out["delta"] = {a: {k: got.get(a, {}).get(k, 0) - rec.get(a, {}).get(k, 0) for k in ("requests",) + USAGE_KEYS}
                    for a in sorted(set(got) | set(rec), key=lambda a: (a != "main", a))[:max(1, min(limit, AGENTS_MAX))]}
    only = sorted(set(got) ^ set(rec))
    if only:
        out["one_side_only"] = only      # an agent id one side names and the other does not: the ids may not share a form
    return out
