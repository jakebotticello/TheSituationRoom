"""A chair's mail, handed over in BATCHES (U2, oc ruling room:164251, REV room:164586).

A wake or a PostToolUse used to carry one line and send the chair to `inbox`. Now the room hands the whole messages, orders
first, as additionalContext (Claude) or inside turn/start's input (Codex), and keeps the delivery honest in the LOG:

    `batch`          {chair, generation, session, via, ids, more, transport, epoch, body_sha256}   made once; its event id is the
                     batch id, and body_sha256 is the hash of the exact text it renders (offered)
    `batch_sent`     {chair, generation, session, batch_id, turn, body_sha256}   a Codex batch's turn, once typed
    `batch_receipt`  {..., batch_id, stage accepted|ambiguous, evidence, source, transport, epoch}   a transport took it / may
                     have: EVIDENCE ONLY, nothing is read and the batch is never re-sent while one stands
    `batch_acked`    {chair, generation, session, batch_id, via, transport, epoch, evidence, source}   it arrived: ids read
    `batch_claim`    {chair, generation, session, batch_id, transport, epoch, body_sha256}   a NATIVE attempt, made before the
                     submit; its event id is the claim id, and the text it submits ends with `[room claim <claim_id>]`
    `batch_bound`    {..., batch_id, claim_id, turn_id}   the first turn that showed the claim line: the attempt's turn
    `batch_settled`  {..., batch_id, claim_id, turn_id, ids, sent_at}   the bound turn answered: PROGRESS, not a receipt. The ids
                     are DELIVERY UNKNOWN (bridge.unconfirmed): not read, never made into another batch, listed by inbox
    `batch_released` {..., batch_id, claim_id, decided_by, decision}   a recorded owner/OC decision let a stuck attempt go
    `transport_epoch`  {chair, transport, epoch, state fenced|enabled}   who delivers to the chair: one transport, across
                     sessions. No record = the legacy hook at epoch 0. fence() then enable(); between them nobody delivers.

A batch is PENDING until acked, and a chair has one: the newest `batch` of this chair, generation and session. While it is
pending the next make() re-sends the SAME ids (those still unread), never a fresh snapshot, and new mail waits behind it.
Nothing but an ack marks the ids read (`delivered` via "batch"), so a hook that timed out, a crash between print and stamp,
an interrupted turn or a daemon restart (the log replays, the batch is still pending) re-sends. That is AT-LEAST-ONCE:
a chair may see a batch twice, deduped by event id, and nothing here claims exactly once.

Who acks: the hook that printed a batch leaves a stamp, and the next PostToolUse or Stop request carries `emitted: <id>`
(Claude; a Stop only fires on a clean stop, so an interrupt or an API error acks nothing); a Codex batch acks on the first
item or a completed turn of the turn it rode in (`settle_progress`); an inbox read that takes its ids makes it moot.
"""
import collections
import hashlib
import sqlite3
import time

from . import bridge, db, projections, roomconfig, scanprobe

BY_ID_KEEP = 1000        # batches kept in `_Batches.by_id`: eviction's hot-event window (CAP + HYSTERESIS); an older one is read from the log
CLOSED_WORD = 1024       # batch numbers per int in `_Closed.words`
LEGACY = "hook"          # the transport every chair has until a coordinator fences and enables another (epoch 0)
CAP_CHARS = 9_000         # Claude Code cuts additionalContext at 10,000 characters (hooks reference): a file path and a preview
OVERFLOW = "{n} more: call mcp__room__inbox"
TOO_BIG = "ROOM: {n} waiting, and the first is too long to carry here. Call mcp__room__inbox now and act on it."


def _m(e):
    return (e or {}).get("meta") or {}


def _key(chair):
    """The bucket a chair's batch records live in: the Steward room's old `oc` and its `stew` are one chair, so an attempt, claim or
    transport epoch recorded under `oc` still gates `stew` (roomconfig.canonical_chair). Every other chair is its own key."""
    return roomconfig.canonical_chair(chair)


# ---- the ledger's projections (oc#175): each folds one kind of record once, then only what is appended (room/projections.py).
# The lookups below read them, so none walks a kind's whole bucket. All READ ONLY: the sets and dicts are live.
class _Closed(projections.Eager):
    """The batch ids something closed: an ack, a settle (its ids are now delivery unknown) or a human release. Every one is
    kept for the life of the log, so an id `room:<n>` is one bit (bit n % CLOSED_WORD of words[n // CLOSED_WORD]) in place of a
    string; any other id is kept whole in `odd`."""
    STATE_VERSION = 2                                # 2: bits in place of a set of strings

    def __init__(self, store):
        self.words, self.odd = {}, set()

    def prepare(self, e):
        batch_id = _m(e).get("batch_id")
        hash(batch_id)
        n = projections._number(batch_id)
        if n is None:
            return lambda: self.odd.add(batch_id)
        word, bit = divmod(n, CLOSED_WORD)

        def apply():
            self.words[word] = self.words.get(word, 0) | 1 << bit
        return apply

    def has(self, batch_id):
        n = projections._number(batch_id)
        if n is None:
            return batch_id in self.odd
        word, bit = divmod(n, CLOSED_WORD)
        return bool(self.words.get(word, 0) >> bit & 1)


class _Batches(projections.Eager):
    """The last BY_ID_KEEP `batch`es by id (insertion order, never refreshed by a read), and each chair's newest. Each is a
    small record, {"id", "meta"} with only the meta fields the readers use (generation, session, ids, more, body_sha256,
    transport, epoch), never the event dict: `batch` events are folded as they are appended and may then be evicted from the
    Store (orch#99 S1). A batch older than the window is not here: unresolved() reads its ids from the log by id (_batch_ids)."""
    KEPT = ("generation", "session", "ids", "more", "body_sha256", "transport", "epoch")

    def __init__(self, store):
        self.by_id, self.newest = collections.OrderedDict(), {}

    def prepare(self, e):
        m = _m(e)
        chair = _key(m.get("chair"))
        hash(chair)
        rec = {"id": e["id"], "meta": {k: m[k] for k in self.KEPT if k in m}}

        def apply():
            self.by_id[rec["id"]] = self.newest[chair] = rec
            while len(self.by_id) > BY_ID_KEEP:
                self.by_id.popitem(last=False)
        return apply


class _Claims:
    """Each chair's `batch_claim`s in log order, and the first claim of each batch. `cursor` is chair -> (how many of its claims
    unresolved() has looked at, those of them still open): a closed batch never reopens, so a call looks only at what was
    appended since and at what was open. It is read and written under store.lock, which every add runs under. `ids` is chair ->
    {batch id: the mail ids that batch carries} for the open claims only (a batch's ids never change): _batch_ids fills it after
    a lookup that succeeded, and _open_claims drops the batches that closed."""

    def __init__(self, store):
        self.by_chair, self.first, self.cursor, self.ids = {}, {}, {}, {}

    def add(self, e):
        self.by_chair.setdefault(_key(_m(e).get("chair")), []).append(e)
        self.first.setdefault(_m(e).get("batch_id"), e)


class _Bound:
    """claim id -> the turn the first `batch_bound` for it named."""

    def __init__(self, store):
        self.turn = {}

    def add(self, e):
        self.turn.setdefault(_m(e).get("claim_id"), _m(e).get("turn_id"))


class _Receipts:
    """batch id -> the stages recorded for it, and the (batch, stage, source) and (transport, batch, stage, source) keys."""

    def __init__(self, store):
        self.stages, self.seen, self.keys = {}, set(), set()

    def add(self, e):
        m = _m(e)
        self.stages.setdefault(m.get("batch_id"), set()).add(m.get("stage"))
        self.seen.add((m.get("batch_id"), m.get("stage"), m.get("source")))
        self.keys.add((m.get("transport"), m.get("batch_id"), m.get("stage"), m.get("source")))


class _Newest:
    """Each chair's newest `transport_epoch` meta."""

    def __init__(self, store):
        self.meta = {}

    def add(self, e):
        self.meta[_key(_m(e).get("chair"))] = _m(e)


class _Sent(projections.Eager):
    """batch id -> (turn, body_sha256) of its newest `batch_sent`: the two fields settle_progress reads."""

    def __init__(self, store):
        self.by_id = {}

    def prepare(self, e):
        m = _m(e)
        batch_id, sent = m.get("batch_id"), (m.get("turn"), m.get("body_sha256"))
        hash(batch_id)

        def apply():
            self.by_id[batch_id] = sent
        return apply


def _add_turn(turns, e):
    """-> the apply that files the event's turn under its chair in `turns`, {chair: set of turns}. A set per chair holds one
    chair string for all of its turns, where a (chair, turn) tuple per entry held its own."""
    chair, turn = _key(_m(e).get("chair")), _m(e).get("turn")
    hash(chair), hash(turn)
    return lambda: turns.setdefault(chair, set()).add(turn)


class _Items(projections.Eager):
    """Each chair's turns with an `item` the model made: not the `userMessage` that is the wake's own input."""
    STATE_VERSION = 3                                # 2: the chair is its canonical key (_key); 3: a set of turns per chair

    def __init__(self, store):
        self.turns = {}

    def prepare(self, e):
        if _m(e).get("item") == "userMessage":
            return lambda: None
        return _add_turn(self.turns, e)


class _Completed(projections.Eager):
    """Each chair's turns with a completed `turn`."""
    STATE_VERSION = 3                                # 2: the chair is its canonical key (_key); 3: a set of turns per chair

    def __init__(self, store):
        self.turns = {}

    def prepare(self, e):
        if _m(e).get("status") != "completed":
            return lambda: None
        return _add_turn(self.turns, e)


def _fold(store, kind, make, name=None):
    return projections.fold(store, f"batches.{name or kind}", ("event", kind), make)


def _is_closed(store, batch_id):
    return any(_fold(store, k, _Closed).has(batch_id) for k in ("batch_acked", "batch_settled", "batch_released"))


def _open(store, chair, generation, session):
    """This chair's pending batch for this generation and session, or None: its newest `batch`, if nothing closed it."""
    e = _fold(store, "batch", _Batches).newest.get(_key(chair))
    if e is None:
        return None
    m = _m(e)
    if (m.get("generation"), m.get("session")) != (generation, session):
        return None                                  # another occupant's: it never blocks this one
    return None if _is_closed(store, e["id"]) else e


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _newest(store, chair):
    """The meta of the chair's newest `transport_epoch`, or None when it has none."""
    return _fold(store, "transport_epoch", _Newest).meta.get(_key(chair))


def _active(store, chair):
    """(transport, epoch, enabled): the newest `transport_epoch`, or the legacy hook at epoch 0, enabled."""
    m = _newest(store, chair)
    return (LEGACY, 0, True) if m is None else (m["transport"], m["epoch"], m["state"] == "enabled")


def door_epoch(store, chair):
    """The epoch the legacy hook's doors (the Claude hooks and Codex's wake and progress) name when they call make or ack:
    the active one while the hook holds the chair, else None. Once any epoch exists `_owns` wants it named, and a hook
    cannot know it, so the room supplies it; another transport's chair gets None and `_owns` refuses the door."""
    transport, epoch, _ = _active(store, chair)
    return epoch if transport == LEGACY else None


def _owns(store, chair, transport, epoch):
    """Whether `transport` at `epoch` may deliver to or hear from this chair now. One enabled transport per chair, across
    sessions: a fenced chair (between fence and enable) belongs to nobody. Only the no-record chair lets the hook omit its
    epoch; once any epoch exists, every caller names the one it holds."""
    newest = _newest(store, chair)
    if newest is None:
        return transport == LEGACY and epoch in (None, 0)         # no record: the legacy hook at epoch 0, naming none
    return newest["state"] == "enabled" and (transport, epoch) == (newest["transport"], newest["epoch"])


def _stale(store, chair, held):
    """Whether `held` was offered by another transport or epoch than the one that holds the chair now: only its own
    transport at its own epoch may report on it."""
    return (_m(held).get("transport", LEGACY), _m(held).get("epoch", 0)) != _active(store, chair)[:2]


def _claim_of(store, batch_id):
    """The batch's native claim event, or None. A batch is claimed once: a second attempt needs a recorded release."""
    return _fold(store, "batch_claim", _Claims).first.get(batch_id)


def _stage(store, held):
    """`offered` (pending), `claimed` (a native attempt is about to submit), `accepted` (the transport took it: evidence
    only, nothing read) or `ambiguous` (it may or may not have arrived). Only an offered batch is handed out again."""
    stages = _fold(store, "batch_receipt", _Receipts).stages.get(held["id"], ())
    return ("ambiguous" if "ambiguous" in stages else "accepted" if "accepted" in stages
            else "claimed" if _claim_of(store, held["id"]) else "offered")


def _batch_ids(store, chair, batch_id, probe=None):
    """The mail ids a batch carries: from the open claims' memo, else the window, else the batch event itself (Store.get: hot, or
    the evicted row read from SQLite). A batch found nowhere raises: an attempt that cannot be read must never be dropped from
    unresolved(), or dispatch would go on and resend mail the model may already have. Only a lookup that succeeded is memoised
    (per chair, in the open claims' fold state, never on the event),
    so a first read of a missing batch raises every time. The cold read runs with no lock held: store.lock covers only the
    quick memo read and write, so a wait on the log's writer lock never becomes a stall of the whole Store."""
    with store.lock:
        memo = _fold(store, "batch_claim", _Claims).ids.setdefault(_key(chair), {})
        known = memo.get(batch_id)
    if known is not None:
        if probe is not None:
            probe.counts["hit"] += 1
        return list(known)
    rec = _fold(store, "batch", _Batches).by_id.get(batch_id)
    if rec is None and probe is not None:
        probe.counts["miss"] += 1
    ev = rec if rec is not None else store.get(batch_id) if probe is None else store.get(batch_id, probe)
    if ev is None:
        raise KeyError(f"batch {batch_id} is named by an open claim and is in neither the window nor the log")
    ids = tuple(_m(ev).get("ids") or ())
    with store.lock:
        return list(memo.setdefault(batch_id, ids))      # a racing first read keeps the first writer's tuple


def _open_claims(store, chair, probe=None):
    """The chair's `batch_claim`s whose batch nothing has closed, in log order: the claims already open at the last look plus
    those appended since, each tested once more. All under store.lock, so a claim appended between the slice and the cursor
    cannot be passed over. A call costs O(open + new), where it was O(every claim the chair ever made); the first after a boot or
    a Fold rebuild still looks at them all once. It also drops the memoised ids of batches that closed. A probe times the wait for
    the lock apart from the work under it (room/scanprobe.py)."""
    key = _key(chair)
    with scanprobe.held(store.lock, probe, "unresolved", "scan", chair):
        claims = _fold(store, "batch_claim", _Claims)
        seen, kept = claims.cursor.get(key, (0, ()))
        every = claims.by_chair.get(key, ())
        now = len(every)
        kept = [c for c in (*kept, *every[seen:now]) if not _is_closed(store, _m(c)["batch_id"])]
        claims.cursor[key] = (now, kept)
        memo, live = claims.ids.get(key, {}), {_m(c)["batch_id"] for c in kept}
        for batch_id in [b for b in memo if b not in live]:
            del memo[batch_id]
        return list(kept)


def unresolved(store, chair, probe=None):
    """-> [{batch_id, claim_id, stage, age_s, bound, ids}] for this chair's native attempts nothing has closed, across
    generations and sessions: a successor inherits them. stage is claimed, accepted or needs_resolve (an ambiguous receipt);
    bound is whether its claim line has been seen in a turn, ids the mail the batch carries. They block new mail (make) and
    leave only by a bound answer (settled) or a recorded human release. A probe (room/scanprobe.py) is told the open claims
    and the seconds of the row work after the scan."""
    out = []
    claims = _open_claims(store, chair, probe)
    started = time.perf_counter()
    for c in claims:
        m = _m(c)
        ids = _batch_ids(store, chair, m["batch_id"], probe)    # first: a claim whose batch cannot be read raises, it is never skipped
        stage = _stage(store, {"id": m["batch_id"]})
        ts = bridge.epoch_of(c)
        out.append({"batch_id": m["batch_id"], "claim_id": c["id"], "stage": "needs_resolve" if stage == "ambiguous" else stage,
                    "age_s": None if ts is None else max(0, int(time.time() - ts)),
                    "bound": _turn_of(store, c["id"]) is not None, "ids": ids})
    if probe is not None:
        rows = time.perf_counter() - started
        probe.add("unresolved_rows", rows)
        probe.chair(chair, "unresolved", rows)
        probe.open[chair] = len(claims)
    return out


def _build(events, more):
    counts = {}
    for e in events:                                 # orders and corrections already lead, so they lead the header
        counts[e.get("kind")] = counts.get(e.get("kind"), 0) + 1
    what = ", ".join(f"{n} {k}{'' if n == 1 else 's'}" for k, n in counts.items())
    senders = ", ".join(dict.fromkeys(str(e.get("from")) for e in events))
    parts = [f"ROOM: {what} waiting from {senders}:"]
    for e in events:
        parts.append(f"[{e['id']} {e.get('kind')} from {e.get('from')}]\n{(e.get('body') or e.get('subject') or '').strip()}")
    if more:
        parts.append(OVERFLOW.format(n=more))
    return "\n\n".join(parts)


def _fit(waiting):
    """-> (text, included events): whole messages, in order, while the text, overflow line included, stays under CAP_CHARS.
    The first message alone over the cap includes nothing and says so."""
    included = []
    for e in waiting:
        if len(_build(included + [e], len(waiting) - len(included) - 1)) > CAP_CHARS:
            break
        included.append(e)
    if not included:
        return TOO_BIG.format(n=len(waiting)), []
    return _build(included, len(waiting) - len(included)), included


def make(store, log, chair, arc, since, generation, session, via, transport=LEGACY, epoch=None):
    """-> {"batch_id", "text", "ids"} for the chair's next delivery, or None when nothing waits. Every message addressed to
    the chair is carried, an approval ruling too: the batch holds the whole body, so a ruling rides the PostToolUse of the call
    it approved (an ALLOW's reason never reaches the model) and costs no wake or inbox call. `via` only records which door
    made it: "nudge" (a busy chair's PostToolUse) or "wake". A zero-id answer (the first message over the cap) has
    batch_id None: it makes NO pending batch and the message stays unread, so it stays first in line: later mail waits
    behind it, and the TOO_BIG line repeats on each hook until the chair reads it with inbox."""
    if not _owns(store, chair, transport, epoch) or unresolved(store, chair):
        return None                     # another transport holds the chair, or none does yet (fenced), or a native attempt stands
    unread = {e["id"]: e for e in bridge.unread(store, chair, since, generation, waiting=True)}
    held = _open(store, chair, generation, session)
    if held:
        ids = _m(held).get("ids") or []
        mine = [unread[i] for i in ids if i in unread]
        stage = _stage(store, held)
        text = _build(mine, _m(held).get("more") or 0) if mine else None
        if stage != "offered" and mine:
            return None                               # accepted or ambiguous: never re-sent, new mail waits behind it
        same = text and len(mine) == len(ids) and _digest(text) == _m(held).get("body_sha256", _digest(text))
        if same and not _stale(store, chair, held):
            return {"batch_id": held["id"], "text": text, "ids": ids, "body_sha256": _digest(text)}
        # one batch id is one exact rendered text for one transport: an inbox read took some of its ids, or another transport
        # now holds the chair, so it closes (nothing is claimed read) and a fresh one is made
        _record(store, log, "batch_acked", chair, arc, generation, session, batch_id=held["id"],
                via="switch" if same else "read")
    names = roomconfig.address_names(chair)
    waiting = [e for e in unread.values() if bridge._wakes(e, chair, names)]       # what the Waker counts, the batch carries
    waiting.sort(key=lambda e: (e.get("kind") not in bridge.FIRST_KINDS, e.get("seq") or 0))
    if not waiting:
        return None
    text, included = _fit(waiting)
    if not included:
        return {"batch_id": None, "text": text, "ids": []}
    ids = [e["id"] for e in included]
    digest = _digest(text)
    ev = _record(store, log, "batch", chair, arc, generation, session, refs=ids, via=via, ids=ids,
                 more=len(waiting) - len(included), transport=transport, epoch=_active(store, chair)[1], body_sha256=digest)
    return {"batch_id": ev["id"], "text": text, "ids": ids, "body_sha256": digest}


def _record(store, log, event, chair, arc, generation, session, refs=None, **meta):
    return db.record(log, store, frm="room", to=[chair], kind="system", arc=arc, refs=refs or [],
                     body=f"{event} {chair}", meta=dict(event=event, chair=chair, generation=generation, session=session, **meta))


def _receivable(store, chair, generation, session, batch_id, transport, epoch, body_sha256):
    """The chair's pending batch when this transport may report on it, else None: it must hold the chair now, name the
    batch's own generation and session, and (a native transport must) carry the hash of the exact text it submitted."""
    held = _open(store, chair, generation, session)
    if held is None or held["id"] != batch_id or not _owns(store, chair, transport, epoch) or _stale(store, chair, held):
        return None
    want = _m(held).get("body_sha256")
    if (body_sha256 or transport != LEGACY) and (not want or body_sha256 != want):
        return None                                   # a clipped or other body cannot report this one
    return held


def claim_owned(store, chair, generation, session, batch_id, claim_id, transport, epoch, body_sha256):
    """Whether `claim_id` is still this chair's open attempt for `batch_id`, and the caller still holds its transport at its
    epoch, with the batch's own generation, session and hash: the check a sender makes BEFORE it submits (a fence or a release
    between the claim and the send moves ownership). Read only; a False sends nothing and releases nothing."""
    held = _receivable(store, chair, generation, session, batch_id, transport, epoch, body_sha256)
    c = _claim_of(store, batch_id)
    return held is not None and c is not None and c["id"] == claim_id and (
        (transport, epoch) == (_m(c).get("transport"), _m(c).get("epoch")))


def ack(store, log, chair, arc, generation, session, batch_id, via="hook", transport=LEGACY, epoch=None,
        body_sha256=None, evidence=None, source=None):
    """The batch was seen to arrive. -> True when it closed the chair's pending batch. A stale generation or session, an
    id that is not the pending one, a transport that does not hold the chair, a wrong hash, or a repeat is a no-op.
    `evidence` and `source` say what proved it (a hook's `emitted` stamp is unverified legacy evidence)."""
    held = _receivable(store, chair, generation, session, batch_id, transport, epoch, body_sha256)
    if held is None:
        return False
    bridge.deliver(store, log, chair, arc, _m(held).get("ids") or [], "batch", generation=generation)
    _record(store, log, "batch_acked", chair, arc, generation, session, batch_id=batch_id, via=via, transport=transport,
            epoch=_active(store, chair)[1], evidence=evidence or via, source=source)
    return True


def receipt(store, log, chair, arc, generation, session, batch_id, stage, evidence, source, transport=LEGACY,
            epoch=None, body_sha256=None, claim_id=None):
    """Record that a transport took a batch (`accepted`: queued, or an RPC answered) or may have (`ambiguous`: a submit that
    timed out). EVIDENCE ONLY: nothing is marked read and the batch stays open, but it is not re-sent either (make). One
    record per (batch, stage, source); -> True when it wrote one."""
    if stage not in ("accepted", "ambiguous") or not evidence or not source:
        return False
    held = _receivable(store, chair, generation, session, batch_id, transport, epoch, body_sha256)
    c = _claim_of(store, batch_id)
    if held is None or (c["id"] if c else None) != claim_id or (
            (batch_id, stage, source) in _fold(store, "batch_receipt", _Receipts).seen):
        return False                                  # a claimed batch's receipt names its claim; an unclaimed one's names none
    epoch = _active(store, chair)[1]
    meta = dict(event="batch_receipt", chair=chair, generation=generation, session=session, batch_id=batch_id, stage=stage,
                evidence=evidence, source=source, transport=transport, epoch=epoch, body_sha256=body_sha256)

    def both(tx):
        """The legacy event and its shadow row in ONE transaction, so a crash leaves both or neither. Its key is the legacy
        dedupe key, so a sqlite3.Error refusal of the shadow row is recorded and tolerated; any other error rolls both back."""
        ev = tx.event(frm="room", to=[chair], kind="system", arc=arc, refs=[batch_id], body=f"batch_receipt {chair}", meta=meta)
        try:
            tx.run("INSERT INTO delivery_receipts(ts, chair, arc, generation, session, batch_id, stage, evidence, source,"
                   " transport, epoch, body_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (db.utc_now(), chair, arc, generation, session, batch_id, stage, evidence, source, transport, epoch,
                    body_sha256))
        except sqlite3.Error as e:
            store.set_error("receipts_shadow", f"{batch_id} {stage} {source}: {type(e).__name__}: {e}")
        return ev

    db.publish(log, store, log.transact(both))
    return True


CLAIM_LINE = "[room claim {claim_id}]"


def claim(store, log, chair, arc, since, generation, session, transport, epoch):
    """A native transport's attempt, recorded BEFORE it submits. -> {batch_id, claim_id, ids, text, body_sha256} or None
    (nothing waits, an attempt already stands, or the transport does not hold the chair). `text` is the batch plus a last
    line naming the claim: a fresh id per attempt, so an identical body never binds to an old turn. `body_sha256` is the
    batch's own hash (without the line) that the transport's later receipts carry. A first message over the cap is claimed
    as a zero-id batch carrying the TOO_BIG line (see below), so a native chair is told to read it with inbox."""
    got = make(store, log, chair, arc, since, generation, session, "native", transport=transport, epoch=epoch)
    if got and not got["batch_id"]:
        # the first message is over the cap (make's TOO_BIG answer). A native chair has no hook to repeat that line, so it is
        # claimed as a zero-id batch: the mod submits it, the chair reads inbox, and the message stays unread until it does.
        digest = _digest(got["text"])
        ev = _record(store, log, "batch", chair, arc, generation, session, refs=[], via="native", ids=[], more=0,
                     transport=transport, epoch=_active(store, chair)[1], body_sha256=digest)
        got = {"batch_id": ev["id"], "text": got["text"], "ids": [], "body_sha256": digest}
    if not got or _claim_of(store, got["batch_id"]):
        return None                                   # a batch is claimed once; the first claim stands until settled or released
    ev = _record(store, log, "batch_claim", chair, arc, generation, session, refs=[got["batch_id"]], batch_id=got["batch_id"],
                 transport=transport, epoch=_active(store, chair)[1], body_sha256=got["body_sha256"])
    return {"batch_id": got["batch_id"], "claim_id": ev["id"], "ids": got["ids"], "body_sha256": got["body_sha256"],
            "text": f"{got['text']}\n\n{CLAIM_LINE.format(claim_id=ev['id'])}"}


def _claimed(store, chair, generation, session, claim_id, transport, epoch):
    """-> (held batch, its claim event) when `claim_id` is this chair's open attempt and the caller holds its transport and
    epoch. A fence does not refuse it: a late bound or answer for the claim still settles (r9 §1), while new claims stay
    refused (make) until the chair is enabled again."""
    held = _open(store, chair, generation, session)
    c = _claim_of(store, held["id"]) if held else None
    if c is None or c["id"] != claim_id or (transport, epoch) != (_m(c).get("transport"), _m(c).get("epoch")):
        return None, None
    return held, c


def _turn_of(store, claim_id):
    return _fold(store, "batch_bound", _Bound).turn.get(claim_id)


def bound(store, log, chair, arc, generation, session, claim_id, turn_id, transport, epoch):
    """The first `turn.start` that contained the claim line: bind the attempt to its turn. -> True when it bound. A later
    turn, a repeat, or a claim that is not the open one is a no-op."""
    held, _ = _claimed(store, chair, generation, session, claim_id, transport, epoch)
    if held is None or not turn_id or not isinstance(turn_id, str) or _turn_of(store, claim_id) is not None:
        return False
    _record(store, log, "batch_bound", chair, arc, generation, session, refs=[held["id"]], batch_id=held["id"],
            claim_id=claim_id, turn_id=turn_id)
    return True


def settled(store, log, chair, arc, generation, session, claim_id, turn_id, reason, is_aborted, transport, epoch):
    """The bound turn completed. -> "settled" | "ambiguous" | None (not this chair's open attempt, or not its bound turn, or
    a completion no ambiguous receipt records: a fence moved past the claim).
    Only reason "answer" with is_aborted exactly False settles; anything else, a missing value too, is ambiguous (a needs_resolve
    row, never replayed). Settling is PROGRESS: it closes dispatch and leaves the ids delivery unknown, and marks nothing
    read. A later matching answer settles an ambiguous attempt; a later non-answer leaves it ambiguous."""
    held, _ = _claimed(store, chair, generation, session, claim_id, transport, epoch)
    if held is None or turn_id != _turn_of(store, claim_id):
        return None
    if reason == "answer" and is_aborted is False:
        _record(store, log, "batch_settled", chair, arc, generation, session, refs=[held["id"]], batch_id=held["id"],
                claim_id=claim_id, turn_id=turn_id, ids=_m(held).get("ids") or [], sent_at=db.utc_now())
        return "settled"
    if not receipt(store, log, chair, arc, generation, session, held["id"], "ambiguous", f"turn_complete:{reason}", turn_id,
                   transport=transport, epoch=epoch, body_sha256=_m(held).get("body_sha256"), claim_id=claim_id) \
            and _stage(store, held) != "ambiguous":
        return None                                   # a fence moved past the claim: nothing is recorded, so say so (canon 0.4)
    return "ambiguous"


def release(store, log, chair, arc, batch_id, decided_by, decision):
    """Let a stuck attempt go (its ids wait again and the next make offers them fresh). ONLY a recorded risk decision by
    the owner or OC, `decision` naming its room id: never a chair, a teardown or a successor. -> the `batch_released` event's id when it
    released (truthy), else False."""
    c = _claim_of(store, batch_id)
    if decided_by not in ("jake", "oc") or not isinstance(decision, str) or not decision or c is None \
            or _key(_m(c).get("chair")) != _key(chair) or _is_closed(store, batch_id):
        return False
    return _record(store, log, "batch_released", chair, arc, None, None, refs=[batch_id, decision], batch_id=batch_id, claim_id=c["id"],
                   decided_by=decided_by, decision=decision)["id"]


def receipt_mismatch(store, log):
    """The shadow against the legacy events, by the shared key (transport, batch_id, stage, source): -> {"events_without_row",
    "rows_without_event"}. A count, never an ack, a read or a resend: the events stay the read authority (the ack gate, the
    receipt dedupe and make's no-resend rule), and the table is only a shadow."""
    legacy = set(_fold(store, "batch_receipt", _Receipts).keys)
    table = log.receipt_keys()
    return {"events_without_row": len(legacy - table), "rows_without_event": len(table - legacy)}


def fence(store, log, chair, arc, transport):
    """Step one of a switch: the chair's next epoch, held by NOBODY, so both transports pause. -> the epoch. The caller is
    the one coordinator (occupancy, under the chair lock): this reads then writes."""
    epoch = _active(store, chair)[1] + 1
    _record(store, log, "transport_epoch", chair, arc, None, None, transport=transport, epoch=epoch, state="fenced")
    return epoch


def enable(store, log, chair, arc, transport, epoch):
    """Step two: `transport` takes the chair, but only at the newest epoch, still fenced for that transport. A crash
    between the steps leaves the chair paused. -> True when it enabled."""
    newest = _newest(store, chair)
    if not newest or newest["state"] != "fenced" or (newest["transport"], newest["epoch"]) != (transport, epoch):
        return False
    _record(store, log, "transport_epoch", chair, arc, None, None, transport=transport, epoch=epoch, state="enabled")
    return True


def sent(store, log, chair, arc, generation, session, batch_id, turn, body_sha256=None):
    """A Codex batch went out as `turn`: the turn whose progress will ack it. `body_sha256`: the hash of the text it
    submitted, which progress carries into the ack."""
    if batch_id and turn and isinstance(turn, str):
        _record(store, log, "batch_sent", chair, arc, generation, session, batch_id=batch_id, turn=turn,
                body_sha256=body_sha256)


def settle_progress(store, log, chair, arc, generation, session, transport=LEGACY, epoch=None):
    """Ack a Codex chair's pending batch once its turn shows the MODEL took it: a finished item the model made (not the
    `userMessage` that is the wake's own input, which lands the moment the turn starts), or a completed turn (REV
    room:164586, 166267: turn/started and the echoed input say only that the app-server accepted it, so a turn that
    starts and dies re-sends)."""
    held = _open(store, chair, generation, session)
    if held is None:
        return False
    turn, body_sha256 = _fold(store, "batch_sent", _Sent).by_id.get(held["id"], (None, None))
    if turn is None:
        return False
    key = _key(chair)
    alive = (turn in _fold(store, "item", _Items).turns.get(key, ())
             or turn in _fold(store, "turn", _Completed).turns.get(key, ()))
    return alive and ack(store, log, chair, arc, generation, session, held["id"], via="progress", transport=transport,
                         epoch=epoch, body_sha256=body_sha256, evidence="turn_progress", source=turn)
