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


# ---------------------------------------------------------------- delivered, settled
class _Delivered(Eager):
    """chair -> {(via, reader_generation): ids}, from the `delivered` system events."""
    STATE_VERSION = 2                 # 2: the chair is its canonical key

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

        def apply():
            self.by_chair.setdefault(chair, {}).setdefault(key, set()).update(refs)
            if hand is not None:
                self.handed.setdefault((chair, mid), []).append(hand)
        return apply


class _Woken(Eager):
    """chair -> the ids of the mail the Waker announced (`woke` refs): what a restart must not announce again."""
    STATE_VERSION = 2                 # 2: the chair is its canonical key

    def __init__(self, store):
        self.by_chair = {}

    def prepare(self, e):
        chair, refs = _key(meta_of(e).get("chair")), set(e.get("refs") or [])
        hash(chair)

        def apply():
            self.by_chair.setdefault(chair, set()).update(refs)
        return apply


def woken(store, chair):
    """The ids already announced to `chair` by a wake: the live set, READ ONLY."""
    return fold(store, "woke", ("event", "woke"), _Woken).by_chair.get(_key(chair), frozenset())


class _Injects(Eager):
    """session id -> [(id, rowid, ts, sha256)] of the room's typed injections, in log order (prompts.Tailer._injects)."""

    def __init__(self, store):
        self.by_session = {}

    def prepare(self, e):
        m = meta_of(e)
        sid, row = m.get("session_id"), (e.get("source") or {}).get("rowid") or 0
        rec = (e["id"], row, e.get("ts"), m.get("sha256"))
        hash(sid)

        def apply():
            self.by_session.setdefault(sid, []).append(rec)
        return apply


class _InjectDone(Eager):
    """inject id -> its outcome (ok | error)."""
    STATE_VERSION = 1

    def __init__(self, store):
        self.outcome = {}

    def prepare(self, e):
        m = meta_of(e)
        inj, outcome = m.get("inj"), m.get("outcome")
        hash(inj)

        def apply():
            self.outcome[inj] = outcome
        return apply


class IdView:
    """Membership over several id sets, in place of their union."""
    __slots__ = ("sets",)

    def __init__(self, sets):
        self.sets = sets

    def __contains__(self, item):
        return any(item in s for s in self.sets)


def delivered(store, chair, vias=None, generation=None):
    """The ids delivered to `chair` by any `via` (or only `vias`). With a `generation`, an ack counts only when that generation
    wrote it or it carries no `reader_generation` (an ack from before the stamp, or an unwired caller)."""
    with store.lock:
        rows = fold(store, "delivered", ("event", "delivered"), _Delivered).by_chair.get(_key(chair), {})
        return IdView([ids for (via, rg), ids in rows.items()
                       if (vias is None or via in vias) and (generation is None or rg in (None, generation))])


def handed(store, chair, migration_id):
    """[(generation, via, origins)] of the `delivered` acks that carried `migration_id` to `chair`, in log order: a copy."""
    with store.lock:
        return list(fold(store, "delivered", ("event", "delivered"), _Delivered).handed.get((_key(chair), migration_id), ()))


class _Settled:
    """chair -> {id: sent_at of the first batch_settled naming it}."""

    def __init__(self, store):
        self.by_chair = {}

    def add(self, e):
        m = meta_of(e)
        ids = self.by_chair.setdefault(_key(m.get("chair")), {})
        for i in m.get("ids") or []:
            ids.setdefault(i, m.get("sent_at"))


def settled(store, chair):
    """{id: sent_at} for the mail `chair`'s native batches were submitted with, read or not: a copy."""
    return dict(fold(store, "settled", ("event", "batch_settled"), _Settled).by_chair.get(_key(chair), {}))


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


class _Mail(Eager):
    """The room mail (every room event that is not a system line), fed by every upsert (eviction.PLAN), so an evicted mail
    event is still in it: by (address, arc), the (id, ts) of each event whose STORED `to` holds that literal address
    (mail_where reads the dicts; the caller parses `ts` with its own clock), the relay files a chair already has an event
    for, the relay files a cockpit answer made, and the twins its events name. Fields, never the event dict."""

    def __init__(self, store):
        self.store, self.names = store, {}
        self.groups, self.sources, self.answered = {}, {}, set()

    def prepare(self, e):
        to = e.get("to") or []
        to = [a for a in ([to] if isinstance(to, str) else to) if isinstance(a, str)]
        m, arc, twins = meta_of(e), e.get("arc"), _twin_entries(e)
        entry, source = (e["id"], e.get("ts")), m.get("source_file")
        answered = m.get("relay_file") if e.get("kind") == "answer" else None
        hash((tuple(to), arc, source, answered))

        def apply():
            _note_twins(self.names, twins)
            for a in to:
                self.groups.setdefault((a, arc), []).append(entry)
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


def mail_where(store, pick, keep=None):
    """The room mail filed under any (address, arc) group `pick(address, arc)` accepts, each event once, in log order. A hot
    event comes from the Store; an evicted one is read back (one batch, no lock held) only when `keep(address, id, ts)`
    accepts it for some group it is in (None: every one). `keep` is the caller's cheap pre-filter, a SUPERSET of its own
    predicate: it decides only what to read, and the caller still tests every event it gets."""
    with store.lock:
        groups = _mail(store).groups
        chosen = [(address, entries) for (address, arc), entries in groups.items() if pick(address, arc)]
        seen, cold = {}, {}
        for address, entries in chosen:
            for eid, ts in entries:
                if eid in seen:
                    continue
                e = store.events.get(eid)
                if e is not None:
                    seen[eid] = e
                elif eid not in cold and (keep is None or keep(address, eid, ts)):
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
