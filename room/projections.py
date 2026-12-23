"""Incremental projections over the Store's event index (oc#175).

The bridge and the batch ledger used to answer every question by walking a whole bucket: every mail event, every
`delivered`, every batch record, once per chair per pass. Each of those walks now asks a projection that folds a bucket
once and afterwards only what was appended to it:

    fold(store, name, key, make)   the state `make(store)` built from the events filed under `key`, brought current

`store.since_key` says whether the key has only been appended to since this fold last looked (fold the new tail) or has
changed in any other way, a republish, an id leaving, a re-sort (start over from the whole key). So the answer is always
what a fresh walk of the bucket would give, and a pass that changed nothing folds nothing. A state is READ ONLY to its
callers and is never iterated while live: copy what you must walk (`dict(x)`, `list(x)`) in the same expression.

The bridge's mail projection lives here: who was delivered what (`delivered`), mail a native batch submitted that no read
confirmed (`settled`), the room mail that can be addressed to a chair (`mail_where`), and the three mail-derived lookups
`enqueue` asks (`source_files`, `answered_files`, `twins`). The batch ledger's own states are in batches.py.

Every fold below that is keyed by a chair files it under roomconfig.canonical_chair, so the Steward room's `oc` events (written
before its chair became `stew`) and `stew`'s own share one bucket; a query canonicalizes its chair the same way.
"""
import array
import bisect
import struct

from .clock import epoch, stamp_epoch
from .roomconfig import canonical_chair as _key

class Fold:
    def __init__(self, store, key, make):
        self.store, self.key, self.make = store, key, make
        self.state, self.cursor = None, None

    def get(self):
        with self.store.lock:
            rebuild, events, self.cursor = self.store.since_key(self.key, self.cursor)
            if rebuild or self.state is None:
                self.state = self.make(self.store)
            for ev in events:
                self.state.add(ev)
            return self.state


class Eager:
    """A fold state fed by Store.register_fold: every upsert calls `prepare(ev)` BEFORE the Store mutates anything. It does all
    the work that can raise (reading the event's shape, hashing every key it will use) and returns a callable that only fills
    containers. A raise leaves the Store, the spine and every other fold untouched, so the event stays unpublished and pending
    (db.catch_up) and no fold is ever left holding half an event. An evicted event is folded, because every event passes here.
    A state keeps fields, never the event dict."""

    def prepare(self, e):
        raise NotImplementedError

    def add(self, e):
        self.prepare(e)()


def _noop():
    return None


def fold(store, name, key, make):
    """The named fold's state, current. One Fold per (store, name), made on first ask. A fold registered with the Store
    (Store.register_fold) is already current: its state is returned as is."""
    eager = store.eager(name)
    if eager is not None:
        return eager
    f = store.folds.get(name)
    if f is None:
        f = store.folds.setdefault(name, Fold(store, key, make))
    return f.get()


def meta_of(e):
    return (e or {}).get("meta") or {}


def base_name(p):
    return str(p or "").replace("\\", "/").rsplit("/", 1)[-1]


def _is_room(e):
    return (e.get("source") or {}).get("type") == "room"


# ---------------------------------------------------------------- id sets
# A fold keeps the ids of a whole log. Nearly all are `room:<n>`, so a set of them is kept as (numbers, odd): a sorted
# array of the n, 8 bytes each, and a set of every other id, whole. Plain containers, so `==`, the checkpoint codec and
# memsize read them as they are. Not a bitmap: keys split by via and generation, so most sets are sparse.
def _number(event_id):
    """n when `event_id` is exactly `room:<n>` (the form every logged event id has) and fits array('q'); else None."""
    if not isinstance(event_id, str) or not event_id.startswith("room:"):
        return None
    tail = event_id[len("room:"):]
    if not (tail.isascii() and tail.isdigit() and (tail == "0" or tail[0] != "0")) or len(tail) > 19:
        return None
    n = int(tail)
    return n if n < 2 ** 63 else None


def _new_ids():
    return array.array("q"), set()


def _split_ids(ids):
    """-> (numbers ascending, odd) of `ids`: the part of an add that can raise, done in `prepare`."""
    numbers, odd = [], []
    for i in ids:
        n = _number(i)
        if n is None:
            odd.append(i)
        else:
            numbers.append(n)
    return sorted(numbers), odd


def _has(numbers, n):
    at = bisect.bisect_left(numbers, n)
    return at < len(numbers) and numbers[at] == n


def _insert(numbers, n):
    at = bisect.bisect_left(numbers, n)
    if at == len(numbers) or numbers[at] != n:
        numbers.insert(at, n)


def _drop(numbers, n):
    at = bisect.bisect_left(numbers, n)
    if at < len(numbers) and numbers[at] == n:
        del numbers[at]


def _add_ids(held, numbers, odd):
    have, rest = held
    for n in numbers:
        _insert(have, n)
    rest.update(odd)


class IdSet:
    """One (numbers, odd) pair read as the set of its ids: membership and length, live, READ ONLY."""
    __slots__ = ("numbers", "odd")

    def __init__(self, held):
        self.numbers, self.odd = held

    def __contains__(self, item):
        return self.has(_number(item), item)

    def has(self, n, item):
        """`item in self` for a caller that already parsed it: `n` is `_number(item)`."""
        if n is None:
            return item in self.odd
        while True:                       # read outside the store lock: an insert below `at` moves n along mid-search
            size = len(self.numbers)
            at = bisect.bisect_left(self.numbers, n)
            found = at < size and self.numbers[at] == n
            if found or len(self.numbers) == size:        # arrays only grow, so an unchanged size is an unmoved array
                return found

    def __len__(self):
        return len(self.numbers) + len(self.odd)


# ---------------------------------------------------------------- delivered, settled
class _Delivered(Eager):
    """chair -> {(via, reader_generation): (numbers, odd)}, from the `delivered` system events."""
    STATE_VERSION = 3                 # 2: the chair is its canonical key; 3: ids as (numbers, odd)

    def __init__(self, store):
        self.by_chair = {}
        self.handed = {}              # (chair, migration_id) -> [(generation, via, origins)]: the carry-over's own acks

    def prepare(self, e):
        m = meta_of(e)
        if e.get("kind") != "system":
            return _noop
        chair, key, refs = _key(m.get("chair")), (m.get("via"), m.get("reader_generation")), set(e.get("refs") or [])
        mid = m.get("migration_id")
        hand = (m.get("generation"), m.get("via"), tuple(m.get("origins") or ())) if mid is not None else None
        hash((chair, key, mid))
        numbers, odd = _split_ids(refs)

        def apply():
            _add_ids(self.by_chair.setdefault(chair, {}).setdefault(key, _new_ids()), numbers, odd)
            if hand is not None:
                self.handed.setdefault((chair, mid), []).append(hand)
        return apply


class _Woken(Eager):
    """chair -> the ids of the mail the Waker announced (`woke` refs): what a restart must not announce again."""
    STATE_VERSION = 3                 # 2: the chair is its canonical key; 3: ids as (numbers, odd)

    def __init__(self, store):
        self.by_chair = {}

    def prepare(self, e):
        chair, refs = _key(meta_of(e).get("chair")), set(e.get("refs") or [])
        hash(chair)
        numbers, odd = _split_ids(refs)

        def apply():
            _add_ids(self.by_chair.setdefault(chair, _new_ids()), numbers, odd)
        return apply


def woken(store, chair):
    """The ids already announced to `chair` by a wake: an IdSet for `in` only, to use at once (a chair with none yet gets
    a detached empty one)."""
    return IdSet(fold(store, "woke", ("event", "woke"), _Woken).by_chair.get(_key(chair)) or _new_ids())


_INJECT = struct.Struct("<qd32s")              # rowid, epoch seconds, sha256


def _pack_inject(event_id, row, t, sha):
    """The 48 bytes of one injection, or None for one they cannot give back exactly: the id must be `room:<row>`."""
    if type(row) is not int or _number(event_id) != row or t is None or not isinstance(sha, str):
        return None
    try:
        raw = bytes.fromhex(sha)
    except ValueError:
        return None
    return _INJECT.pack(row, t, raw) if len(raw) == 32 and raw.hex() == sha else None


class _Injects(Eager):
    """session id -> (packed, odd): the room's typed injections (prompts.Tailer._injects), each _INJECT bytes in `packed`,
    or a whole (id, rowid, t, sha256) in `odd`."""

    def __init__(self, store):
        self.by_session = {}

    def prepare(self, e):
        m = meta_of(e)
        sid, row = m.get("session_id"), (e.get("source") or {}).get("rowid") or 0
        event_id, t, sha = e["id"], epoch(e.get("ts")), m.get("sha256")
        packed = _pack_inject(event_id, row, t, sha)
        hash(sid)

        def apply():
            held, odd = self.by_session.setdefault(sid, (bytearray(), []))
            if packed is None:
                odd.append((event_id, row, t, sha))
            else:
                held.extend(packed)
        return apply

    def records(self, sid):
        """[(id, rowid, t, sha256)] of `sid`: a copy, for the caller to order by rowid. Under the store lock: unpacking
        exports the bytearray a fold appends to."""
        held, odd = self.by_session.get(sid, (b"", []))
        return [(f"room:{row}", row, t, raw.hex()) for row, t, raw in _INJECT.iter_unpack(held)] + odd


class _InjectDone(Eager):
    """inject id -> its outcome (ok | error): `get`. A `room:<n>` with one of those two is its n in that outcome's sorted
    array; anything else is whole in `odd`."""
    STATE_VERSION = 2                 # 2: arrays of n in place of a dict of strings

    def __init__(self, store):
        self.ok, self.error, self.odd = array.array("q"), array.array("q"), {}

    def prepare(self, e):
        m = meta_of(e)
        inj, outcome = m.get("inj"), m.get("outcome")
        hash(inj)
        n = _number(inj)
        into = {"ok": self.ok, "error": self.error}.get(outcome) if n is not None and isinstance(outcome, str) else None

        def apply():
            if n is not None:                    # a later outcome replaces the earlier one, wherever it was kept
                _drop(self.ok, n)
                _drop(self.error, n)
            if into is None:
                self.odd[inj] = outcome
            else:
                self.odd.pop(inj, None)
                _insert(into, n)
        return apply

    def get(self, inj):
        """The newest outcome of `inj`, or None. Under the store lock: an id can leave an array."""
        if inj in self.odd:
            return self.odd[inj]
        n = _number(inj)
        if n is None:
            return None
        if _has(self.ok, n):
            return "ok"
        return "error" if _has(self.error, n) else None


class IdView:
    """Membership over several id sets, in place of their union."""
    __slots__ = ("sets",)

    def __init__(self, sets):
        self.sets = sets

    def __contains__(self, item):
        n = _number(item)                                     # once, not once per set: a mail scan asks this of every record
        return any(s.has(n, item) for s in self.sets)


def delivered(store, chair, vias=None, generation=None):
    """The ids delivered to `chair` by any `via` (or only `vias`). With a `generation`, an ack counts only when that generation
    wrote it or it carries no `reader_generation` (an ack from before the stamp, or an unwired caller). Use at once: the view
    holds the (via, generation) sets present now, and one filed later is not in it."""
    with store.lock:
        rows = fold(store, "delivered", ("event", "delivered"), _Delivered).by_chair.get(_key(chair), {})
        return IdView([IdSet(held) for (via, rg), held in rows.items()
                       if (vias is None or via in vias) and (generation is None or rg in (None, generation))])


def handed(store, chair, migration_id):
    """[(generation, via, origins)] of the `delivered` acks that carried `migration_id` to `chair`, in log order: a copy."""
    with store.lock:
        return list(fold(store, "delivered", ("event", "delivered"), _Delivered).handed.get((_key(chair), migration_id), ()))


# ---------------------------------------------------------------- booted
class _Booted(Eager):
    """What the readers of the room's `booted` events ask (occupancy.boot_ack writes one per accepted ack), so those events
    may leave memory: `acks`, the ids of the acks a room-source row names; `generations`, (arc, chair) -> the generations
    booted; `newest`, (arc, chair) -> (generation, rowid, id) of the event with the highest int generation, the later row on
    a tie (a resumed generation can ack a new manifest)."""

    def __init__(self, store):
        self.acks, self.generations, self.newest = _new_ids(), {}, {}

    def prepare(self, e):
        m = meta_of(e)
        seat, generation = (e.get("arc"), m.get("chair")), m.get("generation")
        ack = m.get("ack") if _is_room(e) else None
        hash((seat, generation, ack))
        numbers, odd = _split_ids(() if ack is None else (ack,))
        newest = (generation, (e.get("source") or {}).get("rowid") or 0, e["id"]) if type(generation) is int else None

        def apply():
            _add_ids(self.acks, numbers, odd)
            self.generations.setdefault(seat, set()).add(generation)
            if newest is not None and (seat not in self.newest or newest[:2] >= self.newest[seat][:2]):
                self.newest[seat] = newest
        return apply

    def acked(self, event_id):
        return event_id in IdSet(self.acks)


def booted(store):
    """The booted fold, current. READ ONLY: ask it with `acked` and `.get`, and use the answer at once."""
    return fold(store, "booted", ("event", "booted"), _Booted)


class _Settled:
    """chair -> {id: sent_at of the first batch_settled naming it}. `pending` is the same map less the ids a read has been seen
    to confirm: a read never reverts, so unconfirmed() prunes it once and every later call walks only what is still unread."""

    def __init__(self, store):
        self.by_chair, self.pending = {}, {}

    def add(self, e):
        m = meta_of(e)
        chair = _key(m.get("chair"))
        ids, pending = self.by_chair.setdefault(chair, {}), self.pending.setdefault(chair, {})
        for i in m.get("ids") or []:
            if i not in ids:
                ids[i] = pending[i] = m.get("sent_at")


def settled(store, chair):
    """{id: sent_at} for the mail `chair`'s native batches were submitted with, read or not: a copy."""
    return dict(fold(store, "settled", ("event", "batch_settled"), _Settled).by_chair.get(_key(chair), {}))


def unread_settled(store, chair, read):
    """{id: sent_at} of `settled(store, chair)` less every id in `read`, oldest first. The caller holds store.lock, which every
    add runs under. Ids found read leave the pending map for good, so a call walks the ids still unread, not the chair's whole
    history. RESIDUAL: that is O(pending), not O(change): many unread ids still mean a long walk under the lock. The first call
    after a boot or a Fold rebuild walks every settled id once."""
    pending = fold(store, "settled", ("event", "batch_settled"), _Settled).pending.get(_key(chair))
    if not pending:
        return {}
    for i in [i for i in pending if i in read]:
        del pending[i]
    return dict(pending)


# ---------------------------------------------------------------- the mail projection
def _rowid_of(e):
    """A room event's durable log order, the number in its `room:N` id (-1 for any other id)."""
    n = str(e.get("id") or "").partition("room:")[2]
    return int(n) if n.isdigit() else -1


def _twin_entries(e):
    """[(relay filename, the room event it stands for, log order)]: a chair's mirror (`relay_files`), a cockpit answer's copy
    (`relay_file`), an abort's replay (`mirrored`)."""
    if not _is_room(e):
        return []
    m, order = meta_of(e), _rowid_of(e)
    entries = [(base_name(f), e["id"], order) for f in m.get("relay_files") or []]
    if m.get("relay_file"):
        entries.append((base_name(m["relay_file"]), e["id"], order))
    return entries + [(name, origin, order) for name, origin in (m.get("mirrored") or {}).items()]


def _note_twins(names, entries):
    for name, origin, order in entries:
        have = names.get(name)
        if have is None or order < have[0]:
            names[name] = (order, origin)


class _Twins:
    """relay filename -> (log order, the room event it stands for). The first event in log order wins a name."""

    def __init__(self, store):
        self.store, self.names = store, {}

    def add(self, e):
        _note_twins(self.names, _twin_entries(e))


_MAIL = struct.Struct("<qd")                    # n of `room:<n>` (or -i for odd[i-1]), ts epoch seconds (NaN: none)


def _add_mail(group, n, event_id, when):
    held, odd = group
    if n is None:
        odd.append(event_id)
        n = -len(odd)
    held.extend(_MAIL.pack(n, when))


class _Mail(Eager):
    """The room mail (every room event that is not a system line), fed by every upsert (eviction.PLAN), so an evicted mail
    event is still in it: by (address, arc), (packed, odd), one _MAIL record in `packed` for each event whose STORED `to`
    holds that literal address, in append order, an id that is not `room:<n>` whole in `odd` (mail_where reads them, under
    the store lock); the relay files a chair already has an event for, the relay files a cockpit answer made, and the twins
    its events name. Fields, never the event dict."""

    def __init__(self, store):
        self.store, self.names = store, {}
        self.groups, self.sources, self.answered = {}, {}, set()

    def prepare(self, e):
        to = e.get("to") or []
        to = [a for a in ([to] if isinstance(to, str) else to) if isinstance(a, str)]
        m, arc, twins = meta_of(e), e.get("arc"), _twin_entries(e)
        event_id, ts, source = e["id"], e.get("ts"), m.get("source_file")
        answered = m.get("relay_file") if e.get("kind") == "answer" else None
        hash((tuple(to), arc, source, answered, event_id))
        when = stamp_epoch(ts) if ts is None or isinstance(ts, str) else None
        n, when = _number(event_id), float("nan") if when is None else when

        def apply():
            _note_twins(self.names, twins)
            for a in to:
                _add_mail(self.groups.setdefault((a, arc), (bytearray(), [])), n, event_id, when)
                if source:
                    self.sources.setdefault(a, set()).add(source)
            if answered:
                self.answered.add(answered)
        return apply


class TwinView:
    """`_twins(_twin_events(store))`: the mail's twins and an abort replay's, merged in log order."""

    def __init__(self, *states):
        self.states = states

    def get(self, name, default=None):
        got = [s.names[name] for s in self.states if name in s.names]
        return min(got)[1] if got else default


def _mail(store):
    return fold(store, "mail", ("mail",), _Mail)


def mail_where(store, pick, keep=None, floor=None):
    """The room mail filed under any (address, arc) group `pick(address, arc)` accepts, each event once, in log order. A hot
    event comes from the Store; an evicted one is read back (one batch, no lock held) only when `keep(address, id, epoch)`
    (epoch None: no readable ts) accepts it for some group it is in (None: every one). `keep` is the caller's cheap
    pre-filter, a SUPERSET of its own predicate: it decides only what to read, and the caller still tests every event it
    gets. `floor(address)` is that group's earliest epoch the caller can accept (None: all of it): an older or untimed
    record is passed over before its id is built, and is not marked seen, so a group with a lower floor still yields it."""
    with store.lock:
        groups = _mail(store).groups
        chosen = [(address, entries) for (address, arc), entries in groups.items() if pick(address, arc)]
        seen, cold = {}, {}
        for address, (held, odd) in chosen:
            low = None if floor is None else floor(address)
            for n, when in _MAIL.iter_unpack(held):              # exports `held`: only ever under the lock
                if low is not None and not when >= low:          # NaN (no readable ts) fails too
                    continue
                eid = f"room:{n}" if n >= 0 else odd[-n - 1]
                if eid in seen:
                    continue
                e = store.events.get(eid)
                if e is not None:
                    seen[eid] = e
                elif eid not in cold and (keep is None or keep(address, eid, None if when != when else when)):
                    cold[eid] = None
    if cold:
        seen.update(store.get_many(cold))
    out = list(seen.values())
    return out if len(chosen) < 2 and not cold else sorted(out, key=lambda e: store.first_sight(e["id"]))


def source_files(store, chair):
    """The `source_file`s of the room events addressed to `chair`. The live set: READ ONLY."""
    return _mail(store).sources.get(chair, ())


def answered_files(store):
    """The relay copies of cockpit answers (`desk.answer_relay_files`). The live set: READ ONLY."""
    return _mail(store).answered


def twins(store):
    return TwinView(_mail(store), fold(store, "aborts", ("event", "abort_replay"), _Twins))
