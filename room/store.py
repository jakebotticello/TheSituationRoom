"""The in-memory store: events by id with a change cursor, plus the latest roster, board, desk
and usage snapshots, and the SSE fan-out.

`seq` is a CHANGE cursor, not an identity. An event keeps its `id` for life; every change to it
(a directed file moving inbox -> read, a new read marker on a broadcast) re-publishes it under a
new seq. A client walking /api/stream?since= sees the same id again and replaces its copy.

THE INDEX (oc room:18837, cxc2 room:18806; cc5's profile room:18767): the bridge's per-chair passes each walked every
event, O(chairs x events) every 2 s. upsert_event, the one append owner, files each event under the kinds a reader asks
for (`keys_of`): ("event", meta.event), ("mail",) for a room event that is not a system line or a Codex chair's own item
(`own_output`), ("relay", arc) for a relay
file, ("huddle", arc) for a message to the huddle (meta.huddle).
Non-system room mail also gets revision-only ("mail_to", arc, canonical selector or literal seat) keys for the bridge gate. A key
keeps its ids in FIRST-SIGHT order, the order store.events iterates in; a republish never moves or
duplicates one, and an event whose kind changed leaves its old key. Replay seeds it through the same path.
    store.bucket(*keys)   the current events under those keys, merged in first-sight order (READ ONLY)
    store.all_events()    every event, in first-sight order (READ ONLY)
Both are cached until the next upsert (`version`), so a pass that writes nothing copies each list at most once, and a
reader after a write sees it, exactly as a fresh walk of store.events would.
"""
import array
import bisect
import itertools
import queue
import re
import threading
import uuid
from datetime import datetime, timezone

from . import arcid, config, hidden_arcs, relay, roles

ROOM_ID = re.compile(r"room:([1-9][0-9]{0,8})\Z")      # a rowid-shaped id: its spine slots are dense arrays (below 10**9)
WALK_CHUNK = 512                                       # positions hydrated per SQLite read in a cold walk
MAIL = ("mail",)
RELAY_META = ("relay_files", "relay_file", "source_file", "mirrored")    # a room row tied to a relay file: never evicted mail


class StoreError(RuntimeError):
    """A Store invariant refused: the call changed nothing."""


class _Subscriber(queue.Queue):
    """An SSE subscriber's queue. `dropped` is set when the store detaches it after an overflow."""
    dropped = False


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


OWN_OUTPUT = {"item": "say", "turn": "system"}     # a Codex chair's own output (codex.room_events): meta.event -> its kind


def own_output(ev):
    """Whether `ev` is a Codex chair's own output in codex.room_events' exact shape: a room row from the chair to [the chair],
    meta.vendor codex and meta.chair the chair, an `item` say or a `turn` system line. It is nobody's mail, so an item is not
    filed as mail. Any other shape, a chair's ordinary message to itself included, is not this."""
    meta, frm = ev.get("meta"), ev.get("from")
    return (isinstance(meta, dict) and meta.get("vendor") == "codex" and bool(frm) and meta.get("chair") == frm
            and ev.get("to") == [frm] and OWN_OUTPUT.get(meta.get("event")) == ev.get("kind")
            and (ev.get("source") or {}).get("type") == "room")


def keys_of(ev):
    """The index and revision keys an event is filed under (see THE INDEX)."""
    keys = []
    event = (ev.get("meta") or {}).get("event") if isinstance(ev.get("meta"), dict) else None
    if event:
        keys.append(("event", event))
    src = (ev.get("source") or {}).get("type")
    if src == "room" and ev.get("kind") != "system" and not own_output(ev):
        keys.append(("mail",))
        to = ev.get("to") or []
        keys += [("mail_to", ev.get("arc"), roles.selector_address(address))
                 for address in ([to] if isinstance(to, str) else to)]
    elif src == "relay_file":
        keys.append(("relay", ev.get("arc")))
    if isinstance(ev.get("meta"), dict) and ev["meta"].get("huddle") is True:
        keys.append(("huddle", ev.get("arc")))              # the huddle's feed (huddle.page)
    if src == "room" and ev.get("kind") in ("ask", "answer"):
        keys.append(("desk",))                              # the Desk's input (desk.build_desk reads only these)
    return keys


def matches(ev, arc=None, frm=None, kind=None, q=None):
    """The stream filters: exact arc, sender and kind (or relay kind), and `q` as a case-blind substring of the subject,
    body, sender or any recipient, the same fields the cockpit's Messages search reads."""
    if arc and ev.get("arc") != arc:
        return False
    if frm and ev.get("from") != frm:
        return False
    if kind and kind not in (ev.get("kind"), ev.get("relay_kind")):
        return False
    if q:
        to = ev.get("to") or []
        text = "\n".join([ev.get("subject") or "", ev.get("body") or "", ev.get("from") or "",
                          " ".join([to] if isinstance(to, str) else to)])
        return q.lower() in text.lower()
    return True


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.boot_id = uuid.uuid4().hex[:12]
        self.seq = 0
        self.events = {}          # id -> event dict (with "seq"): the HOT events. An evicted one is gone from here only.
        # THE SPINE (orch#99): one slot per id ever upserted, so evicting an event's dict moves nothing about its order.
        self._spine = array.array("q")     # position seq-1 -> rowid (> 0), -k for the k-th other id, 0 for a superseded position
        self._seq_of = array.array("q")    # rowid -> its current seq (0: unseen)
        self._first_of = array.array("q")  # rowid -> first-sight ordinal + 1 (0: unseen); never deleted, never regenerated
        self._other_ids, self._other_index = [], {}   # ids that are not rowid-shaped (relay files, test ids): never evicted
        self._other_seq, self._other_first, self._other_pos = {}, {}, []
        self._nfirst = 0
        self.cold = None          # the SQLite reader of an evicted event: get(rowid), get_many(rowids, arc, frm, kind, q)
        self._eager = {}          # fold name -> (key, state): fed by every upsert, so an evicted event is never missed
        self._eager_keys = {}     # key -> [states]
        self._evict = {}          # key -> (cap, hysteresis): the kinds whose hot events are trimmed to `cap`
        self._candidates = {}     # capped key -> {id: None}, first-sight order: its hot events of an evictable SHAPE (the cap counts these)
        self._paired = set()      # capped event keys whose mail-filed rows (filed under MAIL too) may be evicted from both buckets
        self._holds = {}          # key -> tokens that pause its trim (hold_eviction)
        self._hold_checks = {}    # key -> [callable]: its trim also pauses while one returns true (hold_while)
        self._evicted_keys = {}   # key -> how many of its events were evicted this boot
        self._index = {}          # key -> {id: None}, first-sight order (THE INDEX)
        self._key_version = {}    # key -> last upsert version, including changed events that kept their key
        self._tail = {}           # key -> its ids in append order, built when a projection first asks (since_key)
        self._epoch = {}          # key -> counts every change that is not an append to the key (see since_key)
        self.folds = {}           # projections.fold registry: name -> Fold
        self.version = 0          # moves on every upsert: the cache below is good for one version
        self._cached = (None, {})
        self.arcs = []
        self.roster = []
        self.board = {"dir": None, "error": None, "boards": []}
        self.desk = []
        self.tests = []           # the test board (testboard.py)
        self.tests_by_arc = {}    # each arc's test board, including the room's own arc
        self.usage = {"error": "not read yet"}
        self.reviews = None       # the Reviews card (room/reviews.py): {source, last_activity, due, completed, legacy},
                                  # or None before the first pass or when the projection fails
        self.reviews_by_arc = {}
        self.phases = None        # DB version/cursor/export status, published as SSE `phases`
        self.config = None        # () -> the room config's summary, asked per state read so a seat change shows (oc#50)
        self.errors = {}          # source name -> last error string, or absent
        self.desk_shadow = {"compared": 0, "nonzero": 0, "mismatched": 0, "inconclusive": 0, "errors": 0}   # desk.served_answered
        self._subs = []           # SSE subscriber queues

    # ---- events ---------------------------------------------------------------------------
    def upsert_event(self, ev):
        """Store `ev` under ev["id"] with a fresh seq and publish it. Returns the seq."""
        with self.lock:
            eid = ev["id"]
            old = self.events.get(eid)
            if old is None and self._seq_for(eid) > 0:
                raise StoreError(f"{eid} was evicted: only a hot event can be upserted again")
            # Every step that reads the event's shape or an eager fold's keys and can raise comes BEFORE any mutation (F7, QCA
            # 187799; orch#99 S1): a throw here leaves the Store, the spine and every fold untouched, so db.catch_up still sees
            # the id as unpublished and files it whole.
            new, previous = keys_of(ev), (keys_of(old) if old is not None else ())
            seq = self.seq + 1
            ev = dict(ev, seq=seq)
            applies = []
            for k in new:
                for state in self._eager_keys.get(k, ()):
                    if old is not None and k in previous:
                        raise StoreError(f"{eid} was republished under {k}, whose fold is fed by appends only")
                    applies.append(state.prepare(ev))
            self.seq = seq
            superseded = self._seq_for(eid)
            if superseded:
                self._spine[superseded - 1] = 0
            self.events[eid] = ev
            self._place(eid, seq)
            for k in previous:
                if k[0] != "mail_to" and k not in new:
                    self._index.get(k, {}).pop(ev["id"], None)
                    self._changed(k)
            for k in new:
                if k[0] == "mail_to":
                    continue                                   # revision only: no duplicate per-address mail buckets
                bucket = self._index.setdefault(k, {})
                if ev["id"] in bucket:
                    self._changed(k)                           # a republish: the event under the key may differ now
                    continue                                   # unchanged membership never moves or duplicates
                last = next(reversed(bucket), None)
                bucket[ev["id"]] = None
                if last is not None and self._ordinal(ev["id"]) < self._ordinal(last):
                    # An EXISTING id gained this key (its kind changed): the rare path re-sorts this one bucket into
                    # first-sight order, so a read never has to (oc room:19639, cxc2 room:19630, occ room:19611).
                    self._index[k] = dict.fromkeys(sorted(bucket, key=self._ordinal))
                    self._changed(k)
                elif k in self._tail:
                    self._tail[k].append(ev["id"])             # a plain append: a projection folds only this id
            for apply in applies:                              # the eager folds: prepared above, so these only fill containers
                apply()
            self.version += 1
            for k in set(previous) | set(new):
                self._key_version[k] = self.version
            for k in set(previous) | set(new):
                cands = self._candidates.get(k)
                if cands is not None:                          # a republish that changed the shape leaves; a new shape joins
                    if k in new and self._evictable(ev, k, self._paired):
                        cands[eid] = None
                    else:
                        cands.pop(eid, None)
            for k in new:
                if k in self._evict:
                    self._trim(k)
            self.publish("append", ev)                         # inside the lock: two upserts reach a subscriber in seq order
        return ev["seq"]

    # ---- the spine ------------------------------------------------------------------------------
    @staticmethod
    def _rowid(eid):
        m = ROOM_ID.match(eid) if isinstance(eid, str) else None
        return int(m.group(1)) if m else None

    def _seq_for(self, eid):
        """The id's current change seq, 0 when this boot has never upserted it. Under the lock."""
        r = self._rowid(eid)
        if r is None:
            return self._other_seq.get(eid, 0)
        return self._seq_of[r] if r < len(self._seq_of) else 0

    def _ordinal(self, eid):
        """The id's first-sight ordinal (KeyError when unknown): set once, so an evicted id keeps its rank."""
        r = self._rowid(eid)
        if r is None:
            return self._other_first[eid]
        if r >= len(self._first_of) or not self._first_of[r]:
            raise KeyError(eid)
        return self._first_of[r] - 1

    def _place(self, eid, seq):
        """Record `eid` at change seq `seq`: its spine slot, its current seq, and (once) its first-sight ordinal."""
        r = self._rowid(eid)
        if r is None:
            k = self._other_index.get(eid)
            if k is None:
                self._other_ids.append(eid)
                k = self._other_index[eid] = len(self._other_ids)
                self._other_first[eid] = self._nfirst
                self._nfirst += 1
            self._other_seq[eid] = seq
            self._other_pos.append(len(self._spine))
            self._spine.append(-k)
            return
        if r >= len(self._seq_of):
            pad = itertools.repeat(0, r + 1 - len(self._seq_of))
            self._seq_of.extend(pad)
            self._first_of.extend(itertools.repeat(0, r + 1 - len(self._first_of)))
        self._seq_of[r] = seq
        if not self._first_of[r]:
            self._nfirst += 1
            self._first_of[r] = self._nfirst
        self._spine.append(r)

    def known(self, eid):
        """Whether this boot has successfully upserted `eid`, hot or evicted. A failed upsert leaves it unknown."""
        with self.lock:
            return self._seq_for(eid) > 0

    def get(self, eid):
        """The event under `eid`, or None: the hot dict, else an evicted room row read back from SQLite. A cold read is not
        put back (reading publishes nothing) and holds no lock while it reads."""
        with self.lock:
            ev = self.events.get(eid)
            seq = 0 if ev is not None else self._seq_for(eid)
            cold = self.cold
        if ev is not None or not seq or cold is None or self._rowid(eid) is None:
            return ev
        row = cold.get(self._rowid(eid))
        return dict(row, seq=seq) if row is not None else None

    def get_many(self, eids):
        """{id: event} for the known ids among `eids`, as `get` reads each, with ONE cold read for the evicted ones."""
        out, cold_ids = {}, {}
        with self.lock:
            for eid in eids:
                ev = self.events.get(eid)
                if ev is not None:
                    out[eid] = ev
                elif self._seq_for(eid) and self._rowid(eid) is not None:
                    cold_ids[self._rowid(eid)] = (eid, self._seq_for(eid))
            cold = self.cold
        if cold_ids:
            if cold is None:
                raise StoreError("events were evicted and this Store has no cold reader")
            rowids = list(cold_ids)
            for i in range(0, len(rowids), WALK_CHUNK):        # chunked: one IN list stays under SQLite's variable limit
                for rowid, row in cold.get_many(rowids[i:i + WALK_CHUNK]).items():
                    eid, seq = cold_ids[rowid]
                    out[eid] = dict(row, seq=seq)
        return out

    def _changed(self, key):
        """A change to `key` that is not an append (a republish, an id leaving, a re-sort): every projection holding a
        cursor on it rebuilds, and its append list is rebuilt from the index when next asked."""
        self._epoch[key] = self._epoch.get(key, 0) + 1
        self._tail.pop(key, None)

    def since_key(self, key, cursor):
        """-> (rebuild, events, cursor): for a projection folding `key`. `cursor` is None or the one this returned last. While
        the key has only been appended to, `events` is just what was appended since, in first-sight order and `rebuild` is
        False. After any other change to the key (or with no cursor), `events` is the whole key and `rebuild` is True: the
        projection starts over from them. The events are the store's own dicts (READ ONLY)."""
        with self.lock:
            if key in self._evict:
                raise StoreError(f"{key} is capped: read its registered fold, not since_key")
            self._refuse_evicted((key,))
            tail = self._tail.get(key)
            if tail is None:
                tail = self._tail[key] = list(self._index.get(key, ()))
            epoch = self._epoch.get(key, 0)
            rebuild = cursor is None or cursor[0] != epoch
            ids = tail if rebuild else tail[cursor[1]:]
            return rebuild, [self.events[i] for i in ids], (epoch, len(tail))

    def first_sight(self, event_id):
        """The event's first-sight ordinal: the order store.events iterates in, which merges two keys' events."""
        with self.lock:
            return self._ordinal(event_id)

    def _refuse_evicted(self, keys):
        """A reader that walks a key from which events were evicted would get a partial history. It must use its registered
        fold, so this fails loud at the first call instead of answering short (orch#99 S1)."""
        for k in keys:
            if k in self._evicted_keys:
                raise StoreError(f"{k} has evicted events: read its registered fold, not the bucket")

    def _cache(self):
        if self._cached[0] != self.version:
            self._cached = (self.version, {})
        return self._cached[1]

    def bucket(self, *keys):
        """The current events filed under any of `keys`, in first-sight order, as a TUPLE: one snapshot, taken under the
        lock and shared until the next upsert, which no caller can change."""
        with self.lock:
            self._refuse_evicted(keys)
            cache = self._cache()
            if keys not in cache:
                ids = [i for k in keys for i in self._index.get(k, ())]
                if len(keys) > 1:
                    ids = sorted(set(ids), key=self._ordinal)
                cache[keys] = tuple(self.events[i] for i in ids)
            return cache[keys]

    def key_revision(self, *keys):
        """Latest upsert touching any key, including an event republished within the same bucket."""
        with self.lock:
            keys = ((k[0], k[1], roles.selector_address(k[2])) if len(k) == 3 and k[0] == "mail_to" else k
                    for k in keys)
            return max((self._key_version.get(k, 0) for k in keys), default=0)

    def all_events(self):
        """Every HOT event, in first-sight order, as a TUPLE shared until the next upsert. An evicted event (orch#99: only the
        allowlisted plumbing kinds, whose readers use their registered folds) is not in it."""
        with self.lock:
            cache = self._cache()
            if "all" not in cache:
                cache["all"] = tuple(self.events.values())
            return cache["all"]

    def recent(self, n):
        """The newest `n` events in store.events order (first sight), oldest first, as a TUPLE taken under the lock: the
        bounded tail, not a copy of the whole log (orch#99 I4)."""
        with self.lock:
            tail = tuple(itertools.islice(reversed(self.events.values()), max(0, int(n))))
        return tail[::-1]

    def events_since(self, since, limit=500, arc=None, frm=None, kind=None, q=None):
        with self.lock:
            snap = self._snapshot(max(0, int(since)), len(self._spine))
        return self._walk(snap, False, limit, arc, frm, kind, q)

    def events_before(self, before, limit=500, arc=None, frm=None, kind=None, q=None):
        """The newest `limit` matching events with seq < `before`, returned oldest first. A republish only moves an event
        up to a new head seq, so paging down by the lowest seq returned never repeats one. One republished mid-walk
        leaves the range below the reader, who gets it as a live append instead."""
        with self.lock:
            snap = self._snapshot(0, max(0, min(int(before) - 1, len(self._spine))))
        return self._walk(snap, True, limit, arc, frm, kind, q)[::-1]

    def _snapshot(self, a, b):
        """orch#99, under the caller's `self.lock`: spine positions [a, b) (position p is change seq p+1), plus the live dict
        of every non-rowid id in that range (a relay row can be republished and is never evicted). The rest is read after the
        lock is released: a hot room row is an immutable dict, an evicted one is read back from SQLite by rowid."""
        if a >= b:
            return a, array.array("q"), {}
        others = {}
        for pos in self._other_pos[bisect.bisect_left(self._other_pos, a):bisect.bisect_left(self._other_pos, b)]:
            code = self._spine[pos]
            if code < 0:
                others[pos] = self.events.get(self._other_ids[-code - 1])
        return a, self._spine[a:b], others

    def _walk(self, snap, reverse, limit, arc, frm, kind, q):
        """The first `limit` events of the snapshot, in walk order, that pass the filters. Runs with no lock held, a chunk
        of positions at a time, so a `q` search or a deep page never holds the lock through the text test or a SQLite read.
        The text test is matches() itself, whatever the row's age, so a cold search is the same search."""
        base, codes, others = snap
        out, chunk = [], []
        for i in (range(len(codes) - 1, -1, -1) if reverse else range(len(codes))):
            chunk.append(i)
            if len(chunk) == WALK_CHUNK and self._take(chunk, snap, out, limit, arc, frm, kind, q):
                return out
            if len(chunk) == WALK_CHUNK:
                chunk = []
        if chunk:
            self._take(chunk, snap, out, limit, arc, frm, kind, q)
        return out

    def _take(self, chunk, snap, out, limit, arc, frm, kind, q):
        """Append to `out` the chunk's matching events, in order. -> True once `out` holds `limit`."""
        base, codes, others = snap
        found, missing = {}, {}
        for i in chunk:
            code = codes[i]
            if code > 0:
                ev = self.events.get(f"room:{code}")
                if ev is None:
                    missing[code] = i
                elif ev["seq"] == base + i + 1:         # else it was republished since the snapshot: it left this range
                    found[i] = ev
            elif code < 0:
                ev = others.get(base + i)
                if ev is not None:
                    found[i] = ev
        if missing:
            cold = self.cold
            if cold is None:
                raise StoreError("events were evicted and this Store has no cold reader")
            for rowid, row in cold.get_many(list(missing), arc, frm, kind, q).items():
                found[missing[rowid]] = dict(row, seq=base + missing[rowid] + 1)
        for i in chunk:
            ev = found.get(i)
            if ev is not None and matches(ev, arc, frm, kind, q):
                out.append(ev)
                if len(out) >= limit:
                    return True
        return False

    # ---- eager folds and eviction (orch#99 S1) ---------------------------------------------------------------
    def register_fold(self, name, key, make, cap=None, hysteresis=0):
        """A fold of `key` that every upsert feeds (`state.prepare(ev)` -> a callable that applies it and cannot raise), so an
        event is folded whether or not its dict is later evicted. Registered before db.replay, the replay itself seeds it.
        With `cap`, the hot events under `key` are trimmed to `cap` once they pass `cap + hysteresis` (oldest first, and only
        an event `_evictable` says is an immutable room row). Idempotent by name. -> the state."""
        with self.lock:
            if name in self._eager:
                return self._eager[name][1]
            self._refuse_evicted((key,))                     # seeded from the hot index, a fold over an evicted key would start short
            state = make(self)
            for eid in self._index.get(key, ()):
                state.prepare(self.events[eid])()
            self._eager[name] = (key, state)
            self._eager_keys.setdefault(key, []).append(state)
            if cap is not None:
                self.cap(key, cap, hysteresis)
            return state

    def cap(self, key, cap, hysteresis=0, paired=False):
        """Trim the hot events under `key` as register_fold's `cap` does, for a kind no reader walks, so it needs no fold.
        `paired`: the kind's rows that are also mail (a chair's say with a meta.event) may go too, out of both buckets;
        every reader of the kind then reads SQLite. Set before the replay, with MAIL capped, or the pair never evicts."""
        with self.lock:
            if paired:
                self._paired.add(key)
            self._evict[key] = (int(cap), int(hysteresis))
            self._candidates.setdefault(key, {eid: None for eid in self._index.get(key, ())
                                               if self._evictable(self.events[eid], key, self._paired)})

    def hold_eviction(self, key, token):
        """Pause `key`'s trim until `release_eviction(key, token)`. -> False, holding nothing, when `key` already evicted:
        what a caller needs whole (a migration's carry, migrate.start) is no longer all in memory."""
        with self.lock:
            if key in self._evicted_keys:
                return False
            self._holds.setdefault(key, set()).add(token)
            return True

    def release_eviction(self, key, token):
        with self.lock:
            self._holds.get(key, set()).discard(token)

    def hold_while(self, key, check):
        """`key`'s trim also pauses while `check()` is true (eviction: an open migration, by id). Called under the lock."""
        with self.lock:
            self._hold_checks.setdefault(key, []).append(check)

    def _held(self, key):
        return bool(self._holds.get(key)) or any(check() for check in self._hold_checks.get(key, ()))

    def eager(self, name):
        """The registered fold's state, or None when none is registered under `name`. READ ONLY, live: copy what you walk."""
        got = self._eager.get(name)
        return got[1] if got else None

    @staticmethod
    def _evictable(ev, key, paired=frozenset()):
        """An event whose dict may be dropped: a room row (so SQLite holds it byte-for-byte), never marked read, naming no
        relay file, filed under no key but `key`, and one of three shapes: a system event from "room", a Codex chair's own
        output (`own_output`), or plain mail (S2b): filed under ("mail",) and its revision keys only, so no meta.event, no
        ask or answer (desk), no huddle; not the owner's words (ledger.project reads them); tied to no relay file. A relay row or
        any mutable one stays. This is the explicit guard; it is not inferred from the kind.
        A fourth shape: plain mail that also carries a meta.event whose key is in `paired` (filed under MAIL and that one
        event key, for either of the two)."""
        if not ((ev.get("source") or {}).get("type") == "room" and not ev.get("read_by")
                and not (ev.get("meta") or {}).get("relay_files") and Store._rowid(ev.get("id")) is not None):
            return False
        own = [k for k in keys_of(ev) if k[0] != "mail_to"]
        if key == MAIL or (key in paired and MAIL in own):
            meta = ev.get("meta") or {}
            if ev.get("from") == "jake" or any(meta.get(k) for k in RELAY_META):
                return False
            if own == [MAIL]:
                return key == MAIL
            return len(own) == 2 and MAIL in own and key in own and next(k for k in own if k != MAIL) in paired
        return ((ev.get("kind") == "system" and ev.get("from") == "room") or own_output(ev)) and keys_of(ev) == [key]

    def _witnesses(self, bucket):
        """The ids in `bucket` that hold a per-author maximum seats.py and silence.py read: for each (from, arc), the newest
        by (ts, seq), and the newest that is not a system line and has a subject. Under the lock."""
        best = {}
        for eid in bucket:
            ev = self.events[eid]
            group, order = (ev.get("from"), ev.get("arc")), (ev.get("ts") or "", ev["seq"])
            slots = (group, group + ("said",)) if ev.get("kind") != "system" and (ev.get("subject") or "").strip() else (group,)
            for slot in slots:
                if slot not in best or order > best[slot][0]:
                    best[slot] = (order, eid)
        return {eid for _, eid in best.values()}

    def _trim(self, key):
        """Under the lock: drop the oldest hot events of an evictable shape under `key` (its candidates) down to its cap; the
        cap counts candidates, so the protected rows beside them (mail's asks, answers, the owner's words) neither trigger a trim
        nor count against it. The spine, the seq and the first-sight ordinal stay, so nothing moves or leaves events_since;
        only the dict goes. Each witness (`_witnesses`, judged now, over the whole key) stays, so an author's newest event,
        newest message and last activity read the same from the hot events as from the whole log."""
        cap, hysteresis = self._evict[key]
        cands, bucket = self._candidates.get(key), self._index.get(key)
        # A paired row sits in two buckets: either trim drops it from both, so MAIL's hold covers a paired key's trim and
        # the witnesses are judged over every bucket the row leaves.
        shared = {MAIL} if key in self._paired else (self._paired if key == MAIL else set())
        if (self.cold is None or not cands or len(cands) <= cap + hysteresis or self._held(key)
                or (key in self._paired and self._held(MAIL))):
            return
        kept, dropped = set(), 0
        for k in {key} | shared:
            kept |= self._witnesses(self._index.get(k, ()))
        for eid in list(itertools.islice(cands, len(cands) - cap)):
            if eid not in kept and eid in self.events:
                for k in keys_of(self.events[eid]):
                    if k[0] != "mail_to":
                        self._index[k].pop(eid, None)
                        self._candidates.get(k, {}).pop(eid, None)
                        self._evicted_keys[k] = self._evicted_keys.get(k, 0) + 1
                del self.events[eid]
                dropped += 1
        if dropped:
            self.version += 1

    def memory(self):
        """Counts, never bytes or ids (orch#99 I6): the hot events, and per index key its hot events and how many it has evicted
        this boot. One len() per key: no walk of the events."""
        label = lambda k: ":".join(map(str, k))
        with self.lock:
            return {"hot_events": len(self.events),
                    "hot_by_key": {label(k): len(ids) for k, ids in self._index.items()},
                    "evicted_by_key": {label(k): n for k, n in self._evicted_keys.items()},
                    "eligible_hot": {label(k): len(ids) for k, ids in self._candidates.items()}}

    # ---- snapshots -------------------------------------------------------------------------
    def set_roster(self, rows):
        with self.lock:
            self.roster = rows
        self.publish("roster", rows)

    def set_tests(self, rows, arc=None):
        arc = arc or config.ROOM_ARC
        with self.lock:
            changed = rows != self.tests_by_arc.get(arc) or arc not in self.tests_by_arc
            self.tests_by_arc[arc] = rows
            by_arc = dict(self.tests_by_arc)
            if arc == config.ROOM_ARC:
                self.tests = rows
        if arc == config.ROOM_ARC:
            self.publish("tests", rows)
        if changed:
            self.publish("tests_by_arc", by_arc)

    def set_board(self, board):
        """Published as SSE `board` only when it changed, so an unchanged fold costs the subscribers nothing (R2)."""
        with self.lock:
            changed = board != self.board
            self.board = board
        if changed:
            self.publish("board", board)

    def set_desk(self, desk):
        """The Desk is always stored, so a state read has fresh ages, but published only when a field other than `age_s`
        changed: the page extrapolates an ask's age between publishes (web/panels/desk.js). The caller hands a NEW list
        of NEW rows each time, so one a subscriber already holds is never mutated (R2, REV room:163019)."""
        def fields(rows):
            return [{k: v for k, v in row.items() if k != "age_s"} for row in rows]
        with self.lock:
            changed = fields(desk) != fields(self.desk)
            self.desk = desk
        if changed:
            self.publish("desk", desk)

    def set_phases(self, sha):
        """The DB revision/export status (legacy hashes also accepted). Unchanged revisions publish nothing."""
        with self.lock:
            changed = sha != self.phases
            self.phases = sha
        if changed:
            self.publish("phases", sha if isinstance(sha, dict) else {"sha256": sha})

    def set_reviews(self, reviews, arc=None):
        """The Reviews card's projection. Published as SSE `reviews` when it changes, so an open page is never left on
        the value it loaded with (Fable F1 on oc#28)."""
        arc = arc or config.ROOM_ARC
        with self.lock:
            changed = reviews != self.reviews_by_arc.get(arc) or arc not in self.reviews_by_arc
            self.reviews_by_arc[arc] = reviews
            by_arc = dict(self.reviews_by_arc)
            if arc == config.ROOM_ARC:
                self.reviews = reviews
        if changed:
            if arc == config.ROOM_ARC:
                self.publish("reviews", reviews)
            self.publish("reviews_by_arc", by_arc)

    def set_usage(self, usage):
        """The usage windows (room/usage.py). Published as SSE `usage` when they change, so an open page is never left
        on the value it loaded with: a page read at boot, before any chair was seated, kept that error until a reload
        (oc#44, cc5 room:11713)."""
        with self.lock:
            changed = usage != self.usage
            self.usage = usage
        if changed:
            self.publish("usage", usage)

    def set_arcs(self, arcs):
        with self.lock:
            self.arcs = arcs

    def set_error(self, source, detail):
        with self.lock:
            if detail is None:
                self.errors.pop(source, None)
            else:
                held = self.errors.get(source)
                at = held["at"] if held and held["detail"] == str(detail) else utc_now()    # the onset: a repeat keeps it
                self.errors[source] = {"detail": str(detail), "at": at}

    def state(self):
        with self.lock:
            projects = arcid.load()
            arcs = relay.merge_arcs(self.arcs)
            for row in arcs:
                arc = row["arc"]
                project = projects.get(arc)
                row["configured"] = arc == config.ROOM_ARC or project is not None
                if arc == config.ROOM_ARC:
                    row["repo_root"] = str(config.PROJECT_DIR)
                    row["canon_foundation"] = config.CANON_SOURCES[config.PROJECT]["foundation"] or None
                else:
                    row["repo_root"] = project.get("repo_root") if project else None
                    row["canon_foundation"] = project.get("canon_foundation") if project else None
            hidden = hidden_arcs.load()
            return {
                "boot_id": self.boot_id,
                "now": utc_now(),
                "cursor": self.seq,
                "arcs": [row for row in arcs if row["arc"] not in hidden],
                "hidden_arcs": [row for row in arcs if row["arc"] in hidden],
                "roster": list(self.roster),
                "board": self.board,
                "desk": list(self.desk),
                "tests": list(self.tests),
                "tests_by_arc": {arc: list(rows) for arc, rows in self.tests_by_arc.items()},
                "usage": self.usage,
                "reviews": self.reviews,
                "reviews_by_arc": dict(self.reviews_by_arc),
                "config": self.config() if self.config else None,
                "errors": dict(self.errors),
                "desk_shadow": dict(self.desk_shadow),
            }

    # ---- SSE -------------------------------------------------------------------------------
    def subscribe(self):
        q = _Subscriber(maxsize=5000)
        with self.lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, name, data):
        with self.lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait((name, data))
            except queue.Full:
                self._drop(q)

    def resync_all(self):
        """Every subscriber takes the dropped path: each browser reconnects and hello/replay resyncs it. For a notification
        that may have reached only some of them (db._publish_pending)."""
        with self.lock:
            subs = list(self._subs)
        for q in subs:
            self._drop(q)

    def _drop(self, q):
        """A stalled client lost an event it can't be told about. Detach it and mark it `dropped`; the stream's handler
        ends the stream on that flag (or the None wake), so the browser reconnects and hello/replay resyncs it. The
        queue is never drained here: the handler is still getting from it, and a pop from the middle skips events."""
        with self.lock:
            q.dropped = True
        self.unsubscribe(q)
        try:
            q.put_nowait(None)                  # wakes an idle handler; a full queue's handler sees `dropped` on its next get
        except queue.Full:
            pass
